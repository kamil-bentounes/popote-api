#!/usr/bin/env python3
"""Pose les clés de la banque dans le conteneur de l'API (plan Budget, K1) : un geste du propriétaire.

Ce que le script fait, dans l'ordre :
1. génère en mémoire une paire RSA 3072 et un certificat auto-signé de 12 mois, met le certificat (public)
   dans le presse-papiers de Windows ; tu le colles dans le Control Panel d'Enable Banking (« certificate ») ;
2. te demande l'identifiant de l'application (un UUID, pas un secret), signe un jeton en mémoire et appelle
   `GET /application` : si l'application n'est pas active, dans l'environnement annoncé, ou si la clé ne
   correspond pas, rien n'est posé ;
3. génère la clé de chiffrement et la clé de dédoublonnage (32 octets chacune) ;
4. pose `POPOTE_BANK_PRIVATE_KEY_B64`, `POPOTE_BANK_VAULT_KEY`, `POPOTE_BANK_DEDUPE_KEY` (secrets du
   conteneur) et `POPOTE_BANK_APP_ID`, `POPOTE_BANK_PROVIDER` (variables), puis relit le conteneur : les
   autres secrets n'ont pas bougé ;
5. vide le presse-papiers.
`--tourne` ne remplace que la clé privée de l'application (nouveau certificat à coller) : Scaleway ne rend
jamais la valeur d'un secret, donc la clé de chiffrement ne peut pas passer en « précédente » par ce script.
`--a-blanc` ne fait que lire le conteneur et dit ce qui serait fait.

Rien de secret ne s'affiche ni ne s'écrit sur le disque. Variables lues : `SCW_SECRET_KEY` et
`SCW_DEFAULT_PROJECT_ID` (par le lanceur `pose-les-cles-banque.sh`).
Codes de sortie : 0 fait (ou à blanc), 1 écart constaté, 2 accès impossible ou garde-fou.
"""

import argparse
import base64
import datetime
import os
import secrets
import ssl
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
from banque_essai import (
    AccesError,
    Client,
    EssaiError,
    Moyens,
    copie_dans_le_presse_papiers_de_windows,
    moyens_reels,
)
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from popote_api.infra.jwt_banque import CleRefusee, SignataireBanque

SCALEWAY = "https://api.scaleway.com"
REGION = "fr-par"
NOM_DU_CONTENEUR = "api"
TAILLE_DE_CLE = 3072
VALIDITE_DU_CERTIFICAT_JOURS = 365
SECRETS_POSES = ("POPOTE_BANK_PRIVATE_KEY_B64", "POPOTE_BANK_VAULT_KEY", "POPOTE_BANK_DEDUPE_KEY")
# Le bac à sable ne se pose jamais dans un conteneur : il sert depuis le poste (`ops/banque_essai.py`).
ENVIRONNEMENT_DE_L_APPLICATION = {"production": "PRODUCTION"}


class Ecart(EssaiError):
    """Une vérification échoue après coup : sortie 1."""


@dataclass
class Poste:
    """Les effets du script, remplaçables par les tests."""

    moyens: Moyens
    environnement: Mapping[str, str]
    transport: httpx.BaseTransport | None = None
    copie: Callable[[str], None] = copie_dans_le_presse_papiers_de_windows
    saisie: Callable[[str], str] = input


def certificat_auto_signe(cle: rsa.RSAPrivateKey, maintenant: datetime.datetime) -> str:
    nom = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "popote")])
    certificat = (
        x509.CertificateBuilder()
        .subject_name(nom)
        .issuer_name(nom)
        .public_key(cle.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(maintenant)
        .not_valid_after(maintenant + datetime.timedelta(days=VALIDITE_DU_CERTIFICAT_JOURS))
        .sign(cle, hashes.SHA256())
    )
    return certificat.public_bytes(serialization.Encoding.PEM).decode("ascii")


class Scaleway:
    def __init__(self, cle: str, transport: httpx.BaseTransport | None) -> None:
        self._http = httpx.Client(
            base_url=SCALEWAY,
            transport=transport,
            verify=ssl.create_default_context(),
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(20.0, connect=3.0),
            headers={"X-Auth-Token": cle},
        )

    def __repr__(self) -> str:
        return "Scaleway(...)"

    def appelle(self, methode: str, chemin: str, corps: Any = None) -> tuple[int, dict[str, Any]]:
        try:
            reponse = self._http.request(methode, chemin, json=corps)
        except httpx.HTTPError as erreur:
            raise AccesError(f"Scaleway injoignable ({type(erreur).__name__})") from None
        try:
            contenu = reponse.json()
        except ValueError:
            contenu = {}
        return reponse.status_code, contenu if isinstance(contenu, dict) else {}

    def conteneur(self, projet: str) -> dict[str, Any]:
        statut, liste = self.appelle(
            "GET",
            f"/containers/v1beta1/regions/{REGION}/containers?project_id={projet}&name={NOM_DU_CONTENEUR}",
        )
        trouves = [c for c in liste.get("containers", []) if c.get("name") == NOM_DU_CONTENEUR]
        if statut != 200 or len(trouves) != 1:
            raise AccesError(f"conteneur « {NOM_DU_CONTENEUR} » introuvable (HTTP {statut})")
        premier: dict[str, Any] = trouves[0]
        return premier

    def etat(self, identifiant: str) -> tuple[dict[str, str], dict[str, str | None]]:
        statut, conteneur = self.appelle(
            "GET", f"/containers/v1beta1/regions/{REGION}/containers/{identifiant}"
        )
        if statut != 200:
            raise AccesError(f"conteneur illisible (HTTP {statut})")
        variables = {str(k): str(v) for k, v in (conteneur.get("environment_variables") or {}).items()}
        secrets_vus = {
            s["key"]: s.get("hashed_value") for s in conteneur.get("secret_environment_variables", [])
        }
        return variables, secrets_vus


def lis_les_arguments(argv: Sequence[str]) -> argparse.Namespace:
    analyseur = argparse.ArgumentParser(description="Pose les clés de la banque dans le conteneur de l'API.")
    analyseur.add_argument("--cible", required=True, choices=("essai", "prod"))
    analyseur.add_argument("--application", required=True, choices=tuple(ENVIRONNEMENT_DE_L_APPLICATION))
    analyseur.add_argument("--a-blanc", action="store_true")
    analyseur.add_argument("--tourne", action="store_true", help="remplace seulement la clé privée")
    return analyseur.parse_args(argv)


def pose(arguments: argparse.Namespace, poste: Poste) -> None:
    sortie = poste.moyens.sortie
    try:
        cle_scaleway = poste.environnement["SCW_SECRET_KEY"]
        projet = poste.environnement["SCW_DEFAULT_PROJECT_ID"]
    except KeyError:
        raise AccesError("SCW_SECRET_KEY et SCW_DEFAULT_PROJECT_ID sont attendus (lanceur .sh)") from None
    scaleway = Scaleway(cle_scaleway, poste.transport)
    conteneur = scaleway.conteneur(projet)["id"]
    variables, secrets_avant = scaleway.etat(conteneur)
    if variables.get("POPOTE_ENV") != arguments.cible:
        raise AccesError("le conteneur trouvé n'est pas celui de la cible demandée : rien n'est fait")
    deja_posees = [nom for nom in SECRETS_POSES[1:] if nom in secrets_avant]
    if arguments.tourne:
        if len(deja_posees) != len(SECRETS_POSES) - 1 or "POPOTE_BANK_APP_ID" not in variables:
            raise AccesError("--tourne suppose une première pose complète : la lancer d'abord sans --tourne")
    elif deja_posees:
        raise AccesError("les clés de chiffrement et de dédoublonnage sont déjà posées : utiliser --tourne")
    secrets_a_poser = SECRETS_POSES[:1] if arguments.tourne else SECRETS_POSES
    if arguments.a_blanc:
        sortie(f"À blanc : secrets du conteneur aujourd'hui : {sorted(secrets_avant)}")
        sortie(
            f"À blanc, poserait {', '.join(secrets_a_poser)} puis relirait le conteneur (rien n'est modifié)."
        )
        return
    cle = rsa.generate_private_key(65537, TAILLE_DE_CLE)
    pem = cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    certificat = certificat_auto_signe(cle, datetime.datetime.now(datetime.UTC))
    try:
        poste.copie(certificat)
        sortie("Le certificat (public) est dans le presse-papiers : colle-le dans « certificate ».")
        application = _demande_l_application(
            poste, rotation=arguments.tourne, deja=variables.get("POPOTE_BANK_APP_ID")
        )
        _verifie_l_application(pem, application, arguments.application, poste)
        valeurs = {"POPOTE_BANK_PRIVATE_KEY_B64": base64.b64encode(pem).decode("ascii")}
        if not arguments.tourne:
            valeurs["POPOTE_BANK_VAULT_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
            valeurs["POPOTE_BANK_DEDUPE_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        # Relu juste avant d'écrire : le PATCH remplace les variables, une édition entre-temps serait perdue.
        variables, secrets_avant = scaleway.etat(conteneur)
        corps = _corps_de_pose(valeurs, variables, application, arguments.tourne)
        statut, _ = scaleway.appelle(
            "PATCH", f"/containers/v1beta1/regions/{REGION}/containers/{conteneur}", corps
        )
        if statut != 200:
            raise Ecart(f"Scaleway refuse la pose (HTTP {statut})")
        variables_apres, secrets_apres = scaleway.etat(conteneur)
        abimes = [
            k
            for k, v in secrets_avant.items()
            if k not in valeurs and (k not in secrets_apres or secrets_apres[k] != v)
        ]
        manquants = [k for k in valeurs if k not in secrets_apres]
        posees = corps.get("environment_variables", {})
        perdues = [k for k, v in variables.items() if k not in posees and variables_apres.get(k) != v]
        if abimes or manquants or perdues:
            raise Ecart(
                "le conteneur n'est pas dans l'état attendu : prévenir tout de suite, ne rien relancer"
            )
        sortie("Clés posées (appliquées au prochain déploiement), les autres secrets intacts.")
    finally:
        try:
            poste.moyens.vide_le_presse_papiers()
        except EssaiError:
            sortie("ATTENTION : presse-papiers non vidé (il ne contenait que le certificat public).")


def _corps_de_pose(
    valeurs: Mapping[str, str], variables: Mapping[str, str], application: UUID, rotation: bool
) -> dict[str, Any]:
    corps: dict[str, Any] = {
        "secret_environment_variables": [{"key": k, "value": v} for k, v in valeurs.items()]
    }
    if not rotation:
        corps["environment_variables"] = dict(variables) | {
            "POPOTE_BANK_APP_ID": str(application),
            "POPOTE_BANK_PROVIDER": "enable_banking",
        }
    return corps


def _demande_l_application(poste: Poste, *, rotation: bool, deja: str | None) -> UUID:
    if rotation and deja:
        return UUID(deja)
    reponse = poste.saisie("Identifiant (UUID) de l'application, puis Entrée : ").strip()
    try:
        return UUID(reponse)
    except ValueError:
        raise AccesError("ce n'est pas un identifiant d'application (UUID attendu)") from None


def _verifie_l_application(pem: bytes, application: UUID, attendu: str, poste: Poste) -> None:
    try:
        signataire = SignataireBanque(pem, str(application))
    except CleRefusee as erreur:
        raise AccesError(str(erreur)) from None
    client = Client(signataire, poste.transport)
    try:
        reponse = client.appelle("GET", "/application")
    finally:
        client.ferme()
    corps = reponse.objet()
    if reponse.status != 200 or corps.get("active") is not True:
        raise Ecart(
            f"l'application n'est pas active ou n'accepte pas la clé ({reponse.decrit()}) : rien n'est posé"
        )
    if corps.get("environment") != ENVIRONNEMENT_DE_L_APPLICATION[attendu]:
        raise AccesError("l'application n'est pas dans l'environnement annoncé : rien n'est posé")


def lance(argv: Sequence[str], poste: Poste) -> int:
    arguments = lis_les_arguments(argv)
    try:
        pose(arguments, poste)
    except AccesError as erreur:
        poste.moyens.sortie(f"Refusé : {erreur}")
        return 2
    except EssaiError as erreur:
        poste.moyens.sortie(f"Écart : {erreur}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(lance(sys.argv[1:], Poste(moyens_reels(), os.environ)))
