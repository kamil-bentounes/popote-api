#!/usr/bin/env python3
"""Relève ce qu'Enable Banking fait vraiment, avant d'écrire le code de la banque (plan Budget, K0).

Deux parcours, une seule sortie : `docs/preuves-banque.md`, qui ne reçoit que des noms de champs, des valeurs
d'énumération et des nombres.
- `--bac-a-sable` : l'application SANDBOX et le « Mock ASPSP » (accord, retour, comptes, soldes, pages
  d'opérations, rejeu du code, plafond de lectures sans la personne). Elle demande de coller l'adresse où le
  navigateur atterrit après l'accord.
- `--reel` : l'application PRODUCTION restreinte, `GET /application` et `GET /aspsps?country=FR` seulement
  (métadonnées publiques, aucune donnée de compte). Écrit aussi `tests/fixtures/banque/aspsps_fr.json`.
- `--a-blanc` : dit ce que le parcours ferait, ne lit pas la clé et n'émet aucune requête.

Usage (clé privée de l'application copiée dans le presse-papiers de Windows ; il est vidé ensuite) :
    uv run python ops/banque_essai.py --a-blanc --bac-a-sable --application-id <uuid>
    uv run python ops/banque_essai.py --bac-a-sable --application-id <uuid>
    uv run python ops/banque_essai.py --reel --application-id <uuid>
`--cle-saisie` lit à la place, sans écho, le PEM encodé en base64 sur une seule ligne ; `--cle <fichier>`
lit la clé enregistrée sur le poste, dans un fichier ordinaire à soi que personne d'autre ne peut lire.

Garde-fous : refuse un parcours dont l'environnement de l'application n'est pas celui demandé ; n'écrit ni
la clé, ni le jeton, ni le `code`, le `state` ou l'identifiant de session ; refuse d'écrire une valeur qui
a la forme d'un IBAN. Il ne lit aucune variable d'environnement (hors celles d'OpenSSL pour le TLS).
Codes de sortie : 0 relevé complet (ou à blanc), 1 réponse inattendue, 2 accès impossible ou garde-fou.
"""

import argparse
import base64
import getpass
import json
import logging
import os
import re
import secrets
import ssl
import stat
import subprocess
import sys
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit
from uuid import UUID

import httpx

from popote_api.infra.banque_enable import OCTETS_MAX_LISTE_DE_BANQUES
from popote_api.infra.jwt_banque import CleRefusee, SignataireBanque

BASE_URL = "https://api.enablebanking.com"
JOURS_DE_CONSENTEMENT = 10
REQUETES_DE_DONNEES_MAX = 6
PAGES_MAX = 3
OCTETS_MAX_REPONSE = 1024 * 1024
OCTETS_MAX_FICHIER_DE_CLE = 64 * 1024
DELAI_CONNEXION_S = 3.0
DELAI_LECTURE_S = 15.0
ADRESSE_DE_RETOUR_PAR_DEFAUT = "http://localhost:5173/budget/banque/retour"
NOM_DU_MOCK = "Mock ASPSP"
GROUPES_A_RELEVER = ("credit agricole", "caisse d'epargne", "banque populaire")
DOSSIER_DU_DEPOT = Path(__file__).resolve().parents[1]
PREUVES_PAR_DEFAUT = DOSSIER_DU_DEPOT / "docs" / "preuves-banque.md"
BANQUES_PAR_DEFAUT = DOSSIER_DU_DEPOT / "tests" / "fixtures" / "banque" / "aspsps_fr.json"

IDENTIFIANT = re.compile(r"[A-Za-z0-9_-]{1,128}")
JETON = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
CLE_DE_RELEVE = re.compile(r"[a-z][a-z0-9_]{0,47}")
CODE_D_ERREUR = re.compile(r"[A-Z][A-Z_]{0,63}")
NOM_DE_BANQUE = re.compile(r"[^\W_][\w .'&()/\-]{0,79}")
FORME_D_UN_IBAN = re.compile(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}")
PLAGE_DES_ESSAIS = "<!-- essai:{mode}:{bord} -->"

Sortie = Callable[[str], None]


class EssaiError(Exception):
    """Base des erreurs du script. Le texte n'en contient ni clé, ni jeton, ni donnée de compte."""


class AccesError(EssaiError):
    """Un accès est impossible ou un garde-fou refuse de continuer : sortie 2."""


class EcartError(EssaiError):
    """Le prestataire a rendu autre chose que ce que le contrat promet : sortie 1."""


class ValeurRefusee(EssaiError):
    """Une valeur à écrire n'est ni un nom, ni une énumération, ni un nombre."""


def ressemble_a_un_iban(texte: str) -> bool:
    return FORME_D_UN_IBAN.fullmatch(texte.replace(" ", "").upper()) is not None


@dataclass(frozen=True)
class Releve:
    """Une ligne du document de preuves : seuls un nombre, un booléen ou des noms y entrent."""

    inconnue: str
    cle: str
    valeur: int | bool | tuple[str, ...]

    def __post_init__(self) -> None:
        if not CLE_DE_RELEVE.fullmatch(self.cle) or not re.fullmatch(r"[NCK]\d{1,2}|contrat", self.inconnue):
            raise ValeurRefusee("clé ou inconnue de relevé invalide")
        if (
            isinstance(self.valeur, int)
            and not isinstance(self.valeur, bool)
            and not 0 <= self.valeur <= 10**9
        ):
            raise ValeurRefusee(f"nombre hors bornes pour {self.cle}")
        if isinstance(self.valeur, tuple):
            for mot in self.valeur:
                if not est_un_nom(mot):
                    raise ValeurRefusee(f"valeur refusée pour {self.cle}")

    def rendu(self) -> str:
        if isinstance(self.valeur, bool):
            return "oui" if self.valeur else "non"
        if isinstance(self.valeur, int):
            return str(self.valeur)
        return ", ".join(self.valeur) or "aucun"


def est_un_nom(texte: str) -> bool:
    return JETON.fullmatch(texte) is not None and not ressemble_a_un_iban(texte)


def noms_des_champs(objet: Any) -> tuple[str, ...]:
    """Les noms de champs d'un objet JSON qui ont la forme d'un nom ; rien de ce qu'ils contiennent."""
    if not isinstance(objet, dict):
        return ()
    return tuple(sorted(nom for nom in objet if isinstance(nom, str) and est_un_nom(nom)))


def enumerations(valeurs: Any) -> tuple[str, ...]:
    """Les valeurs d'une énumération vues, triées ; une valeur de forme étrangère est écartée."""
    if not isinstance(valeurs, (list, tuple, set)):
        return ()
    return tuple(sorted({v for v in valeurs if isinstance(v, str) and est_un_nom(v)}))


@dataclass(frozen=True)
class Reponse:
    status: int
    corps: Any = field(repr=False)
    octets: int = 0

    def objet(self) -> dict[str, Any]:
        return self.corps if isinstance(self.corps, dict) else {}

    def erreur(self) -> str | None:
        """La valeur `error` du prestataire si elle a la forme d'un code ; jamais son message."""
        code = self.objet().get("error")
        return code if isinstance(code, str) and CODE_D_ERREUR.fullmatch(code) else None

    def decrit(self) -> str:
        return f"HTTP {self.status}, code={self.erreur()}"


class Client:
    """Appelle Enable Banking : aucune redirection suivie, réponse bornée, rien n'est journalisé."""

    def __init__(
        self,
        signataire: SignataireBanque,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._signataire = signataire
        self._http = httpx.Client(
            base_url=BASE_URL,
            transport=transport,
            verify=ssl.create_default_context(),
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(DELAI_LECTURE_S, connect=DELAI_CONNEXION_S),
        )
        self.requetes: list[tuple[str, str]] = []

    def __repr__(self) -> str:
        return f"Client(requetes={len(self.requetes)})"

    def ferme(self) -> None:
        self._http.close()

    def appelle(
        self,
        methode: str,
        chemin: str,
        *,
        params: dict[str, str] | None = None,
        corps: Any = None,
        octets_max: int = OCTETS_MAX_REPONSE,
    ) -> Reponse:
        jeton = self._signataire.jeton()
        self.requetes.append((methode, chemin))
        try:
            with self._http.stream(
                methode,
                chemin,
                params=params,
                json=corps,
                headers={"Authorization": f"Bearer {jeton}", "User-Agent": "popote"},
            ) as reponse:
                lu = b""
                for morceau in reponse.iter_bytes():
                    lu += morceau
                    if len(lu) > octets_max:
                        raise EcartError("réponse trop grosse")
                status = reponse.status_code
        except httpx.HTTPError as erreur:
            raise AccesError(f"appel impossible ({type(erreur).__name__})") from None
        try:
            return Reponse(status, json.loads(lu) if lu else None, len(lu))
        except ValueError:
            return Reponse(status, None, len(lu))

    def attend(self, reponse: Reponse, etape: str) -> dict[str, Any]:
        if reponse.status != 200 or not isinstance(reponse.corps, dict):
            raise EcartError(f"{etape} : {reponse.decrit()}")
        return reponse.corps


@dataclass(frozen=True)
class Retour:
    """L'adresse de retour collée : les noms de ses paramètres et le code `error`, jamais le reste."""

    noms: tuple[str, ...]
    erreur: str | None
    code: str | None = field(repr=False)
    etat: str | None = field(repr=False)


def lis_le_retour(adresse: str) -> Retour:
    parametres = parse_qs(urlsplit(adresse.strip()).query, keep_blank_values=True)

    def premier(nom: str) -> str | None:
        valeurs = parametres.get(nom)
        return valeurs[0] if valeurs and valeurs[0] else None

    erreur = premier("error")
    return Retour(
        noms=tuple(sorted(nom for nom in parametres if est_un_nom(nom))),
        erreur=erreur if erreur and re.fullmatch(r"[a-z_]{1,64}", erreur) else None,
        code=premier("code"),
        etat=premier("state"),
    )


@dataclass
class Moyens:
    """Les effets du script, remplaçables par les tests."""

    presse_papiers: Callable[[], str]
    vide_le_presse_papiers: Callable[[], None]
    saisie_secrete: Callable[[str], str]
    saisie: Callable[[str], str]
    sortie: Sortie
    horloge: Callable[[], float] = time.time
    transport: httpx.BaseTransport | None = None


def _powershell(commande: str) -> str:
    try:
        resultat = subprocess.run(  # noqa: S603 (commande fixe, aucune donnée venue de l'extérieur)
            ["powershell.exe", "-NoProfile", "-Command", commande],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise AccesError("presse-papiers de Windows illisible : utiliser --cle-saisie") from None
    return resultat.stdout


def copie_dans_le_presse_papiers_de_windows(texte: str) -> None:
    _powershell("Set-Clipboard -Value @'\n" + texte + "\n'@")


def vide_le_presse_papiers_de_windows() -> None:
    _powershell("Set-Clipboard -Value ' '")


def moyens_reels() -> Moyens:
    return Moyens(
        presse_papiers=lambda: _powershell("Get-Clipboard -Raw"),
        vide_le_presse_papiers=vide_le_presse_papiers_de_windows,
        saisie_secrete=getpass.getpass,
        saisie=input,
        sortie=print,
    )


def lis_le_fichier_de_cle(chemin: Path) -> bytes:
    """Lit une clé privée enregistrée sur le poste : un fichier ordinaire à soi, que personne d'autre ne lit.

    Les vérifications portent sur le fichier ouvert, pas sur son chemin : un lien posé entre-temps ne passe
    pas.
    """
    try:
        descripteur = os.open(chemin, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise AccesError("fichier de clé introuvable, illisible ou lien symbolique") from None
    try:
        etat = os.fstat(descripteur)
        if not stat.S_ISREG(etat.st_mode) or etat.st_uid != os.getuid():
            raise AccesError("le fichier de clé n'est pas un fichier ordinaire à soi")
        if stat.S_IMODE(etat.st_mode) & 0o077:
            raise AccesError("le fichier de clé est lisible par d'autres : chmod 600 attendu")
        with os.fdopen(descripteur, "rb", closefd=False) as fichier:
            contenu = fichier.read(OCTETS_MAX_FICHIER_DE_CLE + 1)
    finally:
        os.close(descripteur)
    if len(contenu) > OCTETS_MAX_FICHIER_DE_CLE:
        raise AccesError("fichier de clé trop gros")
    return contenu


def lis_la_cle(
    cle_saisie: bool, application_id: str, moyens: Moyens, fichier: Path | None = None
) -> SignataireBanque:
    """Lit la clé privée ; le presse-papiers, s'il a servi, est vidé dans tous les cas, clé valide ou non."""
    pem = lis_le_fichier_de_cle(fichier) if fichier is not None else _lis_la_cle_donnee(cle_saisie, moyens)
    try:
        return SignataireBanque(pem.strip(), application_id, moyens.horloge)
    except CleRefusee as erreur:
        raise AccesError(str(erreur)) from None


def _lis_la_cle_donnee(cle_saisie: bool, moyens: Moyens) -> bytes:
    try:
        if cle_saisie:
            pem = base64.b64decode(moyens.saisie_secrete("Clé privée (PEM en base64, une ligne) : "))
        else:
            pem = moyens.presse_papiers().encode()
    except ValueError:
        raise AccesError("clé illisible") from None
    finally:
        if not cle_saisie:
            moyens.vide_le_presse_papiers()
    return pem


def releve_l_application(client: Client, environnement: str) -> list[Releve]:
    """`GET /application` ; refuse un parcours dont l'environnement n'est pas celui qu'on annonce."""
    corps = client.attend(client.appelle("GET", "/application"), "application")
    if corps.get("environment") != environnement:
        raise AccesError(f"l'application n'est pas en {environnement} : parcours refusé")
    pays = corps.get("countries")
    services = corps.get("services")
    return [
        Releve("contrat", "champs_de_l_application", noms_des_champs(corps)),
        Releve("contrat", "application_active", corps.get("active") is True),
        Releve("contrat", "adresses_de_retour_enregistrees", len(corps.get("redirect_urls") or [])),
        Releve("contrat", "pays_de_l_application", enumerations(pays)),
        Releve("contrat", "services_de_l_application", enumerations(services)),
    ]


def liste_des_banques(client: Client, pays: str) -> tuple[list[dict[str, Any]], Releve]:
    """Les banques d'un pays, et la taille de la liste (l'appli la borne à `OCTETS_MAX_LISTE_DE_BANQUES`)."""
    reponse = client.appelle(
        "GET", "/aspsps", params={"country": pays}, octets_max=OCTETS_MAX_LISTE_DE_BANQUES
    )
    banques = client.attend(reponse, "banques").get("aspsps")
    if not isinstance(banques, list):
        raise EcartError("banques : liste absente")
    taille = Releve("contrat", f"octets_de_la_liste_{pays.lower()}", reponse.octets)
    return [banque for banque in banques if isinstance(banque, dict)], taille


def sans_accent(texte: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texte) if not unicodedata.combining(c)).casefold()


def banque_publique(banque: dict[str, Any]) -> dict[str, Any] | None:
    """Les seuls champs publics gardés d'une banque ; `None` si son nom n'a pas la forme d'un nom."""
    nom, pays = banque.get("name"), banque.get("country")
    if not (isinstance(nom, str) and NOM_DE_BANQUE.fullmatch(nom) and not ressemble_a_un_iban(nom)):
        return None
    if not (isinstance(pays, str) and re.fullmatch(r"[A-Z]{2}", pays)):
        return None
    groupe = banque.get("group")
    nom_du_groupe = groupe.get("name") if isinstance(groupe, dict) else None
    return {
        "name": nom,
        "country": pays,
        "group": nom_du_groupe
        if isinstance(nom_du_groupe, str) and NOM_DE_BANQUE.fullmatch(nom_du_groupe)
        else None,
        "maximum_consent_validity": banque.get("maximum_consent_validity")
        if isinstance(banque.get("maximum_consent_validity"), int)
        else None,
        "required_psu_headers": list(enumerations(banque.get("required_psu_headers"))),
    }


def parcours_reel(client: Client) -> tuple[list[Releve], list[dict[str, Any]]]:
    releves = releve_l_application(client, "PRODUCTION")
    banques, taille = liste_des_banques(client, "FR")
    releves.append(taille)
    publiques = [p for b in banques if (p := banque_publique(b))]
    en_tetes: set[str] = set()
    for banque in publiques:
        en_tetes.update(banque["required_psu_headers"])
    validites = [b["maximum_consent_validity"] for b in publiques if b["maximum_consent_validity"]]
    releves += [
        Releve("N1", "banques_de_france", len(publiques)),
        Releve(
            "N3", "banques_avec_en_tetes_psu_requis", sum(1 for b in publiques if b["required_psu_headers"])
        ),
        Releve("N3", "en_tetes_psu_vus", tuple(sorted(e for e in en_tetes if est_un_nom(e)))),
        Releve("contrat", "validite_maximale_du_consentement_min_s", min(validites, default=0)),
        Releve("contrat", "validite_maximale_du_consentement_max_s", max(validites, default=0)),
    ]
    for marque in GROUPES_A_RELEVER:
        cle = re.sub(r"\W+", "_", marque)
        concernees = [b for b in publiques if marque in sans_accent(b["name"])]
        groupes = {b["group"] for b in concernees if b["group"]}
        releves += [
            Releve("N1", f"entrees_{cle}", len(concernees)),
            Releve("N1", f"groupes_distincts_{cle}", len(groupes)),
        ]
    return releves, sorted(publiques, key=lambda b: (b["country"], b["name"]))


def adresse_de_la_banque_valide(adresse: str) -> bool:
    morceaux = urlsplit(adresse)
    hote = morceaux.hostname or ""
    return morceaux.scheme == "https" and (hote == "enablebanking.com" or hote.endswith(".enablebanking.com"))


def demande_l_accord(client: Client, mock: dict[str, Any], adresse_de_retour: str, moyens: Moyens) -> Retour:
    """Démarre un accord chez le Mock, puis lit l'adresse collée par la personne ; le `state` est vérifié."""
    maintenant = datetime.fromtimestamp(moyens.horloge(), UTC)
    validite_s = min(JOURS_DE_CONSENTEMENT * 86_400, int(mock.get("maximum_consent_validity") or 86_400))
    etat = secrets.token_hex(16)
    corps = client.attend(
        client.appelle(
            "POST",
            "/auth",
            corps={
                "access": {
                    "valid_until": datetime.fromtimestamp(
                        maintenant.timestamp() + validite_s, UTC
                    ).isoformat(),
                    "balances": True,
                    "transactions": True,
                    "transactions_extended_history": False,
                },
                "aspsp": {"name": mock["name"], "country": mock["country"]},
                "state": etat,
                "redirect_url": adresse_de_retour,
                "psu_type": "personal",
            },
        ),
        "départ de l'accord",
    )
    adresse = corps.get("url")
    if not isinstance(adresse, str) or not adresse.isprintable() or not adresse_de_la_banque_valide(adresse):
        raise EcartError("départ de l'accord : adresse absente, hors https ou hors enablebanking.com")
    moyens.sortie(f"Ouvre {adresse} dans ton navigateur, accepte (ou refuse) chez le Mock,")
    moyens.sortie(
        "puis colle ici l'adresse complète de la page où tu atterris (même si elle ne s'ouvre pas)."
    )
    retour = lis_le_retour(moyens.saisie("Adresse de retour : "))
    if retour.etat is None or not secrets.compare_digest(retour.etat.encode(), etat.encode()):
        raise EcartError("retour : le state rendu n'est pas celui du départ")
    return retour


def releve_les_pages(client: Client, uid: str, compte: int) -> tuple[list[Releve], int]:
    """Les soldes, puis jusqu'à `PAGES_MAX` pages d'opérations ; rend aussi le nombre de requêtes."""
    releves: list[Releve] = []
    chemin = f"/accounts/{quote(uid, safe='')}"
    soldes = client.attend(client.appelle("GET", f"{chemin}/balances"), "soldes").get("balances")
    types = [s.get("balance_type") for s in soldes or [] if isinstance(s, dict)]
    releves.append(Releve("N4", f"types_de_solde_compte_{compte}", enumerations(types)))
    tailles: list[int] = []
    sans_date = pas_de_reference = 0
    statuts: list[str] = []
    cle_de_suite: str | None = None
    for _ in range(PAGES_MAX):
        params = {"continuation_key": cle_de_suite} if cle_de_suite else None
        page = client.attend(client.appelle("GET", f"{chemin}/transactions", params=params), "opérations")
        operations = [o for o in page.get("transactions") or [] if isinstance(o, dict)]
        tailles.append(len(operations))
        sans_date += sum(1 for o in operations if not o.get("booking_date"))
        pas_de_reference += sum(
            1 for o in operations if o.get("status") == "BOOK" and not o.get("entry_reference")
        )
        statuts += [o["status"] for o in operations if isinstance(o.get("status"), str)]
        cle_de_suite = page.get("continuation_key") if isinstance(page.get("continuation_key"), str) else None
        if cle_de_suite is None:
            break
    releves += [
        Releve("N5", f"taille_des_pages_compte_{compte}", tuple(f"p{taille}" for taille in tailles)),
        Releve("N5", f"suite_apres_la_derniere_page_compte_{compte}", cle_de_suite is not None),
        Releve("N6", f"operations_sans_booking_date_compte_{compte}", sans_date),
        Releve("N6", f"operations_booked_sans_entry_reference_compte_{compte}", pas_de_reference),
        Releve("contrat", f"statuts_d_operation_vus_compte_{compte}", enumerations(statuts)),
    ]
    return releves, len(tailles) + 1


def mesure_le_plafond(client: Client, uids: list[str], deja_faites: int) -> list[Releve]:
    """N11, N13 : relit sans en-têtes `Psu-*` jusqu'au premier 429 ou à `REQUETES_DE_DONNEES_MAX` requêtes."""
    faites = deja_faites
    premier_refus: str | None = None
    par_compte = {index: 0 for index in range(len(uids))}
    # Le second compte d'abord : son refus après les lectures du premier dit que la limite est par session.
    ordre = [1, 0] if len(uids) > 1 else [0]
    tour = 0
    while faites < REQUETES_DE_DONNEES_MAX and premier_refus is None:
        index = ordre[tour % len(ordre)]
        tour += 1
        reponse = client.appelle("GET", f"/accounts/{quote(uids[index], safe='')}/transactions")
        faites += 1
        if reponse.status == 429:
            premier_refus = reponse.erreur() or "SANS_CODE"
        elif reponse.status == 200:
            par_compte[index] += 1
        else:
            raise EcartError(f"plafond : {reponse.decrit()}")
    releves = [
        Releve("N13", "requetes_de_donnees_faites", faites),
        Releve("N13", "limite_atteinte", premier_refus is not None),
        Releve("N13", "code_du_premier_refus", (premier_refus,) if premier_refus else ()),
    ]
    releves += [
        Releve("N13", f"lectures_reussies_apres_les_pages_compte_{i}", n) for i, n in par_compte.items()
    ]
    return releves


def parcours_bac_a_sable(
    client: Client, moyens: Moyens, adresse_de_retour: str, avec_refus: bool
) -> list[Releve]:
    releves = releve_l_application(client, "SANDBOX")
    # Sans pays, toute la liste du bac à sable dépasse 1 Mio ; le Mock ASPSP existe dans chaque pays.
    banques, taille = liste_des_banques(client, "FR")
    releves.append(taille)
    mock = next((b for b in banques if b.get("name") == NOM_DU_MOCK), None)
    if mock is None:
        raise EcartError("le Mock ASPSP n'est pas dans la liste du bac à sable")
    releves += [
        Releve("N3", "en_tetes_psu_requis_du_mock", enumerations(mock.get("required_psu_headers"))),
        Releve("contrat", "validite_maximale_du_mock_s", int(mock.get("maximum_consent_validity") or 0)),
    ]
    sessions_a_fermer: list[Any] = []
    try:
        retour = demande_l_accord(client, mock, adresse_de_retour, moyens)
        releves.append(Releve("N2", "parametres_du_retour_accepte", retour.noms))
        if retour.code is None:
            raise EcartError("retour : aucun code (accord refusé ?) ; relancer sans refuser")
        session = client.attend(client.appelle("POST", "/sessions", corps={"code": retour.code}), "session")
        session_id = session.get("session_id")
        sessions_a_fermer.append(session_id)
        comptes = [c for c in session.get("accounts") or [] if isinstance(c, dict)]
        uids = [
            c["uid"] for c in comptes if isinstance(c.get("uid"), str) and IDENTIFIANT.fullmatch(c["uid"])
        ]
        releves += [
            Releve("contrat", "champs_de_la_session", noms_des_champs(session)),
            Releve(
                "contrat", "champs_d_un_compte_de_session", noms_des_champs(comptes[0] if comptes else None)
            ),
            Releve("N12", "comptes_dans_la_session", len(comptes)),
            Releve("N12", "comptes_sans_uid", len(comptes) - len(uids)),
        ]
        rejeu = client.appelle("POST", "/sessions", corps={"code": retour.code})
        sessions_a_fermer.append(rejeu.objet().get("session_id"))
        releves += [
            Releve("N2", "statut_du_rejeu_du_code", rejeu.status),
            Releve("N2", "erreur_du_rejeu_du_code", tuple(filter(None, [rejeu.erreur()]))),
        ]
        detail = client.attend(
            client.appelle("GET", f"/sessions/{quote(str(session_id), safe='')}"), "détail"
        )
        releves += [
            Releve("contrat", "champs_du_detail_de_session", noms_des_champs(detail)),
            Releve("contrat", "statut_de_session", enumerations([detail.get("status")])),
        ]
        if uids:
            relevees, faites = releve_les_pages(client, uids[0], 0)
            releves += relevees + mesure_le_plafond(client, uids[:2], faites)
        if avec_refus:
            refus = demande_l_accord(client, mock, adresse_de_retour, moyens)
            releves += [
                Releve("N2", "parametres_du_retour_refuse", refus.noms),
                Releve("N2", "valeur_de_error_au_refus", (refus.erreur,) if refus.erreur else ()),
            ]
    finally:
        ferme_les_sessions(client, sessions_a_fermer, moyens)
    return releves


def ferme_les_sessions(client: Client, identifiants: list[Any], moyens: Moyens) -> None:
    """Supprime chaque session ouverte ; dit si l'une reste ouverte, sans masquer l'erreur d'origine."""
    for identifiant in identifiants:
        if not (isinstance(identifiant, str) and IDENTIFIANT.fullmatch(identifiant)):
            continue
        try:
            reponse = client.appelle("DELETE", f"/sessions/{identifiant}")
        except EssaiError:
            reponse = Reponse(0, None)
        if reponse.status not in (200, 204):
            moyens.sortie("ATTENTION : une session n'a pas pu être supprimée ; la fermer au Control Panel.")


def ecrit_la_section(
    chemin: Path, mode: str, releves: Sequence[Releve], jour: date, plage: str = PLAGE_DES_ESSAIS
) -> None:
    """Remplace la section `mode` du document de preuves ; refuse un document sans ses deux repères."""
    debut, fin = (plage.format(mode=mode, bord=bord) for bord in ("debut", "fin"))
    texte = chemin.read_text(encoding="utf-8")
    if texte.count(debut) != 1 or texte.count(fin) != 1 or texte.index(debut) > texte.index(fin):
        raise AccesError("le document de preuves n'a pas les repères de cette section")
    lignes = [debut, f"Relevé le {jour.isoformat()}.", "", "| Inconnue | Relevé | Valeur |", "|---|---|---|"]
    lignes += [f"| {r.inconnue} | `{r.cle}` | {r.rendu()} |" for r in releves]
    avant, reste = texte.split(debut)
    _, apres = reste.split(fin)
    chemin.write_text(avant + "\n".join([*lignes, fin]) + apres, encoding="utf-8")


def ecrit_les_banques(chemin: Path, banques: list[dict[str, Any]]) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_text(json.dumps(banques, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def le_plan(mode: str) -> list[str]:
    if mode == "reel":
        return [
            "GET /application (l'environnement doit être PRODUCTION)",
            "GET /aspsps?country=FR : banques, groupes, en-têtes Psu-* exigés, durées de consentement",
            "écrire la section « réel » de docs/preuves-banque.md et tests/fixtures/banque/aspsps_fr.json",
            "aucune donnée de compte : aucun accord, aucune session",
        ]
    return [
        "GET /application (l'environnement doit être SANDBOX), GET /aspsps (le Mock ASPSP)",
        "POST /auth, puis lecture de l'adresse de retour que tu colles (noms de paramètres seulement)",
        "POST /sessions, rejeu du même code, GET /sessions/{id}",
        f"soldes et jusqu'à {PAGES_MAX} pages d'opérations, puis lectures sans Psu-* jusqu'au premier 429 "
        f"(au plus {REQUETES_DE_DONNEES_MAX} requêtes de données)",
        "DELETE /sessions/{id} à la fin, même en cas d'échec",
        "écrire la section « bac à sable » de docs/preuves-banque.md",
    ]


def lit_les_arguments(argv: Sequence[str]) -> argparse.Namespace:
    analyseur = argparse.ArgumentParser(description="Relève le comportement d'Enable Banking (K0).")
    mode = analyseur.add_mutually_exclusive_group(required=True)
    mode.add_argument("--bac-a-sable", dest="mode", action="store_const", const="bac-a-sable")
    mode.add_argument("--reel", dest="mode", action="store_const", const="reel")
    analyseur.add_argument(
        "--a-blanc", action="store_true", help="dit ce qui serait fait, sans clé ni requête"
    )
    analyseur.add_argument("--application-id", required=True, type=UUID)
    source = analyseur.add_mutually_exclusive_group()
    source.add_argument("--cle-saisie", action="store_true", help="lit la clé (PEM en base64) sans écho")
    source.add_argument("--cle", type=Path, help="lit la clé dans ce fichier PEM (chmod 600)")
    analyseur.add_argument(
        "--avec-refus", action="store_true", help="bac à sable : joue aussi un accord refusé"
    )
    analyseur.add_argument("--adresse-de-retour", default=ADRESSE_DE_RETOUR_PAR_DEFAUT)
    analyseur.add_argument("--preuves", type=Path, default=PREUVES_PAR_DEFAUT)
    analyseur.add_argument("--banques", type=Path, default=BANQUES_PAR_DEFAUT)
    return analyseur.parse_args(argv)


def lance(argv: Sequence[str], moyens: Moyens) -> int:
    arguments = lit_les_arguments(argv)
    for bavard in ("httpx", "httpcore"):
        logging.getLogger(bavard).setLevel(logging.WARNING)
    mode: str = arguments.mode
    if arguments.a_blanc:
        moyens.sortie("À blanc : rien n'est lu, rien n'est envoyé. Le parcours ferait :")
        for ligne in le_plan(mode):
            moyens.sortie(f"  - {ligne}")
        return 0
    client: Client | None = None
    try:
        signataire = lis_la_cle(arguments.cle_saisie, str(arguments.application_id), moyens, arguments.cle)
        client = Client(signataire, moyens.transport)
        if mode == "reel":
            releves, banques = parcours_reel(client)
        else:
            releves = parcours_bac_a_sable(client, moyens, arguments.adresse_de_retour, arguments.avec_refus)
        ecrit_la_section(
            arguments.preuves, mode, releves, datetime.fromtimestamp(moyens.horloge(), UTC).date()
        )
        if mode == "reel":
            ecrit_les_banques(arguments.banques, banques)
    except AccesError as erreur:
        moyens.sortie(f"Refusé : {erreur}")
        return 2
    except EssaiError as erreur:
        moyens.sortie(f"Écart : {erreur}")
        return 1
    except (KeyError, TypeError, ValueError, RecursionError):
        moyens.sortie("Écart : réponse du prestataire de forme inattendue")
        return 1
    finally:
        if client is not None:
            client.ferme()
    moyens.sortie(f"Relevé écrit : {len(releves)} lignes, {len(client.requetes)} requêtes.")
    return 0


if __name__ == "__main__":
    sys.exit(lance(sys.argv[1:], moyens_reels()))
