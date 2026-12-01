#!/usr/bin/env python3
"""Termine les suppressions de compte : vide Auth pour chaque personne que `DELETE /me` a laissée en route.

Usage :
    POPOTE_INTERNAL_SECRET=... uv run python ops/finit_les_suppressions.py https://api.exemple.invalide

Appelle `POST /internal/accounts/deletions` signée, sans passer par le relais. Sans planification `pg_cron`
(0.7), la personne d'exploitation le lance le jour même d'une panne d'Auth, puis chaque jour tant que
`compte_a_supprimer` n'est pas vide (RGPD, art. 17 : sans délai injustifié). Le secret ne se lit que dans
l'environnement.
Codes de sortie : 0 passage sans échec, 1 des comptes restent, 2 erreur d'utilisation ou réponse inattendue.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence

from popote_api.config import LONGUEUR_MINIMALE_DU_SECRET
from popote_api.security import signature

VARIABLE = "POPOTE_INTERNAL_SECRET"
CHEMIN = "/internal/accounts/deletions"
DELAI_S = 300


def envoie(url: str, en_tete: str) -> tuple[int, bytes]:
    requete = urllib.request.Request(  # noqa: S310  # l'adresse est donnée par la personne d'exploitation
        url, data=b"", method="POST", headers={signature.EN_TETE: en_tete}
    )
    try:
        with urllib.request.urlopen(requete, timeout=DELAI_S) as reponse:  # noqa: S310
            return reponse.status, reponse.read(4096)
    except urllib.error.HTTPError as erreur:
        return erreur.code, b""
    except urllib.error.URLError:
        return 0, b""


def main(
    argv: Sequence[str],
    environ: Mapping[str, str],
    instant: int,
    transmet: Callable[[str, str], tuple[int, bytes]] = envoie,
) -> int:
    if len(argv) != 1 or not argv[0].startswith(("https://", "http://localhost", "http://127.0.0.1")):
        print(
            "Usage : finit_les_suppressions.py <adresse de l'API en https (http seulement en local)>",
            file=sys.stderr,
        )
        return 2
    secret = environ.get(VARIABLE, "")
    if len(secret) < LONGUEUR_MINIMALE_DU_SECRET or not secret.isascii():
        print(
            "La variable du secret interne est absente ou invalide (32 caractères ASCII au moins).",
            file=sys.stderr,
        )
        return 2
    en_tete = signature.signe(secret.encode(), "POST", CHEMIN.encode(), b"", instant)
    statut, corps = transmet(argv[0].rstrip("/") + CHEMIN, en_tete)
    try:
        bilan = json.loads(corps)
        supprimes, en_echec = int(bilan["deleted"]), int(bilan["failed"])
    except (ValueError, KeyError, TypeError):
        print(f"Réponse inattendue (statut {statut}).", file=sys.stderr)
        return 2
    print(f"Comptes supprimés : {supprimes} ; en échec : {en_echec}.")
    return 1 if en_echec else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, int(time.time())))
