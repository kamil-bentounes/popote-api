#!/usr/bin/env python3
"""Recalcule les valeurs par part que la liste des recettes lit (`recipe_nutrition`) par la règle de la fiche.

Usage :
    POPOTE_ADMIN_DSN=... uv run python ops/recalcule_les_valeurs_des_recettes.py [--recette ID]… [--applique]

La fiche calcule ses valeurs à chaque lecture ; la vignette, « Protéiné » et « Propose-moi » lisent
`recipe_nutrition`. Les recettes copiées de l'ancienne appli y gardent le calcul de celle-ci
(`scripts/recalcule.mjs`), qui donnait des valeurs à une recette couverte aux trois quarts : la vignette
disait « 60 kcal » quand la fiche disait « Valeurs inconnues ». Écrit les valeurs que la fiche montre, efface
celles qu'elle dit inconnues. Toutes les recettes, ou celles nommées par `--recette`.
À blanc par défaut.
Codes de sortie : 0 fait (ou dit ce qui serait fait), 1 rien à changer, 2 erreur d'utilisation ou de la base.
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import astuple
from itertools import groupby
from operator import itemgetter
from typing import Final, LiteralString
from uuid import UUID

import psycopg
from _geste import Say, dry_run, run
from psycopg.rows import TupleRow, dict_row

from popote_api.api.recipes import serving_values, weight_of
from popote_api.domain.recipes import nutrition

# Les colonnes que lisent `weight_of` et `serving_values`, comme `INGREDIENTS` de la fiche.
READ: Final[LiteralString] = """
select r.id as recipe_id, r.yield_servings, i.ordinal, i.qty, i.unit, i.state, i.grams_reference,
       i.confidence, i.food_id, f.ciqual_subgroup, f.nutrients
  from public.recipe r
  left join public.recipe_ingredient i on i.recipe_id = r.id
  left join public.food f on f.id = i.food_id
 where %(every)s or r.id = any(%(recipes)s::uuid[])
 order by r.id, i.ordinal
"""
STORED: Final[LiteralString] = """
select recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, kcal_margin, protein_g_margin, coverage
  from public.recipe_nutrition
 where recipe_id = any(%s::uuid[])
"""
# Deux recalculs ne se croisent pas ; la liste lit pendant ce temps.
LOCK: Final[LiteralString] = "lock table public.recipe_nutrition in share row exclusive mode"
WRITE: Final[LiteralString] = """
insert into public.recipe_nutrition (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, kcal_margin,
                                     protein_g_margin, coverage)
values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
on conflict (recipe_id) do update
   set grams = excluded.grams, kcal = excluded.kcal, protein_g = excluded.protein_g,
       fiber_g = excluded.fiber_g, carb_g = excluded.carb_g, fat_g = excluded.fat_g,
       kcal_margin = excluded.kcal_margin, protein_g_margin = excluded.protein_g_margin,
       coverage = excluded.coverage,
       computed_at = now()
"""
ERASE: Final[LiteralString] = "delete from public.recipe_nutrition where recipe_id = any(%s::uuid[])"


def sheet_values(
    connection: psycopg.Connection[TupleRow], recipes: Sequence[UUID]
) -> dict[UUID, nutrition.StoredValues | None]:
    """Pour chaque recette lue, ce que `recipe_nutrition` doit garder des valeurs de sa fiche."""
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(READ, {"every": not recipes, "recipes": list(recipes)}).fetchall()
    values: dict[UUID, nutrition.StoredValues | None] = {}
    for recipe, read in groupby(rows, key=itemgetter("recipe_id")):
        lines = list(read)
        servings = lines[0]["yield_servings"]
        lines = [line for line in lines if line["ordinal"] is not None]
        computed = (
            None if servings is None else serving_values([weight_of(line) for line in lines], lines, servings)
        )
        values[recipe] = nutrition.stored(computed)
    return values


def main(argv: Sequence[str], environ: Mapping[str, str], say: Say = print) -> int:
    parser = argparse.ArgumentParser(
        prog="recalcule_les_valeurs_des_recettes.py", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "--recette", type=UUID, action="append", default=[], help="une recette seule (répétable)"
    )
    parser.add_argument("--applique", action="store_true", help="écrit les valeurs (à blanc sinon)")
    arguments = parser.parse_args(argv)

    def recompute(connection: psycopg.Connection[TupleRow]) -> int:
        if arguments.applique:
            connection.execute(LOCK)
        computed = sheet_values(connection, arguments.recette)
        stored = {row[0]: tuple(row[1:]) for row in connection.execute(STORED, (list(computed),)).fetchall()}
        known = {recipe: values for recipe, values in computed.items() if values is not None}
        rows = {recipe: astuple(values) for recipe, values in known.items()}
        to_write = [(recipe, *row) for recipe, row in rows.items() if stored.get(recipe) != row]
        to_erase = [recipe for recipe, values in computed.items() if values is None and recipe in stored]
        unchanged = len(known) - len(to_write)
        say(
            f"{_count(len(computed), 'recette lue', 'recettes lues')} : "
            f"{_count(len(to_write), 'valeur à écrire', 'valeurs à écrire')}, "
            f"{len(to_erase)} à effacer (la fiche les dit inconnues), "
            f"{_count(unchanged, 'déjà juste', 'déjà justes')}."
        )
        if not to_write and not to_erase:
            say("Rien à changer.")
            return 1
        if not arguments.applique:
            dry_run(say)
            return 0
        with connection.cursor() as cursor:
            cursor.executemany(WRITE, to_write)
        connection.execute(ERASE, (to_erase,))
        say("Écrit.")
        return 0

    return run(environ, say, recompute)


def _count(number: int, one: str, several: str) -> str:
    return f"{number} {one if number <= 1 else several}"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
