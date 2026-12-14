#!/usr/bin/env python3
"""Prouve sous charge, sur l'essai, la Semaine et le Frigo (plan « Semaine et Frigo », W21).

Ce que le script fait, et vérifie lui-même :
1. 25 foyers de deux personnes chargés comme celui de `ops/mesure_semaine.py`, 25 comme celui de
   `ops/mesure_frigo.py` (un an d'historique chacun), et une session pour chacune des 100 personnes ;
2. k6 : les 50 de la Semaine lisent `GET /api/v1/me/week`, puis les 50 du Frigo `GET /api/v1/me/fridge`,
   pendant 2 minutes chacun, une lecture toutes les 6 s, en renvoyant l'`ETag` comme le front : p95 sous
   300 ms, rien d'autre que `200` et `304`, et une majorité de `304` (rien ne change pendant la lecture) ;
3. la course au « Jeter » : un foyer de deux et 10 parts du même plat au frigo ; 25 « Jeter » partent
   ensemble, chacun sur une part (la part `i % 10`) avec la version lue : exactement 10 passent (`201`), les
   15 autres sont refusés (`409 parts_changees` ou `part_non_eligible`), et chaque part est jetée une fois ;
4. à la fin, même après un échec, rien ne reste (`ops/_charge.py`).

Le p95 côté base, foyer chargé, est l'affaire de `ops/mesure_semaine.py` et `ops/mesure_frigo.py`.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a          # lu sans rien afficher
    uv run python ops/preuve_semaine_frigo.py --a-blanc     # lectures seules
    uv run python ops/preuve_semaine_frigo.py               # la preuve, sur l'essai
    uv run python ops/preuve_semaine_frigo.py --locale      # la répétition, contre la pile et l'API locales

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
from typing import Final, LiteralString
from uuid import UUID, uuid4

import mesure_frigo
import mesure_semaine
from _charge import (
    READ_DURATION,
    Bench,
    Discrepancy,
    Outcome,
    Person,
    Say,
    Target,
    Write,
    prove,
    race,
    read_load,
)

HOUSEHOLDS: Final = 25
HISTORY_DAYS: Final = 365
WEEK_PATH: Final = "/api/v1/me/week"
FRIDGE_PATH: Final = "/api/v1/me/fridge"
PORTIONS: Final = 10
DISCARDS: Final = 25
DISH: Final = "Lasagnes de la course"
DISCARDED: Final = Outcome("jetes", 201)
TOO_LATE: Final = Outcome("refuses", 409, "code", ("parts_changees", "part_non_eligible"))


def seed_loaded_households(bench: Bench, load: Sequence[LiteralString], count: int) -> list[UUID]:
    """`count` foyers posés par le chargeur `load` d'une mesure ; rend leurs personnes, deux par foyer."""
    people: list[UUID] = []
    for _ in range(count):
        household, sam, lea = uuid4(), uuid4(), uuid4()
        parameters = {"foyer": household, "graine": str(household), "sam": sam, "lea": lea}
        with bench.connection.transaction():
            for statement in load:
                bench.connection.execute(statement, parameters | {"historique": HISTORY_DAYS})
            bench.claim(household, [sam, lea])
        people += [sam, lea]
    return people


def seed_dish(bench: Bench) -> tuple[list[UUID], list[UUID]]:
    """Un foyer de deux et `PORTIONS` parts du même plat, bonnes trois jours ; rend parts et membres."""
    household, people = bench.add_household(["Sam", "Léa"])
    portions = [
        row[0]
        for row in bench.connection.execute(
            "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
            " cooked_on, due_on, location)"
            " select %s, %s, 340, 480, 31, 5, 40, 15, current_date - 1, current_date + 3, 'frigo'"
            " from generate_series(1, %s) returning id",
            (household, DISH, PORTIONS),
        )
    ]
    return portions, people


def discards(bench: Bench, people: Sequence[Person], portions: Sequence[UUID]) -> list[Write]:
    """Les « Jeter » de la course : le `i`-ième vise la part `i % PORTIONS`, avec la version lue avant."""
    read = {
        portion: (dish, version)
        for portion, dish, version in bench.connection.execute(
            "select id, dish_id, version from public.portion where id = any(%s)", (list(portions),)
        )
    }
    writes = []
    for index in range(DISCARDS):
        portion = portions[index % len(portions)]
        dish, version = read[portion]
        writes.append(
            Write(
                "POST",
                f"/api/v1/dishes/{dish}/discards",
                people[index % len(people)].token,
                {"id": str(uuid4()), "parts": [{"portion_id": str(portion), "version": version}]},
                key=str(uuid4()),
            )
        )
    return writes


def discarded_in_base(bench: Bench, portions: Sequence[UUID]) -> tuple[int, int]:
    """Les parts jetées, et les lignes de geste « Jeter » qui les visent."""
    return (
        bench.count(
            "select count(*) from public.portion where id = any(%s) and state = 'jetee'", (list(portions),)
        ),
        bench.count(
            "select count(*) from public.portion_gesture_item item"
            " join public.portion_gesture gesture on gesture.id = item.gesture_id"
            " where item.portion_id = any(%s) and gesture.kind = 'discard'",
            (list(portions),),
        ),
    )


def discard_discrepancy(discarded: int, refused: int, thrown: int, gestures: int) -> str | None:
    """L'écart à « chaque part jetée une fois, et une seule », ou rien."""
    if discarded != PORTIONS:
        return f"{discarded} « Jeter » acceptés pour {PORTIONS} parts"
    if refused != DISCARDS - PORTIONS:
        return f"{refused} refus au lieu de {DISCARDS - PORTIONS}"
    if (thrown, gestures) != (PORTIONS, PORTIONS):
        return f"la base garde {thrown} parts jetées et {gestures} gestes « Jeter » pour {PORTIONS} parts"
    return None


def discard_race(bench: Bench, target: Target, say: Say) -> None:
    """La course au « Jeter » ; `Discrepancy` si une part est jetée deux fois, ou si la base ne suit pas."""
    portions, members = seed_dish(bench)
    people = [bench.open_session(member) for member in members]
    result = race(target, discards(bench, people, portions), [DISCARDED, TOO_LATE])
    thrown, gestures = discarded_in_base(bench, portions)
    discarded, refused = result.counts[DISCARDED.name], result.counts[TOO_LATE.name]
    discrepancy = discard_discrepancy(discarded, refused, thrown, gestures)
    if discrepancy is None and result.unexpected:
        discrepancy = (
            "un « Jeter » a reçu une autre réponse que `201` ou `409 parts_changees`/`part_non_eligible`"
        )
    if discrepancy is not None:
        raise Discrepancy(discrepancy)
    say(
        f"   {discarded} acceptés, {refused} refusés ({result.retries} reprises comme le front"
        f" après un 5xx) ; la base garde {thrown} parts jetées, chacune par un seul geste."
    )


def stages(bench: Bench, target: Target, say: Say) -> bool:
    say(
        f"1. {HOUSEHOLDS} foyers chargés pour la Semaine, {HOUSEHOLDS} pour le Frigo,"
        " un an d'historique chacun."
    )
    week = [
        bench.open_session(member)
        for member in seed_loaded_households(bench, mesure_semaine.LOAD, HOUSEHOLDS)
    ]
    fridge = [
        bench.open_session(member) for member in seed_loaded_households(bench, mesure_frigo.LOAD, HOUSEHOLDS)
    ]
    say(
        f"2. {len(week)} lecteurs de la Semaine, puis {len(fridge)} du Frigo,"
        f" pendant {READ_DURATION} chacun :"
    )
    held = read_load(target, week, WEEK_PATH, say, revalidate=True)
    held = read_load(target, fridge, FRIDGE_PATH, say, revalidate=True) and held
    say(f"3. {DISCARDS} « Jeter » ensemble sur {PORTIONS} parts du même plat :")
    discard_race(bench, target, say)
    return held


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, say: Say = print) -> int:
    return prove(
        argv, environ, say, description="Preuve de charge de la Semaine et du Frigo (W21).", stages=stages
    )


if __name__ == "__main__":
    sys.exit(main())
