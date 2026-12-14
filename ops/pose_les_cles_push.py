#!/usr/bin/env python3
"""Pose les clés VAPID dans le conteneur de l'essai (plan push, N8) : un geste du propriétaire.

Ce que le script fait, dans l'ordre :
1. trouve le conteneur `api` du projet de l'essai et le refuse si `POPOTE_ENV` n'y vaut pas `essai` : la prod
   est un autre geste, au jour J, avec ses propres variables ;
2. éprouve le `PATCH` des secrets sur un conteneur jetable (`popote-jetable-vapid`, privé, sans instance) :
   deux secrets factices, un troisième en `PATCH` une fois sa création finie (avant, Scaleway répond 409),
   relecture. Si le `PATCH` remplaçait la collection au lieu de la compléter, poser la clé effacerait les
   autres secrets de l'essai, et leurs valeurs ne se relisent pas : le script s'arrête alors sans écrire sur
   l'essai. Le jetable est effacé dans tous les cas ;
3. génère en mémoire une paire P-256 : la privée (32 octets) va en secret `POPOTE_VAPID_PRIVATE_KEY`, la
   publique (65 octets) et le sujet en variables, avec toutes les variables déjà là (le `PATCH` remplace la
   carte des variables) ; puis relit : les autres secrets et variables n'ont pas bougé ;
4. attend la fin du redéploiement que le `PATCH` déclenche, puis lit `GET /api/healthz` à l'adresse publique
   (`POPOTE_PUBLIC_BASE_URL` ; l'adresse du conteneur répond 404 sans l'en-tête du relais) : l'API démarre
   avec ces clés (elle refuse de démarrer sur une paire incohérente).
Il ne teste pas l'envoi d'une notification : l'API exige une session (preuve de bout en bout : N14).

`--a-blanc` ne fait que lire. `--epreuve` ne joue que l'étape 2. `--tourne` remplace des clés déjà posées :
tous les abonnements deviennent invalides, le front se réabonne à l'ouverture.

Rien de secret ne s'affiche ni ne s'écrit sur le disque : de la clé publique, seuls ses 8 premiers caractères.
Variables lues : `SCW_SECRET_KEY` et `SCW_DEFAULT_PROJECT_ID` (par le lanceur `pose-les-cles-push.sh`).
Codes de sortie : 0 fait (ou à blanc), 1 écart constaté, 2 accès impossible ou garde-fou.
"""

import argparse
import os
import secrets
import ssl
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from banque_essai import AccesError, EcartError, EssaiError
from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02, b64urlencode
from scaleway import CONTENEURS, Scaleway

PRIVEE = "POPOTE_VAPID_PRIVATE_KEY"
PUBLIQUE = "POPOTE_VAPID_PUBLIC_KEY"
SUJET = "POPOTE_VAPID_SUBJECT"
SUJET_DE_POPOTE = "mailto:bonjour@notre-popote.fr"
JETABLE = "popote-jetable-vapid"
IMAGE_DU_JETABLE = "docker.io/library/nginx:alpine"
INTERVALLE_S = 10.0
TENTATIVES = 60  # dix minutes


@dataclass
class Poste:
    """Les effets du script, remplaçables par les tests."""

    environnement: Mapping[str, str]
    transport: httpx.BaseTransport | None = None
    sortie: Callable[[str], None] = print
    attend: Callable[[float], None] = time.sleep


def genere_la_paire() -> tuple[str, str]:
    """(privée, publique) en base64url sans remplissage : le scalaire de 32 octets et le point de 65."""
    cle = Vapid02()
    cle.generate_keys()
    scalaire = cle.private_key.private_numbers().private_value.to_bytes(32, "big")
    point = cle.public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return str(b64urlencode(scalaire)), str(b64urlencode(point))


def _attends_que_le_jetable_accepte(
    scaleway: Scaleway, jetable: str, attend: Callable[[float], None]
) -> None:
    """Scaleway refuse un `PATCH` (409) tant que le conteneur est en création ou en déploiement."""
    for _ in range(TENTATIVES):
        if scaleway.lis(jetable).get("status") not in ("pending", "creating", "deploying"):
            return
        attend(INTERVALLE_S)
    raise EcartError("le conteneur jetable est encore en création après dix minutes")


def eprouve_le_patch_des_secrets(
    scaleway: Scaleway,
    espace: str,
    sortie: Callable[[str], None],
    attend: Callable[[float], None],
) -> None:
    factices = {f"POPOTE_EPREUVE_{rang}": secrets.token_urlsafe(16) for rang in (1, 2)}
    statut, cree = scaleway.appelle(
        "POST",
        CONTENEURS,
        {
            "namespace_id": espace,
            "name": JETABLE,
            "registry_image": IMAGE_DU_JETABLE,
            "port": 80,
            "min_scale": 0,
            "max_scale": 1,
            "privacy": "private",
            "secret_environment_variables": [{"key": k, "value": v} for k, v in factices.items()],
        },
    )
    if statut != 200 or "id" not in cree:
        raise AccesError(
            f"le conteneur jetable n'a pas pu être créé (HTTP {statut}) : "
            f"s'il reste un « {JETABLE} », l'effacer dans la console, puis relancer"
        )
    jetable = cree["id"]
    try:
        _attends_que_le_jetable_accepte(scaleway, jetable, attend)
        _, avant = scaleway.etat(jetable)
        troisieme = {"key": "POPOTE_EPREUVE_3", "value": secrets.token_urlsafe(16)}
        statut, _ = scaleway.appelle(
            "PATCH", f"{CONTENEURS}/{jetable}", {"secret_environment_variables": [troisieme]}
        )
        if statut != 200:
            raise EcartError(f"Scaleway refuse le PATCH du conteneur jetable (HTTP {statut})")
        _, apres = scaleway.etat(jetable)
    finally:
        _efface_le_jetable(scaleway, jetable, sortie)
    gardes = all(nom in avant and apres.get(nom) == avant[nom] for nom in factices)
    if not gardes or troisieme["key"] not in apres:
        raise EcartError(
            "le PATCH remplace les secrets au lieu de les compléter : rien n'est écrit sur l'essai"
        )
    sortie("Épreuve : le PATCH fusionne les secrets (deux factices gardés, le troisième ajouté).")


def _efface_le_jetable(scaleway: Scaleway, jetable: str, sortie: Callable[[str], None]) -> None:
    try:
        statut, _ = scaleway.appelle("DELETE", f"{CONTENEURS}/{jetable}")
    except AccesError:
        statut = 0
    if statut not in (200, 204):
        sortie(
            f"ATTENTION : le conteneur jetable « {JETABLE} » n'est pas effacé : l'effacer dans la console."
        )


def attends_le_redeploiement(scaleway: Scaleway, conteneur: str, vu: Mapping[str, Any], poste: Poste) -> None:
    """Le `PATCH` redéploie de lui-même (un `POST /deploy` en plus répond 409, constaté par `ci.yml`)."""
    # Un `ready` lu avant que le déploiement ne commence est celui de l'ancienne version : il ne compte pas.
    commence = vu.get("status") != "ready"
    for _ in range(TENTATIVES):
        poste.attend(INTERVALLE_S)
        vu = scaleway.lis(conteneur)
        if vu.get("status") in ("error", "locked"):
            raise EcartError("clés posées, mais le redéploiement échoue : lire le journal du conteneur")
        if vu.get("status") == "ready" and commence:
            break
        commence = commence or vu.get("status") != "ready"
    else:
        raise EcartError("clés posées, mais le redéploiement est encore en cours après dix minutes")
    # L'API répond 404 à tout appel direct sans l'en-tête du relais : la santé se lit à l'adresse publique.
    publique = urlsplit(str((vu.get("environment_variables") or {}).get("POPOTE_PUBLIC_BASE_URL") or ""))
    if publique.scheme != "https" or not publique.hostname:
        raise EcartError(
            "clés posées, mais POPOTE_PUBLIC_BASE_URL n'est pas une origine https : santé non lue"
        )
    _lis_la_sante(publique.netloc, poste.transport)


def _lis_la_sante(domaine: str, transport: httpx.BaseTransport | None) -> None:
    # Un client à part : la clé Scaleway ne part jamais vers le conteneur.
    with httpx.Client(
        transport=transport,
        verify=ssl.create_default_context(),
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(10.0, connect=3.0),
    ) as client:
        try:
            statut = client.get(f"https://{domaine}/api/healthz").status_code
        except httpx.HTTPError as erreur:
            raise EcartError(
                f"clés posées, mais /api/healthz ne répond pas ({type(erreur).__name__})"
            ) from None
    if statut != 200:
        raise EcartError(f"clés posées, mais /api/healthz répond HTTP {statut}")


def lis_les_arguments(argv: Sequence[str]) -> argparse.Namespace:
    analyseur = argparse.ArgumentParser(description="Pose les clés VAPID dans le conteneur de l'essai.")
    analyseur.add_argument("--a-blanc", action="store_true", help="ne fait que lire")
    analyseur.add_argument("--tourne", action="store_true", help="remplace des clés déjà posées")
    analyseur.add_argument("--epreuve", action="store_true", help="seulement l'épreuve du PATCH")
    arguments = analyseur.parse_args(argv)
    if arguments.epreuve and (arguments.a_blanc or arguments.tourne):
        analyseur.error("--epreuve se lance seule")
    return arguments


def pose(arguments: argparse.Namespace, poste: Poste) -> None:
    sortie = poste.sortie
    try:
        cle_scaleway = poste.environnement["SCW_SECRET_KEY"]
        projet = poste.environnement["SCW_DEFAULT_PROJECT_ID"]
    except KeyError:
        raise AccesError("SCW_SECRET_KEY et SCW_DEFAULT_PROJECT_ID sont attendus (lanceur .sh)") from None
    scaleway = Scaleway(cle_scaleway, poste.transport)
    api = scaleway.conteneur(projet)
    variables, secrets_avant = scaleway.etat(api["id"])
    if variables.get("POPOTE_ENV") != "essai":
        raise AccesError("le conteneur trouvé n'est pas celui de l'essai : rien n'est fait")
    if arguments.epreuve:
        eprouve_le_patch_des_secrets(scaleway, api["namespace_id"], sortie, poste.attend)
        return
    if PRIVEE in secrets_avant and not arguments.tourne:
        raise AccesError("clés déjà posées ; --tourne les remplace, et invalide tous les abonnements")
    if PRIVEE not in secrets_avant and arguments.tourne:
        raise AccesError("--tourne suppose des clés déjà posées : lancer d'abord sans --tourne")
    if arguments.a_blanc:
        sortie(f"À blanc : secrets du conteneur aujourd'hui : {sorted(secrets_avant)}")
        sortie(f"À blanc : variables du conteneur aujourd'hui : {sorted(variables)}")
        sortie(
            f"À blanc, éprouverait le PATCH sur « {JETABLE} », poserait {PRIVEE} (secret), {PUBLIQUE} et "
            f"{SUJET} (variables), relirait le conteneur puis le redéploierait (rien n'est modifié)."
        )
        return
    eprouve_le_patch_des_secrets(scaleway, api["namespace_id"], sortie, poste.attend)
    privee, publique = genere_la_paire()
    # Relu juste avant d'écrire : le PATCH remplace les variables, une édition entre-temps serait perdue.
    variables, secrets_avant = scaleway.etat(api["id"])
    attendues = variables | {PUBLIQUE: publique, SUJET: SUJET_DE_POPOTE}
    statut, vu = scaleway.appelle(
        "PATCH",
        f"{CONTENEURS}/{api['id']}",
        {
            "secret_environment_variables": [{"key": PRIVEE, "value": privee}],
            "environment_variables": attendues,
            "redeploy": True,
        },
    )
    if statut != 200:
        raise EcartError(f"Scaleway refuse la pose (HTTP {statut}) : relire le conteneur dans la console")
    variables_apres, secrets_apres = scaleway.etat(api["id"])
    abimes = [
        nom
        for nom, empreinte in secrets_avant.items()
        if nom != PRIVEE and (nom not in secrets_apres or secrets_apres[nom] != empreinte)
    ]
    privee_posee = PRIVEE in secrets_apres and secrets_apres[PRIVEE] != secrets_avant.get(PRIVEE)
    if abimes or not privee_posee or variables_apres != attendues:
        raise EcartError(
            "le conteneur n'est pas dans l'état attendu : préviens-moi tout de suite, l'essai en dépend"
        )
    sortie(f"Clés posées (clé publique : {publique[:8]}…) ; redéploiement…")
    attends_le_redeploiement(scaleway, api["id"], vu, poste)
    sortie("Clés posées, redéploiement terminé, les autres secrets sont intacts.")
    if arguments.tourne:
        sortie("Tous les abonnements sont à refaire : le front se réabonne à l'ouverture de l'appli.")


def lance(argv: Sequence[str], poste: Poste) -> int:
    arguments = lis_les_arguments(argv)
    try:
        pose(arguments, poste)
    except AccesError as erreur:
        poste.sortie(f"Refusé : {erreur}")
        return 2
    except EssaiError as erreur:
        poste.sortie(f"Écart : {erreur}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(lance(sys.argv[1:], Poste(os.environ)))
