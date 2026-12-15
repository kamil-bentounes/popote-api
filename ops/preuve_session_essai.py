#!/usr/bin/env python3
"""Prouve, sur l'essai, qu'une session ouvre `/api/v1/me` à travers le relais (socle 0.3, T11).

Ce que le script fait, et vérifie lui-même :
1. sans cookie, `GET /api/v1/me` rend `401` ;
2. une personne fictive d'un foyer marqué reçoit une session, écrite en base comme la connexion l'écrit : avec
   son cookie, `200`, et la réponse est bien cette personne ;
3. la session effacée, le même cookie rend `401` ;
4. à la fin, même après un échec, rien ne reste (`ops/_charge.py`).

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a          # lu sans rien afficher
    uv run python ops/preuve_session_essai.py --a-blanc     # lectures seules
    uv run python ops/preuve_session_essai.py               # la preuve, sur l'essai
    uv run python ops/preuve_session_essai.py --locale      # contre la pile et l'API locales

Environnement : `ESSAI_DSN` (base de l'essai, administrateur). Garde-fous, marque et balayage : ceux des
preuves de charge. Rien n'est affiché que des statuts ; ni le jeton ni l'identifiant de la personne.
Codes de sortie : 0 preuve complète (ou à blanc réussi), 1 écart ou reste après la preuve, 2 refus d'un
garde-fou ou accès impossible.
"""

import os
import sys
from collections.abc import Mapping, Sequence
from typing import Final

import httpx
from _charge import Bench, Discrepancy, Refusal, Say, Target, prove
from preuve_auth_sans_mot_de_passe import cree_le_client

ME_PATH: Final = "/api/v1/me"
SESSION_COOKIE: Final = "__Host-popote_session"


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise Discrepancy(message)


def _shown_person(response: httpx.Response) -> object:
    try:
        return response.json().get("id")
    except ValueError:
        return None


def stages(bench: Bench, target: Target, say: Say) -> bool:
    url = target.api + ME_PATH
    try:
        with cree_le_client() as http:
            anonymous = http.get(url)
            _check(
                anonymous.status_code == 401, f"sans cookie, {ME_PATH} rend {anonymous.status_code}, pas 401."
            )
            say(f"1. Sans cookie : {anonymous.status_code}.")
            _, (person_id,) = bench.add_household(["Camille"])
            cookie = {"Cookie": f"{SESSION_COOKIE}={bench.open_session(person_id).token}"}
            signed_in = http.get(url, headers=cookie)
            _check(
                signed_in.status_code == 200 and _shown_person(signed_in) == str(person_id),
                f"avec la session de test, {ME_PATH} rend {signed_in.status_code}, pas 200 pour elle.",
            )
            say(f"2. Avec la session de test : {signed_in.status_code}, la personne est la bonne.")
            bench.end_sessions(person_id)
            closed = http.get(url, headers=cookie)
            _check(
                closed.status_code == 401,
                f"la session effacée, le même cookie rend {closed.status_code}, pas 401.",
            )
            say(f"3. La session effacée, le même cookie : {closed.status_code}.")
    except httpx.HTTPError as error:
        raise Refusal(f"L'API ne répond pas ({type(error).__name__}).") from error
    return True


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, say: Say = print) -> int:
    return prove(argv, environ, say, description="Preuve d'une session sur l'essai (0.3 T11).", stages=stages)


if __name__ == "__main__":
    sys.exit(main())
