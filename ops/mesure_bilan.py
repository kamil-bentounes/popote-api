#!/usr/bin/env python3
"""Mesure le p95 de `public.bilan_jours` sur 28 jours d'un foyer d'un an d'historique (plan « Semaine et
Frigo », W9).

La preuve se fait sur l'essai : la borne est de 100 ms côté base. `tests/integration/test_bilan_perf.py`
rejoue la même mesure en local, à chaque CI. Le script ne tourne pas en CI contre l'essai.

Tout se passe dans une transaction, toujours annulée : rien ne reste, ni le foyer, ni ses personnes, ni
les statistiques de `analyze`.
1. Le chargement : le foyer d'un an d'historique de `ops/mesure_semaine.py`, plus les objectifs de Sam et de
   Léa : 2 000 kcal et 120 g depuis 400 jours, puis 2 200 kcal et 130 g depuis 14 jours.
2. Le pire cas : Sam lit le bilan de Léa sur la plus longue période ; ses 28 jours sont tous complets, avec
   leurs extras et leurs parts, et l'objectif change au milieu (chaque jour lit le sien).
3. La mesure : 300 appels de `public.bilan_jours`, sous le rôle `authenticated`, avec la revendication de
   Sam, chacun dans `explain (analyze, buffers)`. La durée d'un appel est mesurée par la base :
   planification plus exécution, sans le trajet réseau.
4. La sortie : p50, p95 et p99 (rang le plus proche), puis le plan de l'appel le plus lent. Ce plan ne
   montre que l'appel (durée et pages lues) : une fonction `security definer` ne se déplie pas.

Usage :
    uv run python ops/mesure_bilan.py      # la base locale
    set -a; . ~/.config/popote/secrets.env; set +a
    MESURE_BILAN_DSN="$ESSAI_DSN" uv run python ops/mesure_bilan.py   # l'essai

Environnement :
- `MESURE_BILAN_DSN` : la base mesurée (la base locale si la variable est vide). Elle n'est jamais affichée.
- `ESSAI_REF` ou `ESSAI_SUPABASE_URL` : la liste blanche d'une base distante.
Garde-fous : la prod est refusée, de même que toute base distante hors de la liste blanche, avant toute
connexion.
Codes de sortie : 0 p95 dans la borne, 1 p95 au-delà, 2 refus d'un garde-fou ou accès impossible.
"""

import json
import math
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

import psycopg
from aligne_droits import (
    AlignmentError,
    allowed_refs_for_dsn,
    check_target_dsn,
    check_target_dsn_allowed,
)
from mesure_semaine import CALLS, CLAIM, DURATION, HISTORY_DAYS, LOAD, LOCAL_DATABASE, P95_LIMIT_MS
from psycopg import sql

__all__ = ["CALLS", "P95_LIMIT_MS", "Result", "main", "measure"]

GOALS: Final[LiteralString] = """
    insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g, carb_g,
                                         fat_g, valid_from)
    select personne, %(foyer)s, objectif.kcal, objectif.protein_g, 30, 250, 70,
           (public.aujourdhui() - objectif.depuis)::timestamp at time zone 'Europe/Paris'
      from unnest(array[%(sam)s, %(lea)s]::uuid[]) as personne,
           (values (2000, 120, 400), (2200, 130, 14)) as objectif (kcal, protein_g, depuis)
"""
READ_REVIEW: Final = "select public.bilan_jours({}, 'last_28_days')"


class EmptyReviewError(Exception):
    pass


@dataclass(frozen=True)
class Result:
    household: UUID
    lea: UUID
    review: Mapping[str, Any]
    durations_ms: tuple[float, ...]
    slowest_plan: str

    def percentile(self, rank: int) -> float:
        """Le centile au rang le plus proche : une durée vraiment mesurée, jamais une interpolation."""
        ordered = sorted(self.durations_ms)
        return ordered[math.ceil(rank / 100 * len(ordered)) - 1]


def measure(connection: psycopg.Connection[Any]) -> Result:
    """Charge le foyer, mesure, puis annule tout : la base ressort telle qu'elle était entrée."""
    household, sam, lea = uuid4(), uuid4(), uuid4()
    parameters = {
        "foyer": household,
        "graine": str(household),
        "sam": sam,
        "lea": lea,
        "historique": HISTORY_DAYS,
    }
    read = sql.SQL(READ_REVIEW).format(sql.Literal(lea))
    with connection.transaction(force_rollback=True):
        connection.execute("set local statement_timeout = '30s'; set local lock_timeout = '5s'")
        for statement in (*LOAD, GOALS, "analyze public.nutrition_target"):
            connection.execute(statement, parameters)
        connection.execute("set local role authenticated")
        connection.execute(CLAIM, (json.dumps({"sub": str(sam), "role": "authenticated"}),))
        row = connection.execute(read).fetchone()
        if row is None or row[0] is None:
            raise EmptyReviewError("Sam ne lit pas le bilan de Léa : la mesure ne mesurerait rien")
        plans = [_explain(connection, read) for _ in range(CALLS)]
    _, slowest_plan = max(plans, key=lambda plan: plan[0])
    return Result(
        household=household,
        lea=lea,
        review=row[0],
        durations_ms=tuple(duration for duration, _ in plans),
        slowest_plan=slowest_plan,
    )


def _explain(connection: psycopg.Connection[Any], read: sql.Composed) -> tuple[float, str]:
    plan = "\n".join(
        str(line[0]) for line in connection.execute(sql.SQL("explain (analyze, buffers) ") + read)
    )
    return sum(float(duration) for _, duration in DURATION.findall(plan)), plan


def main() -> int:
    dsn = os.environ.get("MESURE_BILAN_DSN") or LOCAL_DATABASE
    try:
        check_target_dsn(dsn)
        check_target_dsn_allowed(dsn, allowed_refs_for_dsn())
    except AlignmentError as refusal:
        print(f"refusé : {refusal}", file=sys.stderr)
        return 2
    try:
        # Pas d'instruction préparée : le pooler (mode transaction) change de serveur entre deux transactions.
        with psycopg.connect(dsn, prepare_threshold=None, connect_timeout=15) as connection:
            result = measure(connection)
    except EmptyReviewError as error:
        print(f"mesure impossible : {error}", file=sys.stderr)
        return 2
    except psycopg.Error as error:
        # Ni le message ni la cause : celui d'une connexion refusée cite l'hôte et l'utilisateur.
        print(f"accès impossible : {type(error).__name__} {error.sqlstate or ''}", file=sys.stderr)
        return 2
    print(
        f"{len(result.durations_ms)} appels ; p50 {result.percentile(50):.1f} ms, p95 "
        f"{result.percentile(95):.1f} ms, p99 {result.percentile(99):.1f} ms (borne du p95 : "
        f"{P95_LIMIT_MS:.0f} ms)"
    )
    print("Plan de l'appel le plus lent :")
    print(result.slowest_plan)
    return 0 if result.percentile(95) <= P95_LIMIT_MS else 1


if __name__ == "__main__":
    sys.exit(main())
