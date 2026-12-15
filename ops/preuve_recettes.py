#!/usr/bin/env python3
"""Prouve sous charge, sur l'essai, la liste des recettes (Recettes R12).

Ce que le script fait, et vérifie lui-même :
1. 25 foyers d'une personne, chacun avec 40 recettes à lui, et une session pour chacune ;
2. k6 : les 25 lisent `GET /api/v1/recipes` (la première page : leurs recettes et le catalogue de l'essai)
   pendant 2 minutes, une lecture toutes les 6 s, en renvoyant l'`ETag` comme le front : p95 sous 300 ms,
   rien d'autre que `200` et `304` ;
3. à la fin, même après un échec, rien ne reste (`ops/_charge.py`).

Le catalogue est celui de l'essai, dont la taille est dite : en poser un aurait laissé des recettes publiques
que ses personnes verraient, le balayage n'emportant que les recettes des foyers marqués. Le p95 côté base sur
le catalogue de la prod est l'affaire de `ops/mesure_recettes.py`. Les lectures par le modèle ne se font pas
sur l'essai (aucune dépense d'IA) : la concurrence et la tenue du pool se prouvent avec le modèle simulé, dans
`tests/e2e_api/test_recettes_cuisiner.py`.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a      # lu sans rien afficher
    uv run python ops/preuve_recettes.py --a-blanc      # lectures seules
    uv run python ops/preuve_recettes.py                # la preuve, sur l'essai
    uv run python ops/preuve_recettes.py --locale       # la répétition, contre la pile et l'API locales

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
from typing import Final
from uuid import UUID

from _charge import READ_DURATION, Bench, Say, Target, prove, read_load

HOUSEHOLDS: Final = 25
RECIPES: Final = 40
RECIPES_PATH: Final = "/api/v1/recipes"


def seed_recipe_households(bench: Bench, count: int) -> list[UUID]:
    """`count` foyers d'une personne et leurs `RECIPES` recettes ; rend les personnes."""
    people: list[UUID] = []
    for _ in range(count):
        household, (person,) = bench.add_household(["Sam"])
        bench.connection.execute(
            "insert into public.recipe (owner_household_id, origin, visibility, title, yield_servings,"
            " servings_origin, freezable, active_time_min, created_by)"
            " select %s, 'manuelle', 'privee', 'Plat ' || n, 4, 'written', n %% 3 = 0, 8 * (2 + n %% 7), %s"
            " from generate_series(1, %s) as n",
            (household, person, RECIPES),
        )
        people.append(person)
    return people


def stages(bench: Bench, target: Target, say: Say) -> bool:
    catalogue = bench.count("select count(*) from public.recipe where owner_household_id is null")
    say(
        f"1. {HOUSEHOLDS} foyers d'une personne, {RECIPES} recettes chacun ;"
        f" le catalogue de l'essai : {catalogue} recettes."
    )
    people = [bench.open_session(person) for person in seed_recipe_households(bench, HOUSEHOLDS)]
    say(f"2. {len(people)} lecteurs pendant {READ_DURATION} :")
    return read_load(target, people, RECIPES_PATH, say, revalidate=True)


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, say: Say = print) -> int:
    return prove(
        argv, environ, say, description="Preuve de charge de la liste des recettes (R12).", stages=stages
    )


if __name__ == "__main__":
    sys.exit(main())
