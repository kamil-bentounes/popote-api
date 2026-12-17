#!/usr/bin/env python3
"""Mesure le p95 de la liste des recettes et de la fiche sur 1 426 recettes (plan Cuisiner, voie recettes, R3
et R12).

La preuve se fait sur l'essai : la borne est de 100 ms côté base. `tests/integration/test_recettes_perf.py`
rejoue la même mesure en local, à chaque CI. Le script ne tourne pas en CI contre l'essai.

Tout se passe dans une transaction, toujours annulée : rien ne reste, ni le foyer, ni ses recettes, ni le
catalogue ajouté, ni les statistiques de `analyze`.
1. Le chargement : un foyer de deux personnes, Sam et Léa, qui voit 1 426 recettes, la taille du catalogue
   de la prod : 100 à lui, de 8 étapes, et 1 326 du catalogue, dont la liste ne lit pas les étapes. Chacune a
   10 ingrédients ; ceux du catalogue n'ont pas d'état, comme en prod. 30 sont aimées, 20 « Plus jamais »,
   40 déjà cuisinées ; 40 aliments sur 60 sont au frigo, en grammes.
2. Les lectures, celles des routes (`api/recipes.py`) : la première page de la liste
   (`public.cuisiner_recettes`), « Avec mon frigo » (la plus lourde : chaque ligne de chaque recette contre le
   stock), une recherche qu'aucun titre ne contient (chaque ligne de chaque recette est lue), et la fiche
   (ses trois lectures, la durée d'un appel étant leur somme).
3. La mesure : 200 appels de chacune, sous le rôle `authenticated`, avec la revendication de Sam, chacun dans
   `explain (analyze, buffers)`. La durée d'un appel est mesurée par la base : planification plus exécution,
   sans le trajet réseau. Un appel de plus de chaque page de la liste compte ses sondes par index, table
   par table : une page de 10 recettes qui sonde une table une fois par recette du catalogue (la RLS ligne à
   ligne, une jointure en boucle) grandit avec lui, quand bien même sa durée tient encore.
4. La sortie : p50, p95 et p99 de chaque lecture (rang le plus proche), les sondes de chaque page, puis le
   plan de l'appel le plus lent.

Usage :
    uv run python ops/mesure_recettes.py      # la base locale
    set -a; . ~/.config/popote/secrets.env; set +a
    MESURE_RECETTES_DSN="$ESSAI_DSN" uv run python ops/mesure_recettes.py   # l'essai

Environnement :
- `MESURE_RECETTES_DSN` : la base mesurée (la base locale si la variable est vide), jamais affichée.
- `ESSAI_REF` ou `ESSAI_SUPABASE_URL` : la liste blanche d'une base distante.
Garde-fous : la prod est refusée, de même que toute base distante hors de la liste blanche, avant toute
connexion.
Codes de sortie : 0 p95 dans la borne, 1 p95 au-delà, 2 refus d'un garde-fou ou accès impossible.
"""

import json
import math
import os
import re
import sys
from collections.abc import Mapping, Sequence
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

from popote_api.api.recipes import INGREDIENTS, RECIPE, STEPS

LOCAL_DATABASE: Final = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
CALLS: Final = 200
P95_LIMIT_MS: Final = 100.0
CATALOGUE_TITLE: Final = "Mesure catalogue"
DURATION = re.compile(r"(Planning|Execution) Time: ([0-9.]+) ms")

# Les identifiants dérivent de la graine (`md5(graine || ...)::uuid`) : les lignes se relient sans table de
# passage. Les recettes 0 à 99 sont au foyer, 100 à 1 425 au catalogue. La recette `n` a pour ingrédients les
# aliments `n` à `n + 9` (modulo 60) : celles dont ils sont tous sous 40 n'ont rien qui manque au frigo.
LOAD: Final[tuple[LiteralString, ...]] = (
    "insert into public.household (id, name) values (%(foyer)s, 'Mesure Recettes')",
    """
    insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
    select '00000000-0000-0000-0000-000000000000', personne, 'authenticated', 'authenticated',
           'mesure-' || replace(personne::text, '-', '') || '@example.com', now(), now(), now()
      from unnest(array[%(sam)s, %(lea)s]::uuid[]) as personne
    """,
    """
    insert into public.user_profile (id, household_id, display_name)
    values (%(sam)s, %(foyer)s, 'Sam'), (%(lea)s, %(foyer)s, 'Léa')
    """,
    """
    insert into public.food (id, source, source_code, name, ciqual_subgroup)
    select md5(%(graine)s || ':aliment:' || n)::uuid, 'ciqual', 'mesure-' || %(graine)s || '-' || n,
           'Aliment ' || n, 'légumes'
      from generate_series(0, 59) as n
    """,
    """
    insert into public.recipe (id, owner_household_id, origin, visibility, title, yield_servings,
                               servings_origin, freezable, active_time_min, plannable)
    select md5(%(graine)s || ':recette:' || n)::uuid, case when n < 100 then %(foyer)s::uuid end,
           case when n < 100 then 'manuelle' else 'importee' end,
           case when n < 100 then 'privee' else 'publique' end,
           case when n < 100 then 'Plat ' || n else %(catalogue)s || ' ' || %(graine)s || ' ' || n end,
           4, 'written', n %% 3 = 0, 8 * (2 + n %% 7), true
      from generate_series(0, 1425) as n
    """,
    """
    insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit, state, confidence)
    select md5(%(graine)s || ':recette:' || n)::uuid, ligne, '100 g d''aliment ' || (n + ligne) %% 60,
           md5(%(graine)s || ':aliment:' || (n + ligne) %% 60)::uuid, 100, 'g',
           case when n < 100 then 'recognized' end, 1
      from generate_series(0, 1425) as n, generate_series(0, 9) as ligne
    """,
    # Chaque étape réécrit le temps actif de sa recette (`recipe_agrege`), au même total : de 16 à 64 minutes.
    """
    insert into public.recipe_step (recipe_id, ordinal, text, load_type, duration_min, duration_source,
                                    time_origin, scale_rule)
    select md5(%(graine)s || ':recette:' || n)::uuid, etape, 'Étape ' || etape || ' de ' || n, 'actif',
           2 + n %% 7, 'declaree', 'written', 'fixed'
      from generate_series(0, 99) as n, generate_series(0, 7) as etape
    """,
    """
    insert into public.recipe_nutrition (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, coverage)
    select md5(%(graine)s || ':recette:' || n)::uuid, 1600, 2000, 20 + n %% 30, 20, 200, 80, 1
      from generate_series(0, 1425) as n
    """,
    """
    insert into public.recipe_preference (household_id, recipe_id, kind)
    select %(foyer)s, md5(%(graine)s || ':recette:' || n)::uuid, case when n < 30 then 'like' else 'never' end
      from generate_series(0, 49) as n
    """,
    # Une barquette de session suffit à dire une recette cuisinée (`never_cooked`).
    """
    insert into public.portion (household_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g,
                                fat_g, state, source, prepared_at, expires_at)
    select %(foyer)s, md5(%(graine)s || ':recette:' || n)::uuid, 'Plat ' || n, 400, 500, 30, 5, 50, 20,
           'mangee', 'session', now() - interval '30 days', now() - interval '26 days'
      from generate_series(50, 89) as n
    """,
    """
    insert into public.stock_item (household_id, label, food_id, quantity, unit)
    select %(foyer)s, 'Aliment ' || n, md5(%(graine)s || ':aliment:' || n)::uuid, 500, 'g'
      from generate_series(0, 39) as n
    """,
    # Sans statistiques, le planificateur jugerait des tables vides ; elles s'annulent avec la transaction.
    """
    analyze public.recipe, public.recipe_ingredient, public.recipe_step, public.recipe_nutrition,
            public.recipe_preference, public.portion, public.stock_item, public.food
    """,
)

COUNT_VOLUME: Final[LiteralString] = """
    with mine as (select id, owner_household_id from public.recipe
                   where owner_household_id = %(foyer)s
                      or title like %(catalogue)s || ' ' || %(graine)s || ' %%')
    select (select count(*) from mine where owner_household_id is not null),
           (select count(*) from mine where owner_household_id is null),
           (select count(*) from public.recipe_ingredient where recipe_id in (select id from mine)),
           (select count(*) from public.recipe_step where recipe_id in (select id from mine)),
           (select count(*) from public.stock_item where household_id = %(foyer)s),
           (select count(*) from public.portion where household_id = %(foyer)s and source = 'session')
"""
CLAIM: Final[LiteralString] = "select set_config('request.jwt.claims', %s, true)"
# Les compteurs de la transaction en cours, ceux des fonctions appelées compris.
INDEX_PROBES: Final[LiteralString] = (
    "select relname, idx_scan from pg_catalog.pg_stat_xact_user_tables"
    " where schemaname = 'public' and idx_scan > 0"
)
LIST: Final[LiteralString] = (
    "select * from public.cuisiner_recettes(%(query)s, %(filters)s::text[], null, 10)"
)
# Ce qu'aucun titre ne contient : chaque ligne de chaque recette est lue avant d'être écartée ou retenue.
SEARCH: Final = "aliment 7"
LISTS: Final[Mapping[str, Mapping[str, Any]]] = {
    "first_page": {"query": None, "filters": []},
    "with_fridge": {"query": None, "filters": ["with_fridge"]},
    "search": {"query": SEARCH, "filters": []},
}
READS: Final = (*LISTS, "sheet")

type Statements = Sequence[tuple[LiteralString, Mapping[str, Any] | Sequence[Any]]]


class NothingToMeasureError(Exception):
    pass


@dataclass(frozen=True)
class Volume:
    recipes: int
    catalogue: int
    ingredients: int
    steps: int
    stock: int
    cooked: int


@dataclass(frozen=True)
class Result:
    household: UUID
    seed: str
    volume: Volume
    shown: Mapping[str, int]
    durations_ms: Mapping[str, tuple[float, ...]]
    index_probes: Mapping[str, Mapping[str, int]]
    slowest_plan: str

    def percentile(self, read: str, rank: int) -> float:
        """Le centile au rang le plus proche : une durée vraiment mesurée, jamais une interpolation."""
        ordered = sorted(self.durations_ms[read])
        return ordered[math.ceil(rank / 100 * len(ordered)) - 1]


def measure(connection: psycopg.Connection[Any]) -> Result:
    """Charge le foyer, mesure, puis annule tout : la base ressort telle qu'elle était entrée."""
    household, sam, lea = uuid4(), uuid4(), uuid4()
    seed = str(household)
    parameters = {"foyer": household, "graine": seed, "sam": sam, "lea": lea, "catalogue": CATALOGUE_TITLE}
    with connection.transaction(force_rollback=True):
        connection.execute("set local statement_timeout = '60s'; set local lock_timeout = '5s'")
        for statement in LOAD:
            connection.execute(statement, parameters)
        counts = connection.execute(COUNT_VOLUME, parameters).fetchone()
        assert counts is not None  # noqa: S101  # un `select` sans `from` rend une ligne
        recipe = connection.execute("select md5(%s || ':recette:0')::uuid", (seed,)).fetchone()
        assert recipe is not None  # noqa: S101  # idem
        sheet: Statements = (
            (RECIPE, {"household": household, "recipe": recipe[0]}),
            (INGREDIENTS, (recipe[0],)),
            (STEPS, {"household": household, "recipe": recipe[0]}),
        )
        connection.execute("set local role authenticated")
        connection.execute(CLAIM, (json.dumps({"sub": str(sam), "role": "authenticated"}),))
        shown = {read: len(connection.execute(LIST, values).fetchall()) for read, values in LISTS.items()}
        shown["sheet"] = len(connection.execute(*sheet[0]).fetchall())
        if not all(shown.values()):
            raise NothingToMeasureError(f"une lecture ne rend rien ({shown}) : elle ne mesurerait rien")
        index_probes = {read: _count_index_probes(connection, arguments) for read, arguments in LISTS.items()}
        plans = {
            read: [_explain(connection, ((LIST, arguments),)) for _ in range(CALLS)]
            for read, arguments in LISTS.items()
        }
        plans["sheet"] = [_explain(connection, sheet) for _ in range(CALLS)]
    _, slowest_plan = max((plan for calls in plans.values() for plan in calls), key=lambda plan: plan[0])
    return Result(
        household=household,
        seed=seed,
        volume=Volume(*counts),
        shown=shown,
        durations_ms={read: tuple(duration for duration, _ in calls) for read, calls in plans.items()},
        index_probes=index_probes,
        slowest_plan=slowest_plan,
    )


def _count_index_probes(connection: psycopg.Connection[Any], arguments: Mapping[str, Any]) -> dict[str, int]:
    """Les sondes par index d'un appel de la liste, table par table : l'écart des compteurs autour de lui."""
    before = dict(connection.execute(INDEX_PROBES).fetchall())
    connection.execute(LIST, arguments).fetchall()
    after = connection.execute(INDEX_PROBES).fetchall()
    return {table: probes - before.get(table, 0) for table, probes in after if probes > before.get(table, 0)}


def _explain(connection: psycopg.Connection[Any], statements: Statements) -> tuple[float, str]:
    """Un appel : ses lectures l'une après l'autre, et la somme de leurs durées."""
    plan = "\n".join(
        str(line[0])
        for statement, arguments in statements
        for line in connection.execute("explain (analyze, buffers) " + statement, arguments)
    )
    return sum(float(duration) for _, duration in DURATION.findall(plan)), plan


def main() -> int:
    dsn = os.environ.get("MESURE_RECETTES_DSN") or LOCAL_DATABASE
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
    except NothingToMeasureError as error:
        print(f"mesure impossible : {error}", file=sys.stderr)
        return 2
    except psycopg.Error as error:
        # Ni le message ni la cause : celui d'une connexion refusée cite l'hôte et l'utilisateur.
        print(f"accès impossible : {type(error).__name__} {error.sqlstate or ''}", file=sys.stderr)
        return 2
    print(f"{CALLS} appels par lecture ; {result.volume}")
    for read in READS:
        print(
            f"{read} : p50 {result.percentile(read, 50):.1f} ms, p95 {result.percentile(read, 95):.1f} ms, "
            f"p99 {result.percentile(read, 99):.1f} ms"
        )
    for read, probes in result.index_probes.items():
        print(f"{read} : sondes par index {dict(sorted(probes.items()))}")
    print(f"Borne du p95 : {P95_LIMIT_MS:.0f} ms. Plan de l'appel le plus lent :")
    print(result.slowest_plan)
    return 0 if all(result.percentile(read, 95) <= P95_LIMIT_MS for read in READS) else 1


if __name__ == "__main__":
    sys.exit(main())
