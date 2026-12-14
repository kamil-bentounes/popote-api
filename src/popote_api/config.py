import base64
import binascii
import re
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from ipaddress import ip_address
from typing import Self
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02
from pydantic import AnyHttpUrl, Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from popote_api.ia.config import AiSettings

LONGUEUR_MINIMALE_DU_SECRET = 32
LONGUEUR_MINIMALE_DU_POIVRE = 32
HOTES_LOCAUX = frozenset({"127.0.0.1", "localhost", "::1"})
# L'adresse d'expédition : ASCII, une seule arobase, un domaine à points ; aucun blanc ni saut de ligne
# (elle s'écrit dans le champ `from` de l'envoi).
FORME_D_UNE_ADRESSE_D_EXPEDITION = re.compile(
    r"[A-Za-z0-9_%+-]+(\.[A-Za-z0-9_%+-]+)*@[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+"
)
# Le seul domaine vérifié chez TEM : un expéditeur d'un autre domaine est refusé à chaque envoi.
DOMAINE_D_ENVOI_VERIFIE = "notre-popote.fr"
LONGUEUR_MAX_DU_NOM_D_EXPEDITEUR = 60
# Lettres sans glyphe (hangul, braille vide) : un nom qui en porte s'afficherait avec un blanc.
REMPLISSAGES_INVISIBLES = frozenset("\u115f\u1160\u3164\uffa0\u2800")
FORME_D_UN_NOM_D_HOTE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


def adresse_d_expedition_valide(adresse: object) -> bool:
    """Une adresse simple du domaine vérifié chez TEM : ASCII, sans blanc ni saut de ligne, 254 au plus.

    Elle sert aux réglages ET à l'objet `Expediteur` : un réglage contourné (`model_construct`) est refusé.
    """
    if not isinstance(adresse, str) or FORME_D_UNE_ADRESSE_D_EXPEDITION.fullmatch(adresse) is None:
        return False
    local, _, domaine = adresse.rpartition("@")
    return (
        len(local) <= 64
        and len(adresse) <= 254
        and len(adresse.rpartition(".")[2]) >= 2  # un domaine de tête d'une lettre n'existe pas
        and domaine == DOMAINE_D_ENVOI_VERIFIE
    )


def nom_d_expediteur_valide(nom: object) -> bool:
    """Un nom affichable, qui ne ferme pas ni ne prolonge une adresse dans l'en-tête `From`."""
    return (
        isinstance(nom, str)
        and bool(nom.strip())
        and nom == nom.strip()
        and len(nom) <= LONGUEUR_MAX_DU_NOM_D_EXPEDITEUR
        and nom.isprintable()  # refuse retours à la ligne et caractères de contrôle
        and not any(c in '"<>,;:@\\' for c in nom)
        and "=?" not in nom  # un mot encodé (RFC 2047) serait décodé dans l'en-tête
        and not any(c in REMPLISSAGES_INVISIBLES for c in nom)
    )


def est_valeur_d_en_tete(valeur: str) -> bool:
    """Vrai si la valeur voyage dans un en-tête HTTP sans erreur : ASCII visible, sans espace, non vide.

    Un défaut ferait recopier la valeur, donc la clé, par la bibliothèque HTTP dans son message d'erreur.
    """
    return bool(valeur) and valeur.isascii() and valeur.isprintable() and " " not in valeur


# Le préfixe `__Host-` impose `Secure`, `Path=/` et aucun `Domain` : le navigateur refuse le cookie sinon.
NOM_DU_COOKIE_DE_SESSION = "__Host-popote_session"
# Un nom de cookie est un `token` (RFC 6265 § 4.1.1) ; on n'admet que lettres, chiffres, `_` et `-`.
FORME_D_UN_NOM_DE_COOKIE = re.compile(r"[A-Za-z0-9_-]{1,64}")

# Les origines (schéma, hôte, port) d'où le front de chaque environnement appelle l'API.
ORIGINES_PAR_ENV: dict[str, frozenset[str]] = {
    "prod": frozenset({"https://notre-popote.fr"}),
    "essai": frozenset({"https://essai.notre-popote.fr"}),
    "local": frozenset({"http://localhost:5173", "http://127.0.0.1:5173"}),
}
# Une origine de plus en local (`origine_du_front_local`) : http, l'hôte local par son nom ou son adresse,
# un port explicite de 1 à 65535 sans zéro de tête (le navigateur l'écrit ainsi dans `Origin`).
FORME_DE_L_ORIGINE_DU_FRONT_LOCAL = re.compile(r"http://(?:localhost|127\.0\.0\.1):([1-9][0-9]{0,4})")
# Clés d'accès (WebAuthn) : le RP ID et les origines d'où le navigateur appelle `navigator.credentials`, par
# environnement. Aucun aperçu `*.workers.dev` : leur hôte ne peut pas avoir pour suffixe le RP ID de l'essai.
# `127.0.0.1` n'y figure pas non plus : une adresse IP n'est pas un RP ID valide (W3C WebAuthn § 5.1.3).
WEBAUTHN_PAR_ENV: dict[str, tuple[str, frozenset[str]]] = {
    "prod": ("notre-popote.fr", frozenset({"https://notre-popote.fr"})),
    "essai": ("essai.notre-popote.fr", frozenset({"https://essai.notre-popote.fr"})),
    "local": ("localhost", frozenset({"http://localhost:5173"})),
}
HOTE_LOCAL_DES_CLES = "localhost"
# Hors local, le RP ID est ce domaine ou un sous-domaine : ni un suffixe public (`workers.dev`) ni le
# domaine de quelqu'un d'autre ne peuvent être posés par erreur.
DOMAINE_DES_CLES = "notre-popote.fr"
PORTS_PAR_DEFAUT = {"http": 80, "https": 443}
# Le Worker du front d'essai (`name` de `popote-web/wrangler.jsonc`) : seul son nom entre dans le motif.
WORKER_DU_FRONT = "popote-web-essai"
# Un sous-domaine `workers.dev` est une étiquette DNS : minuscules, chiffres, tirets, 63 au plus.
SOUS_DOMAINE_WORKERS = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# Error tracking (D4) stores its data in the EU only through this ingestion host: a DSN of another region,
# or any other host, would send the errors elsewhere.
SENTRY_EU_DSN = re.compile(r"https://[0-9a-f]{32}@o[0-9]+\.ingest\.de\.sentry\.io/[0-9]+")


@lru_cache
def motif_des_apercus(compte: str) -> re.Pattern[str]:
    """Les URL d'aperçu (« version URLs ») de Cloudflare Workers du seul Worker du front, sur ce compte.

    Format : `https://<préfixe>-<worker>.<sous-domaine du compte>.workers.dev` (Cloudflare, « Preview URLs »).
    Le préfixe est l'alias (minuscules, chiffres, tirets, commençant par une lettre) ou l'empreinte de la
    version (hexadécimal) ; l'étiquette entière tient en 63 caractères. Le sous-domaine du compte est
    écrit en entier : le Worker d'un autre compte qui porterait le même nom ne passe pas.
    """
    nom = re.escape(WORKER_DU_FRONT)
    maximum = 63 - len(WORKER_DU_FRONT) - 1  # la longueur du préfixe, tiret exclu
    return re.compile(
        rf"https://[a-z0-9][a-z0-9-]{{0,{maximum - 1}}}-{nom}\.{re.escape(compte)}\.workers\.dev"
    )


class Env(StrEnum):
    local = "local"
    essai = "essai"
    prod = "prod"


class MailProvider(StrEnum):
    aucun = "aucun"  # aucun envoi : le code de connexion et les invitations sont inopérants (le défaut)
    local = "local"  # une boîte en mémoire (`BoiteDeTest`) : local seulement
    mailpit = "mailpit"  # la boîte Mailpit de la pile Supabase, par SMTP (`infra/mail_mailpit.py`) : local
    scaleway = "scaleway"  # l'envoi réel par Scaleway Transactional Email (`infra/mail_scaleway.py`)


class BankProvider(StrEnum):
    aucun = "aucun"  # aucune banque : chaque appel lève `BanqueIndisponible` (le défaut)
    enable_banking = "enable_banking"  # Enable Banking, par `infra/banque_enable.py`
    faux = "faux"  # le faux prestataire des tests : local seulement


# Une valeur que le coffre de secrets n'a pas résolue reste la référence : elle ne doit jamais servir de clé.
MARQUE_D_UNE_REFERENCE_NON_RESOLUE = "@Microsoft.KeyVault("
OCTETS_D_UNE_CLE_DE_BANQUE = 32
OCTETS_D_UNE_CLE_DE_SYNCHRO = 32


@dataclass(frozen=True)
class ReglagesBanque:
    """Les réglages de la banque décodés ; les secrets n'entrent pas dans `repr`."""

    provider: BankProvider
    base_url: str | None
    app_id: UUID | None
    private_key: bytes | None = field(repr=False)
    vault_key: bytes | None = field(repr=False)
    vault_key_id: int
    vault_key_previous: bytes | None = field(repr=False)
    vault_key_previous_id: int | None
    dedupe_key: bytes | None = field(repr=False)


def _decode_une_cle_de_banque(secret: SecretStr, nom: str) -> bytes:
    try:
        return base64.b64decode(secret.get_secret_value(), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(f"{nom} : du base64 est attendu.") from None


def _est_une_adresse_ip(hote: str) -> bool:
    try:
        ip_address(hote.strip("[]"))
    except ValueError:
        return False
    return True


def _est_local(hote: str) -> bool:
    return hote == HOTE_LOCAL_DES_CLES or hote.endswith(f".{HOTE_LOCAL_DES_CLES}")


def hote_de_l_origine_de_cle(origine: str, env: Env) -> str:
    """L'hôte d'une origine de clé d'accès, ou `ValueError` si ce n'est pas l'origine que le navigateur écrit.

    Le navigateur écrit `schéma://hôte[:port]` en minuscules, sans barre finale ni port par défaut : la
    bibliothèque compare cette chaîne telle quelle, une origine qui s'en écarte ne servirait jamais.
    Hors local : https seulement, sans port, jamais `localhost` ni une adresse IP. En local : http n'est admis
    que pour `localhost`.
    """
    try:
        morceaux = urlsplit(origine)
        hote, port = morceaux.hostname, morceaux.port
    except ValueError as erreur:
        raise ValueError("une origine mal formée") from erreur
    if hote is None or morceaux.scheme not in PORTS_PAR_DEFAUT or _est_une_adresse_ip(hote):
        raise ValueError("une origine http(s) avec un nom d'hôte, jamais une adresse IP")
    if port == PORTS_PAR_DEFAUT[morceaux.scheme] or port == 0:
        raise ValueError("un port par défaut ou nul ne s'écrit pas dans une origine")
    ecrite = f"{morceaux.scheme}://{hote}" + (f":{port}" if port is not None else "")
    if ecrite != origine or FORME_D_UN_NOM_D_HOTE.fullmatch(hote) is None:
        raise ValueError(
            "l'origine telle que le navigateur l'écrit : schéma://hôte[:port], minuscules, sans chemin"
        )
    if env is not Env.local and (morceaux.scheme != "https" or port is not None or _est_local(hote)):
        raise ValueError("hors local : https, sans port, jamais localhost")
    if env is Env.local and morceaux.scheme == "http" and not _est_local(hote):
        raise ValueError("en local, http ne passe que pour localhost")
    return hote


def _est_un_hote(hote: str) -> bool:
    """Un nom de domaine usuel ou une adresse IP littérale ; rien d'autre n'entre dans une adresse."""
    if ":" in hote:
        try:
            ip_address(hote)
        except ValueError:
            return False
        return True
    return FORME_D_UN_NOM_D_HOTE.fullmatch(hote) is not None


SUJET_VAPID = re.compile(r"(mailto:[^\s@]+@[^\s@]+|https://[^\s/@]+(/[^\s]*)?)")
# Un nom DNS en minuscules, au domaine de premier niveau alphabétique : ni adresse IP, ni port, ni chemin.
HOTE_D_IMAGE = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
# Un faux service sur la machine (http) ou un vrai service nommé hors de la liste blanche (https, sans port).
HOTE_DE_TEST = re.compile(rf"127\.0\.0\.1:[0-9]{{2,5}}|{HOTE_D_IMAGE.pattern}")
BASE64_URL_43 = re.compile(r"[A-Za-z0-9_-]{43}")


def _public_vapid_derivee(privee: SecretStr) -> str | None:
    """La clé publique VAPID qui va avec la privée, ou `None` si la privée n'est pas une clé P-256 valide."""
    texte = privee.get_secret_value()
    if BASE64_URL_43.fullmatch(texte) is None:
        return None
    try:
        cle = Vapid02.from_raw(texte.encode("ascii"))
        point = cle.public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
    except (ValueError, TypeError, binascii.Error):
        return None
    return base64.urlsafe_b64encode(point).decode("ascii").rstrip("=")


class Settings(BaseSettings):
    # hide_input_in_errors : l'erreur de démarrage ne doit jamais recopier un secret mal formé.
    model_config = SettingsConfigDict(env_prefix="POPOTE_", extra="ignore", hide_input_in_errors=True)

    # Pas de valeur par défaut : une faute dans le nom de POPOTE_ENV doit empêcher de démarrer,
    # pas démarrer en `local`, qui n'exige pas le relais.
    env: Env
    # Rôle `popote_api` (contexte personne), exigé hors local.
    database_url: SecretStr | None = None
    # Rôle `popote_internal` (contexte service). Facultatif tant que le conteneur d'essai ne l'a pas : sans
    # elle, l'application démarre avec un avertissement et `Base.service()` rend `503 service_indisponible`.
    database_url_internal: SecretStr | None = None
    relay_secret: SecretStr | None = None
    # Le poivre des clés HMAC du journal et des limites (`security/empreintes.py`). Facultatif tant que le
    # conteneur d'essai ne l'a pas : sans lui hors local, les clés manquent (journal sans clés, avertissement
    # au démarrage) ; en local il est tiré au hasard par processus. Posé, il fait 32 caractères au moins.
    identity_pepper: SecretStr | None = None
    # Les limites de connexion, comptées en base (`security/limites_base.py`, migrations 0138,
    # 0151 et 0523). Par IP : 20 essais par fenêtre de 15 min ; par COUPLE (compte, IP) : 5 essais
    # par fenêtre ; au créneau de trop, blocage de la fenêtre qui double jusqu'à
    # `connexion_attente_max_s` (24 h). Le COMPTE ENTIER, toutes IP inconnues confondues, se bloque
    # après 20 refus en 24 h, 60 min qui doublent à chaque récidive jusqu'au même plafond : la
    # force brute sur un code tient à ≈ 0,7 % par an ; un couple connu passe (S7c, 0152).
    connexion_essais_par_couple: int = Field(default=5, ge=1, le=1000)
    connexion_essais_par_ip: int = Field(default=20, ge=1, le=10000)
    connexion_fenetre_s: int = Field(default=900, ge=1, le=86400)
    connexion_essais_compte_entier: int = Field(default=20, ge=1, le=10000)
    connexion_fenetre_compte_entier_s: int = Field(default=86400, ge=1, le=86400)
    connexion_blocage_compte_entier_s: int = Field(default=3600, ge=1, le=86400)
    # Routes publiques d'invitation (B11) : par IP (/64 en IPv6) et par lien, par fenêtre, sans escalade.
    invitation_essais_par_ip: int = Field(default=30, ge=1, le=10000)
    invitation_essais_par_lien: int = Field(default=10, ge=1, le=10000)
    invitation_fenetre_s: int = Field(default=900, ge=1, le=86400)
    # La demande de nouveau lien (0252) : 10 par IP et 3 par jeton envoyé par fenêtre de 15 min, sans
    # escalade ; au plus un mail à l'hôte par lien et par 24 heures glissantes, quoi qu'il arrive.
    renouvellement_demandes_par_ip: int = Field(default=10, ge=1, le=10000)
    renouvellement_demandes_par_lien: int = Field(default=3, ge=1, le=10000)
    renouvellement_fenetre_s: int = Field(default=900, ge=1, le=86400)
    # Plafond du blocage d'un couple ou d'une IP : 24 h (S7). Les crans retombent 24 h après sa fin
    # (0149) ; avec 60 min, cinq essais par 15 min auraient laissé près de vingt essais par jour sur
    # un code de six chiffres.
    connexion_attente_max_s: int = Field(default=86400, ge=1, le=86400)
    # La demande de code par mail (`security/code_de_connexion.py`, migration 0147) : 10 demandes par IP et
    # 3 par (adresse, IP) par fenêtre de 15 min, 6 par adresse par heure ; sans escalade (le créneau de trop
    # attend la fin de la fenêtre). Le coupe-circuit global compte les mails envoyés, jamais les demandes.
    code_demandes_par_ip: int = Field(default=10, ge=1, le=10000)
    code_demandes_par_paire: int = Field(default=3, ge=1, le=10000)
    code_demandes_par_compte: int = Field(default=6, ge=1, le=10000)
    code_fenetre_s: int = Field(default=900, ge=1, le=86400)
    code_fenetre_compte_s: int = Field(default=3600, ge=1, le=86400)
    mail_global_par_fenetre: int = Field(default=60, ge=1, le=10000)
    mail_global_fenetre_s: int = Field(default=3600, ge=1, le=86400)
    # La connexion par clé d'accès (`security/connexion_par_cle.py`, migration 0154). Par IP : 20
    # vérifications par fenêtre de 15 min, avec escalade jusqu'à 1 h (`cle_attente_max_s`) ; 60 défis demandés
    # par fenêtre, sans escalade (la page de connexion en demande un à chaque chargement, pour le remplissage
    # automatique). Au plus `cle_defis_anonymes_max` défis vivants, toutes IP confondues (plafond souple).
    cle_essais_par_ip: int = Field(default=20, ge=1, le=10000)
    cle_defis_par_ip: int = Field(default=60, ge=1, le=10000)
    cle_fenetre_s: int = Field(default=900, ge=1, le=86400)
    cle_attente_max_s: int = Field(default=3600, ge=1, le=86400)
    cle_defis_anonymes_max: int = Field(default=5000, ge=1, le=1000000)
    # Clés de signature des routes `/internal/*` (spec § 3.10). Facultatives pour l'instant : sans
    # `internal_secret`, toute route interne répond 404 (fermé par défaut) et le démarrage avertit.
    # `internal_secret_precedent` sert la rotation : le nouveau secret va en `internal_secret`, l'ancien ici,
    # puis on retire l'ancien.
    internal_secret: SecretStr | None = None
    internal_secret_precedent: SecretStr | None = None
    # Sous-domaine `workers.dev` du compte Cloudflare, pour reconnaître les aperçus de fusion du front.
    # Essai seulement : la prod n'a pas d'aperçu.
    apercu_compte: str | None = None

    # L'envoi des mails (`infra/mails.py`). `local` ne se pose qu'en local. `scaleway` exige la clé d'envoi
    # et le projet ; sa clé n'est lue que par `infra/mail_scaleway.py` (test d'architecture). Hors local,
    # `scaleway` complet est OBLIGATOIRE (depuis S7 : le code par mail est la seule première connexion).
    mail_provider: MailProvider = MailProvider.aucun
    # La clé d'API dédiée à l'envoi (application IAM qui n'a que `TransactionalEmailEmailApiCreate`).
    scaleway_tem_secret_key: SecretStr | None = None
    scaleway_tem_project_id: UUID | None = None
    # L'expéditeur, sur le domaine vérifié chez TEM (`notre-popote.fr`). Sûrs dans tout environnement.
    mail_from_address: str = "bonjour@notre-popote.fr"
    mail_from_name: str = "Popote"
    # Le port SMTP de Mailpit, sur 127.0.0.1 : obligatoire avec `mail_provider=mailpit`.
    mailpit_smtp_port: int | None = Field(None, ge=1, le=65535)
    # L'origine publique du front, où pointent les liens : `<public_base_url>/invitation#<jeton>`.
    public_base_url: AnyHttpUrl | None = None
    # Local seulement : l'origine d'un front servi ailleurs que sur le port de Vite (le harnais de bout en
    # bout du front), admise en plus de celles de `ORIGINES_PAR_ENV`.
    origine_du_front_local: str | None = None

    # Clés d'accès (`infra/webauthn.py`). Sans valeur, le RP ID et les origines viennent de
    # `WEBAUTHN_PAR_ENV` (`rp_id_webauthn`, `origines_webauthn`) ; les poser sert une adresse d'essai
    # différente, et le démarrage refuse tout ce qui n'est pas une origine https dont le RP ID est un
    # suffixe. `webauthn_origins` : une liste séparée par des virgules.
    webauthn_rp_name: str = Field("Popote", min_length=1, max_length=64)
    webauthn_rp_id: str | None = None
    webauthn_origins: str | None = None

    # Le SHA du commit, posé dans l'image au build : le déploiement s'assure que c'est bien elle qui répond.
    version: str = Field("inconnue", pattern=r"^[A-Za-z0-9._-]{1,64}$")
    # Error tracking (`suivi.py`, D4): nothing is sent without it. Not a secret strictly speaking (a DSN only
    # lets one send events), kept as one so that it never reaches a log.
    sentry_dsn: SecretStr | None = None

    # Faux seulement dans les tests : le journal JSON remplace alors la configuration d'uvicorn.
    json_logs: bool = True
    # Le nom du cookie de session ne se change qu'en local, où `__Host-` et `Secure` ne passent pas partout
    # sur `http://localhost` : hors local, c'est `NOM_DU_COOKIE_DE_SESSION`, un autre nom est une erreur.
    session_cookie_name: str | None = None
    # `Secure` ne se retire qu'en local (http://localhost) ; ailleurs, le retirer est une erreur de démarrage.
    session_cookie_secure: bool = True

    # L'adresse du projet Supabase (`https://<réf>.supabase.co`). Elle donne la revendication `iss` du
    # contexte personne, que `tg_recipe_photo` lit (spec § 5.1). Sans elle, il refuse.
    supabase_url: AnyHttpUrl | None = None
    # La clé secrète du projet : avec l'adresse, elle ouvre l'administration d'Auth (`infra/auth_admin.py`).
    # Facultative pour l'instant : sans elle, l'adresse sert encore à `iss`, et chaque opération de compte
    # rend 503. Jamais sans l'adresse.
    supabase_secret_key: SecretStr | None = None
    # Les hôtes chez qui le relais des images (`api/images.py`) copie l'image d'une recette du catalogue,
    # séparés par des virgules (ceux de `recipe.image_url`, relevés sur le catalogue). Sans eux, l'image
    # d'un site ne se lit pas : la recette se montre sans photo.
    hotes_des_images: str = ""

    # La lecture des comptes bancaires (`infra/banque.py`). `aucun` : l'application démarre sans banque.
    # `enable_banking` exige les secrets ci-dessous (tout ou rien). `faux` : local seulement ; seul lui admet
    # une adresse de base (`bank_base_url`), pour viser le faux prestataire des tests.
    bank_provider: BankProvider = BankProvider.aucun
    bank_base_url: AnyHttpUrl | None = None
    bank_app_id: UUID | None = None
    # PEM PKCS8 de la clé privée de l'application, en base64 (Scaleway recommande ce codage pour une valeur
    # multiligne). Sa taille et son type sont contrôlés à la construction du signataire (`jwt_banque.py`).
    bank_private_key_b64: SecretStr | None = None
    # Clés de chiffrement des secrets de la banque : 32 octets en base64, un identifiant de clé chacune. La
    # précédente ne sert qu'à lire pendant une rotation.
    bank_vault_key: SecretStr | None = None
    bank_vault_key_id: int = Field(default=1, ge=0, le=255)
    bank_vault_key_previous: SecretStr | None = None
    bank_vault_key_previous_id: int | None = Field(default=None, ge=0, le=255)
    # Clé HMAC des clés de dédoublonnage : elle ne se tourne jamais sans migration des clés existantes.
    bank_dedupe_key: SecretStr | None = None

    # Les clés des fournisseurs de modèles (`ia/config.py`), lues sous les mêmes noms `POPOTE_*`.
    ai: AiSettings = Field(default_factory=AiSettings)
    # Les quotas du mois de Cuisiner, par foyer (`ia/quota_cuisiner.py`, spec § 4.7) : la spec ne donne aucun
    # chiffre, ceux-ci sont des valeurs de départ à trancher selon le coût du fournisseur. Zéro ferme l'usage.
    cuisiner_lectures_par_mois: int = Field(default=40, ge=0, le=10000)
    cuisiner_inventions_par_mois: int = Field(default=20, ge=0, le=10000)
    cuisiner_tickets_par_mois: int = Field(default=30, ge=0, le=10000)

    @field_validator(
        "bank_base_url",
        "bank_app_id",
        "bank_private_key_b64",
        "bank_vault_key",
        "bank_vault_key_id",
        "bank_vault_key_previous",
        "bank_vault_key_previous_id",
        "bank_dedupe_key",
        mode="before",
    )
    @classmethod
    def _reglage_de_banque_vide_vaut_absent(cls, valeur: object, info: ValidationInfo) -> object:
        if isinstance(valeur, str) and MARQUE_D_UNE_REFERENCE_NON_RESOLUE in valeur:
            raise ValueError(f"{info.field_name} : référence de secret non résolue.")
        if valeur == "":
            return 1 if info.field_name == "bank_vault_key_id" else None
        return valeur

    @field_validator("bank_vault_key", "bank_vault_key_previous", "bank_dedupe_key")
    @classmethod
    def _cle_de_banque_de_32_octets(cls, secret: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        nom = str(info.field_name)
        if secret is not None and len(_decode_une_cle_de_banque(secret, nom)) != OCTETS_D_UNE_CLE_DE_BANQUE:
            raise ValueError(f"{nom} : {OCTETS_D_UNE_CLE_DE_BANQUE} octets en base64 sont attendus.")
        return secret

    @field_validator("bank_private_key_b64")
    @classmethod
    def _cle_privee_de_banque_en_pem(cls, secret: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if secret is None:
            return secret
        contenu = _decode_une_cle_de_banque(secret, str(info.field_name))
        if not contenu.startswith(b"-----BEGIN "):
            raise ValueError(f"{info.field_name} : le base64 d'un PEM est attendu.")
        return secret

    @model_validator(mode="after")
    def _regle_la_banque(self) -> Self:
        if self.bank_base_url is not None and self.bank_provider is not BankProvider.faux:
            raise ValueError("bank_base_url : réservé à bank_provider=faux.")
        if self.bank_provider is BankProvider.faux and self.env is not Env.local:
            raise ValueError("bank_provider : « faux » est réservé à l'environnement local.")
        if self.bank_provider is BankProvider.enable_banking:
            manquants = [
                nom
                for nom in ("bank_app_id", "bank_private_key_b64", "bank_vault_key", "bank_dedupe_key")
                if getattr(self, nom) is None
            ]
            if manquants:
                raise ValueError(f"{', '.join(manquants)} : obligatoire avec bank_provider=enable_banking.")
        decodees = {
            nom: _decode_une_cle_de_banque(secret, nom)
            for nom in ("bank_vault_key", "bank_vault_key_previous", "bank_dedupe_key")
            if (secret := getattr(self, nom)) is not None
        }
        if len(set(decodees.values())) != len(decodees):
            raise ValueError(
                "bank_vault_key, bank_vault_key_previous et bank_dedupe_key : trois clés distinctes."
            )
        if (self.bank_vault_key_previous is None) != (self.bank_vault_key_previous_id is None):
            raise ValueError("bank_vault_key_previous et son identifiant se posent ensemble.")
        if self.bank_vault_key_previous_id == self.bank_vault_key_id:
            raise ValueError("bank_vault_key_previous_id : doit différer de bank_vault_key_id.")
        return self

    # Le classement des libellés par un modèle (Budget C6b, `security/classement_modele.py`) : fermé par
    # défaut, il ne s'ouvre que par décision (AIPD budget-banque § 4.2). Fermé, aucun libellé ne part.
    budget_classement_par_modele: bool = False

    # La clé HMAC du jeton de synchro des gestes hors ligne (`domain/gestures.py`), propre à l'environnement :
    # 32 octets en base64. Sans elle, la cuisine ne signe aucun jeton et tout geste hors ligne est refusé.
    # Après une rotation, l'ancienne reste 24 h en `_previous` : aucun jeton ne sert plus longtemps.
    sync_token_key: SecretStr | None = None
    sync_token_key_previous: SecretStr | None = None

    @field_validator("sync_token_key", "sync_token_key_previous", mode="before")
    @classmethod
    def _cle_de_synchro_vide_vaut_absente(cls, valeur: object, info: ValidationInfo) -> object:
        if isinstance(valeur, str) and MARQUE_D_UNE_REFERENCE_NON_RESOLUE in valeur:
            raise ValueError(f"{info.field_name} : référence de secret non résolue.")
        return None if valeur == "" else valeur

    @field_validator("sync_token_key", "sync_token_key_previous")
    @classmethod
    def _cle_de_synchro_de_32_octets(cls, secret: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        nom = str(info.field_name)
        if secret is not None and len(_decode_une_cle_de_banque(secret, nom)) != OCTETS_D_UNE_CLE_DE_SYNCHRO:
            raise ValueError(f"{nom} : {OCTETS_D_UNE_CLE_DE_SYNCHRO} octets en base64 sont attendus.")
        return secret

    @model_validator(mode="after")
    def _la_cle_de_synchro_precedente_suit_la_cle(self) -> Self:
        if self.sync_token_key_previous is not None and self.sync_token_key is None:
            raise ValueError("sync_token_key_previous : ne se pose qu'avec sync_token_key.")
        return self

    @property
    def sync_token_keys(self) -> tuple[bytes, ...]:
        """Les clés qui lisent un jeton de synchro ; la première signe."""
        return tuple(
            _decode_une_cle_de_banque(secret, nom)
            for nom in ("sync_token_key", "sync_token_key_previous")
            if (secret := getattr(self, nom)) is not None
        )

    # Les notifications push (`push/`). Les clés VAPID vont ensemble ou pas du tout ; sans elles le push est
    # désactivé. La privée est le scalaire P-256 de 32 octets en base64url, la publique le point de 65 octets.
    # `push_actif` est l'interrupteur d'urgence : il coupe l'envoi sans toucher aux clés. `push_hotes_de_test`
    # (séparés par des virgules) ne se pose qu'en local : `127.0.0.1:port`, un faux service de push en http ;
    # un nom d'hôte, un vrai service que la liste blanche ignore, en https (le Chromium d'essai de N14).
    vapid_private_key: SecretStr | None = Field(default=None, validate_default=True)
    vapid_public_key: str | None = Field(default=None, validate_default=True)
    vapid_subject: str | None = Field(default=None, validate_default=True)
    push_actif: bool = True
    push_hotes_de_test: str | None = Field(default=None, validate_default=True)

    @field_validator(
        "vapid_private_key", "vapid_public_key", "vapid_subject", "push_hotes_de_test", mode="before"
    )
    @classmethod
    def _reglage_de_push_vide_vaut_absent(cls, valeur: object) -> object:
        return None if valeur == "" else valeur

    # Les contrôles sont par champ : l'entrée d'une erreur de champ est la seule valeur refusée, jamais
    # le dictionnaire complet (clé privée comprise) que `ValidationError.errors()` rend pour un modèle.
    @field_validator("vapid_private_key")
    @classmethod
    def _la_privee_vapid_est_une_cle_p256(cls, privee: SecretStr | None) -> SecretStr | None:
        if privee is not None and _public_vapid_derivee(privee) is None:
            raise ValueError("vapid_private_key : 32 octets en base64url sans remplissage sont attendus.")
        return privee

    @field_validator("vapid_public_key")
    @classmethod
    def _la_publique_vapid_va_avec_la_privee(cls, publique: str | None, info: ValidationInfo) -> str | None:
        privee: SecretStr | None = info.data.get("vapid_private_key")
        if "vapid_private_key" not in info.data:
            return publique  # la privée est déjà refusée : une seule erreur à lire
        if (privee is None) != (publique is None):
            raise ValueError("vapid_private_key et vapid_public_key se posent ensemble.")
        if privee is not None and _public_vapid_derivee(privee) != publique:
            raise ValueError("vapid_public_key : ce n'est pas la clé publique de vapid_private_key.")
        return publique

    @field_validator("vapid_subject")
    @classmethod
    def _le_sujet_vapid_est_un_mailto_ou_un_https(cls, sujet: str | None, info: ValidationInfo) -> str | None:
        if sujet is None:
            if info.data.get("vapid_private_key") is not None:
                raise ValueError("vapid_subject : obligatoire avec les clés VAPID.")
            return sujet
        if not SUJET_VAPID.fullmatch(sujet):
            raise ValueError("vapid_subject : « mailto:<adresse> » ou « https://<hôte> » est attendu.")
        return sujet

    @field_validator("push_hotes_de_test")
    @classmethod
    def _les_hotes_de_test_sont_locaux(cls, hotes: str | None, info: ValidationInfo) -> str | None:
        if hotes is None:
            return hotes
        if info.data.get("env") is not Env.local:
            raise ValueError("push_hotes_de_test : réservé à l'environnement local.")
        if not all(HOTE_DE_TEST.fullmatch(hote.strip()) for hote in hotes.split(",")):
            raise ValueError(
                "push_hotes_de_test : « 127.0.0.1:<port> » ou un nom d'hôte, séparés par des virgules."
            )
        return hotes

    @field_validator("hotes_des_images")
    @classmethod
    def _un_hote_d_image_est_un_nom_public(cls, hotes: str) -> str:
        if hotes and not all(HOTE_D_IMAGE.fullmatch(hote.strip()) for hote in hotes.split(",")):
            raise ValueError("hotes_des_images : des noms d'hôte en minuscules, séparés par des virgules.")
        return hotes

    @property
    def hotes_des_images_admis(self) -> frozenset[str]:
        return frozenset(hote.strip() for hote in self.hotes_des_images.split(",") if hote.strip())

    @property
    def push_enabled(self) -> bool:
        """Vrai si les clés sont posées et que l'interrupteur d'urgence n'est pas coupé."""
        return self.push_actif and self.vapid_private_key is not None

    @property
    def push_hotes_de_test_poses(self) -> frozenset[str]:
        if self.push_hotes_de_test is None:
            return frozenset()
        return frozenset(hote.strip() for hote in self.push_hotes_de_test.split(",") if hote.strip())

    @property
    def banque(self) -> ReglagesBanque:
        def octets(nom: str) -> bytes | None:
            secret: SecretStr | None = getattr(self, nom)
            return None if secret is None else _decode_une_cle_de_banque(secret, nom)

        return ReglagesBanque(
            provider=self.bank_provider,
            base_url=None if self.bank_base_url is None else str(self.bank_base_url),
            app_id=self.bank_app_id,
            private_key=octets("bank_private_key_b64"),
            vault_key=octets("bank_vault_key"),
            vault_key_id=self.bank_vault_key_id,
            vault_key_previous=octets("bank_vault_key_previous"),
            vault_key_previous_id=self.bank_vault_key_previous_id,
            dedupe_key=octets("bank_dedupe_key"),
        )

    @field_validator("supabase_url", "supabase_secret_key", mode="before")
    @classmethod
    def _valeur_vide_vaut_absente(cls, valeur: object) -> object:
        # Une variable posée à vide (comme `database_url`) vaut « absente », pas une erreur de démarrage.
        return None if valeur == "" else valeur

    @field_validator("supabase_url")
    @classmethod
    def _adresse_du_projet_seulement(
        cls, adresse: AnyHttpUrl | None, info: ValidationInfo
    ) -> AnyHttpUrl | None:
        """L'origine du projet, rien d'autre : elle donne `iss` et reçoit la clé secrète."""
        if adresse is None:
            return None
        hote = (adresse.host or "").strip("[]")
        if (
            adresse.path not in ("", "/")  # un chemin donnerait un `iss` faux sans rien dire
            or adresse.query
            or adresse.fragment
            or adresse.username
            or adresse.password
            or not _est_un_hote(hote)
            or adresse.port == 0
        ):
            raise ValueError("supabase_url : l'adresse du projet seulement, sans chemin ni requête.")
        # La clé secrète voyage vers cette adresse : jamais en clair, sauf vers la pile locale.
        if adresse.scheme == "http" and not (info.data.get("env") is Env.local and hote in HOTES_LOCAUX):
            raise ValueError("supabase_url : https obligatoire (http seulement vers l'hôte local, en local).")
        return adresse

    @field_validator("sentry_dsn", mode="before")
    @classmethod
    def _empty_dsn_is_absent(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("sentry_dsn")
    @classmethod
    def _dsn_of_the_eu_ingestion_only(cls, dsn: SecretStr | None) -> SecretStr | None:
        if dsn is not None and not SENTRY_EU_DSN.fullmatch(dsn.get_secret_value()):
            raise ValueError("sentry_dsn : le DSN d'un projet Sentry de la région UE (ingest.de.sentry.io).")
        return dsn

    @field_validator("scaleway_tem_secret_key", "scaleway_tem_project_id", mode="before")
    @classmethod
    def _reglage_d_envoi_vide_vaut_absent(cls, valeur: object) -> object:
        return None if valeur == "" else valeur

    @field_validator("mail_from_address")
    @classmethod
    def _adresse_d_expedition_bien_formee(cls, adresse: str) -> str:
        if not adresse_d_expedition_valide(adresse):
            raise ValueError(
                f"mail_from_address : une adresse simple de {DOMAINE_D_ENVOI_VERIFIE} (ASCII, sans blanc)."
            )
        return adresse

    @field_validator("mail_from_name")
    @classmethod
    def _nom_d_expediteur_bien_forme(cls, nom: str) -> str:
        if not nom_d_expediteur_valide(nom):
            raise ValueError(
                f"mail_from_name : un nom affichable, {LONGUEUR_MAX_DU_NOM_D_EXPEDITEUR} caractères au plus."
            )
        return nom

    @model_validator(mode="after")
    def _scaleway_exige_la_cle_et_le_projet(self) -> Self:
        if self.mail_provider is not MailProvider.scaleway:
            return self
        for nom in ("scaleway_tem_secret_key", "scaleway_tem_project_id"):
            if getattr(self, nom) is None:
                raise ValueError(f"{nom} est obligatoire avec mail_provider=scaleway.")
        return self

    @model_validator(mode="after")
    def _mailpit_exige_son_port(self) -> Self:
        if self.mail_provider is MailProvider.mailpit and self.mailpit_smtp_port is None:
            raise ValueError("mailpit_smtp_port est obligatoire avec mail_provider=mailpit.")
        return self

    @field_validator("origine_du_front_local")
    @classmethod
    def _origine_du_front_local_bien_formee(cls, origine: str | None, info: ValidationInfo) -> str | None:
        if origine is None or origine == "":
            return None
        if info.data.get("env") is not Env.local:
            raise ValueError("origine_du_front_local : réservée au local.")
        forme = FORME_DE_L_ORIGINE_DU_FRONT_LOCAL.fullmatch(origine)
        if forme is None or int(forme.group(1)) > 65535:
            raise ValueError(
                "origine_du_front_local : http://localhost:<port> ou http://127.0.0.1:<port>, rien d'autre."
            )
        return origine

    @field_validator("webauthn_rp_id", "webauthn_origins", mode="before")
    @classmethod
    def _valeur_de_cle_vide_vaut_absente(cls, valeur: object) -> object:
        return None if valeur == "" else valeur

    @field_validator("public_base_url", mode="before")
    @classmethod
    def _adresse_publique_vide_vaut_absente(cls, valeur: object) -> object:
        return None if valeur == "" else valeur

    @field_validator("public_base_url")
    @classmethod
    def _origine_du_front_seulement(
        cls, adresse: AnyHttpUrl | None, info: ValidationInfo
    ) -> AnyHttpUrl | None:
        """L'origine, rien d'autre : un chemin, une requête ou un fragment fausseraient le lien du mail."""
        if adresse is None:
            return None
        hote = (adresse.host or "").strip("[]")
        if (
            adresse.path not in ("", "/")
            or adresse.query
            or adresse.fragment
            or adresse.username
            or adresse.password
            or not _est_un_hote(hote)
            or adresse.port == 0
        ):
            raise ValueError("public_base_url : l'origine du front seulement, sans chemin ni requête.")
        if adresse.scheme == "http" and not (info.data.get("env") is Env.local and hote in HOTES_LOCAUX):
            raise ValueError(
                "public_base_url : https obligatoire (http seulement vers l'hôte local, en local)."
            )
        return adresse

    @field_validator("identity_pepper", mode="before")
    @classmethod
    def _poivre_vide_vaut_absent(cls, valeur: object) -> object:
        return None if valeur == "" else valeur

    @field_validator("identity_pepper")
    @classmethod
    def _poivre_assez_long(cls, poivre: SecretStr | None) -> SecretStr | None:
        if poivre is None:
            return None
        # Un retour à la ligne de fin (secret lu dans un fichier) ne compte ni dans la longueur ni la clé.
        propre = poivre.get_secret_value().strip()
        if len(propre) < LONGUEUR_MINIMALE_DU_POIVRE:
            raise ValueError(f"identity_pepper : {LONGUEUR_MINIMALE_DU_POIVRE} caractères au moins.")
        return SecretStr(propre)

    @property
    def rp_id_webauthn(self) -> str:
        """Le RP ID des clés d'accès : celui qui est posé, sinon celui de l'environnement."""
        return self.webauthn_rp_id or WEBAUTHN_PAR_ENV[self.env.value][0]

    @property
    def origines_webauthn(self) -> frozenset[str]:
        """Les origines d'où une réponse de clé est admise : exactes, jamais déduites de la requête."""
        if self.webauthn_origins is None:
            return WEBAUTHN_PAR_ENV[self.env.value][1]
        return frozenset(origine.strip() for origine in self.webauthn_origins.split(","))

    @model_validator(mode="after")
    def _regle_les_cles_d_acces(self) -> Self:
        rp_id = self.rp_id_webauthn
        # Le RP ID est le suffixe de l'hôte de chaque origine (plus bas) : une adresse IP, `localhost` hors
        # local ou une écriture non canonique ne passent donc pas. Reste le nom sans point (`com`).
        if "." not in rp_id and rp_id != HOTE_LOCAL_DES_CLES:
            raise ValueError("webauthn_rp_id : un nom de domaine (localhost en local seulement).")
        if (
            self.env is not Env.local
            and rp_id != DOMAINE_DES_CLES
            and not rp_id.endswith(f".{DOMAINE_DES_CLES}")
        ):
            raise ValueError(f"webauthn_rp_id : {DOMAINE_DES_CLES} ou l'un de ses sous-domaines hors local.")
        for origine in self.origines_webauthn:
            try:
                hote = hote_de_l_origine_de_cle(origine, self.env)
            except ValueError as erreur:
                raise ValueError(f"webauthn_origins : {erreur}.") from erreur
            if hote != rp_id and not hote.endswith(f".{rp_id}"):
                raise ValueError("webauthn_rp_id : l'hôte de chaque origine, ou un domaine parent.")
        if self.cle_attente_max_s < self.cle_fenetre_s:
            # `prend_un_creneau` refuse un plafond plus court que la fenêtre : mieux vaut échouer au
            # démarrage.
            raise ValueError("cle_attente_max_s : au moins cle_fenetre_s.")
        return self

    @property
    def emetteur_des_jetons(self) -> str | None:
        """La revendication `iss` que PostgREST pose pour une personne connectée : `<projet>/auth/v1`."""
        return f"{str(self.supabase_url).rstrip('/')}/auth/v1" if self.supabase_url else None

    @property
    def secrets_internes(self) -> tuple[bytes, ...]:
        """Les secrets qui signent les routes internes, le courant d'abord ; vide : routes fermées."""
        secrets = (self.internal_secret, self.internal_secret_precedent)
        return tuple(s.get_secret_value().encode("ascii") for s in secrets if s and s.get_secret_value())

    @property
    def relais_exige(self) -> bool:
        return self.env is not Env.local

    @field_validator("supabase_secret_key")
    @classmethod
    def _cle_secrete_transmissible(cls, valeur: SecretStr | None) -> SecretStr | None:
        """La clé voyage dans un en-tête : ASCII visible seulement (un défaut serait recopié par httpx)."""
        if valeur is None:
            return None
        if not est_valeur_d_en_tete(valeur.get_secret_value()):
            raise ValueError("supabase_secret_key : caractères ASCII visibles seulement, non vide.")
        return valeur

    @model_validator(mode="after")
    def _la_cle_secrete_exige_l_adresse(self) -> Self:
        if self.supabase_secret_key is not None and self.supabase_url is None:
            raise ValueError("supabase_secret_key sans supabase_url : poser l'adresse du projet aussi.")
        return self

    @model_validator(mode="after")
    def _le_plafond_d_attente_couvre_la_fenetre(self) -> Self:
        # La base refuse un plafond plus court que la fenêtre, ou que le premier blocage du compte entier
        # qu'il borne (0523) : échouer au démarrage plutôt qu'à la connexion.
        if self.connexion_attente_max_s < self.connexion_fenetre_s:
            raise ValueError("connexion_attente_max_s : au moins connexion_fenetre_s.")
        if self.connexion_blocage_compte_entier_s > self.connexion_attente_max_s:
            raise ValueError("connexion_blocage_compte_entier_s : au plus connexion_attente_max_s.")
        return self

    @property
    def nom_du_cookie_de_session(self) -> str:
        return self.session_cookie_name or NOM_DU_COOKIE_DE_SESSION

    @model_validator(mode="after")
    def _regle_le_cookie_de_session(self) -> Self:
        if self.env is not Env.local and not self.session_cookie_secure:
            raise ValueError("session_cookie_secure ne se retire qu'en local.")
        nom = self.session_cookie_name
        if nom is None:
            return self
        if self.env is not Env.local and nom != NOM_DU_COOKIE_DE_SESSION:
            raise ValueError("session_cookie_name ne se change qu'en local.")
        if FORME_D_UN_NOM_DE_COOKIE.fullmatch(nom) is None:
            raise ValueError("session_cookie_name : lettres, chiffres, _ et - seulement (64 au plus).")
        return self

    @property
    def origines(self) -> frozenset[str]:
        if self.origine_du_front_local is None:
            return ORIGINES_PAR_ENV[self.env.value]
        return ORIGINES_PAR_ENV[self.env.value] | {self.origine_du_front_local}

    def origine_admise(self, origine: str) -> bool:
        """Une origine exacte de l'environnement, ou, sur l'essai, une URL d'aperçu du front."""
        if origine in self.origines:
            return True
        return (
            self.apercu_compte is not None
            and motif_des_apercus(self.apercu_compte).fullmatch(origine) is not None
        )

    @model_validator(mode="after")
    def _apercu_seulement_sur_l_essai(self) -> Self:
        if self.apercu_compte is None:
            return self
        if self.env is not Env.essai:
            raise ValueError("apercu_compte : réservé à l'essai, la prod et le local n'ont pas d'aperçu.")
        if not SOUS_DOMAINE_WORKERS.fullmatch(self.apercu_compte):
            raise ValueError("apercu_compte : un sous-domaine workers.dev (minuscules, chiffres, tirets).")
        return self

    @model_validator(mode="after")
    def _controle_les_secrets_internes(self) -> Self:
        # Une variable posée à vide vaut « absente » ; un secret posé doit être sûr, dans tout environnement.
        for nom in ("internal_secret", "internal_secret_precedent"):
            valeur = getattr(self, nom)
            secret = valeur.get_secret_value() if valeur else ""
            if secret and not secret.isascii():
                raise ValueError(f"{nom} : caractères ASCII uniquement.")
            if secret and len(secret) < LONGUEUR_MINIMALE_DU_SECRET:
                raise ValueError(f"{nom} : {LONGUEUR_MINIMALE_DU_SECRET} caractères au moins.")
        secrets = self.secrets_internes
        relais = self.relay_secret.get_secret_value().encode() if self.relay_secret else b""
        if len(set(secrets)) < len(secrets) or (relais and relais in secrets):
            # Le Worker du relais connaît `relay_secret` : égal à la clé interne, il pourrait signer.
            raise ValueError("Les secrets internes et celui du relais doivent être trois valeurs distinctes.")
        if len(self.secrets_internes) == 1 and self.internal_secret_precedent:
            raise ValueError("internal_secret_precedent sans internal_secret : la rotation pose les deux.")
        return self

    @model_validator(mode="after")
    def _exige_le_necessaire_hors_local(self) -> Self:
        secret = self.relay_secret.get_secret_value() if self.relay_secret else ""
        if not secret.isascii():
            # L'en-tête HTTP reçu est comparé en octets : un secret hors ASCII ne se transmet pas sûrement.
            raise ValueError("relay_secret : caractères ASCII uniquement.")
        if not self.relais_exige:
            return self
        if len(secret) < LONGUEUR_MINIMALE_DU_SECRET:
            raise ValueError(
                f"relay_secret est obligatoire hors local, {LONGUEUR_MINIMALE_DU_SECRET} caractères au moins."
            )
        if self.database_url is None:
            raise ValueError("database_url est obligatoire hors local.")
        return self

    @model_validator(mode="after")
    def _hors_local_le_courrier_part_par_scaleway(self) -> Self:
        # Le code par mail est la seule première connexion : sans envoi réel, plus personne n'entre. La
        # complétude de `scaleway` (clé, projet) est contrôlée par `_scaleway_exige_la_cle_et_le_projet`.
        if self.relais_exige and self.mail_provider is not MailProvider.scaleway:
            raise ValueError(
                "mail_provider : « scaleway » est obligatoire hors local (clé d'envoi et projet)."
            )
        return self
