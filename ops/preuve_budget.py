#!/usr/bin/env python3
"""Prouve sous charge, sur l'essai, la lecture du budget (plan Budget cœur, C14).

Ce que le script fait, et vérifie lui-même :
1. 25 foyers de deux personnes, Sam et Léa, chacun avec l'année de budget de `ops/mesure_budget.py` (facteur
   1 : un foyer ordinaire), et une session pour chacune des 50 personnes ;
2. k6 : les 50 lisent `GET /api/v1/me/budget` pendant 2 minutes, une lecture toutes les 6 s chacune : p95 sous
   300 ms (spec Budget v4, « une lecture ») et rien d'autre que `200` ;
3. à la fin, même après un échec, rien ne reste (`ops/_charge.py`).

Les connexions bancaires posées sont fictives : le lecteur de la banque passe une connexion sans secret, et le
balayage les emporte avec leur foyer. Le p95 côté base, foyer chargé cinq fois, est l'affaire de
`ops/mesure_budget.py`.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a   # lu sans rien afficher
    uv run python ops/preuve_budget.py --a-blanc     # lectures seules
    uv run python ops/preuve_budget.py               # la preuve, sur l'essai
    uv run python ops/preuve_budget.py --locale      # la répétition, contre la pile et l'API locales

Environnement : `ESSAI_DSN` (base de l'essai, administrateur), et k6 installé. Le script ne lit aucune autre
variable.
Garde-fous : l'API visée est écrite en dur (`essai.notre-popote.fr`) ; la base doit être celle de l'essai
(empreinte de sa référence), jamais la prod. Rien n'est affiché que des comptes, des durées et des statuts.
Codes de sortie : 0 preuve complète (ou à blanc réussi), 1 écart ou reste après la preuve, 2 refus d'un
garde-fou, k6 absent ou accès impossible.
"""

import os
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from _charge import READ_DURATION, Bench, Say, Target, prove, read_load
from mesure_budget import pose_un_an_de_budget

HOUSEHOLDS: Final = 25
ORDINARY_HOUSEHOLD: Final = 1  # le facteur de volume de `ops/mesure_budget.py`
BUDGET_PATH: Final = "/api/v1/me/budget"


def seed_budget_households(bench: Bench, count: int) -> list[UUID]:
    """`count` foyers chargés comme celui de `ops/mesure_budget.py` ; rend leurs personnes, deux par foyer."""
    people: list[UUID] = []
    for _ in range(count):
        with bench.connection.transaction():
            parameters = pose_un_an_de_budget(bench.connection, ORDINARY_HOUSEHOLD, datetime.now(UTC))
            members = [parameters["sam"], parameters["lea"]]
            bench.claim(parameters["foyer"], members)
        people += members
    return people


def stages(bench: Bench, target: Target, say: Say) -> bool:
    say(f"1. {HOUSEHOLDS} foyers de deux personnes, un an de budget chacun.")
    people = [bench.open_session(member) for member in seed_budget_households(bench, HOUSEHOLDS)]
    say(f"2. {len(people)} lecteurs pendant {READ_DURATION} :")
    return read_load(target, people, BUDGET_PATH, say)


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, say: Say = print) -> int:
    return prove(argv, environ, say, description="Preuve de charge du budget (C14).", stages=stages)


if __name__ == "__main__":
    sys.exit(main())
