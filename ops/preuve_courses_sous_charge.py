#!/usr/bin/env python3
"""Prouve sous charge, sur l'essai, la liste de courses et « Tout ranger » (Cuisiner C10).

Ce que le script fait, et vérifie lui-même :
1. 25 foyers de deux personnes, Sam et Léa, chargés comme celui de `ops/preuve_courses.py` (40 recettes, un
   an de sessions rangées, trois sessions ouvertes, une liste à moitié cochée, les plats à ranger pesés), et
   une session pour chacune des 50 personnes ;
2. k6 : les 50 lisent `GET /api/v1/shopping-list` pendant 2 minutes, une lecture toutes les 6 s, en renvoyant
   l'`ETag` comme l'écran du magasin : p95 sous 300 ms, rien d'autre que `200` et `304`, une majorité de
   `304`. L'écran relit toutes les 3 s ; 50 personnes à ce rythme feraient 1 000 lectures par minute d'une
   seule adresse, au-delà de ses 600 (`security/debit.py`) : la cadence est donc celle des autres preuves ;
3. la course au cochage, dans le premier foyer : 25 « Pris » de la même ligne partent ensemble, Sam et Léa en
   alternance, chacun avec la version lue : un seul coche (`200 checked`), les 24 autres trouvent la ligne
   déjà cochée de la même quantité (`200 already_done`), et un seul article entre au placard ;
4. la course au rangement, dans le deuxième foyer : 25 « Tout ranger » de la session à ranger partent
   ensemble, chacun avec sa clé : un seul range (`200`), les 24 autres trouvent la session déjà rangée par un
   autre « Tout ranger » (`409 session_deja_rangee`), et la base range une fois (un rangement, un seul jeu de
   barquettes, chaque retrait du placard écrit une fois) ;
5. à la fin, même après un échec, rien ne reste (`ops/_charge.py`).

Le p95 côté base, foyer chargé, est l'affaire de `ops/preuve_courses.py`.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a              # lu sans rien afficher
    uv run python ops/preuve_courses_sous_charge.py --a-blanc   # lectures seules
    uv run python ops/preuve_courses_sous_charge.py             # la preuve, sur l'essai
    uv run python ops/preuve_courses_sous_charge.py --locale    # la répétition, en local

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
from dataclasses import dataclass
from typing import Final
from uuid import UUID, uuid4

import preuve_courses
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
    run_k6,
)

HOUSEHOLDS: Final = 25
PRESSES: Final = 25
SHOPPING_LIST_PATH: Final = "/api/v1/shopping-list"
CHECKED: Final = Outcome("coches", 200, "outcome", ("checked",))
ALREADY_CHECKED: Final = Outcome("deja_coches", 200, "outcome", ("already_done",))
# Le chargement de `ops/preuve_courses.py` mesure le rangement par la base, sans la proposition ; celle de la
# route demande un poids par plat (`409 pesee_requise`) : les plats sont pesés, comme à la balance.
WEIGH_THE_DISHES: Final = (
    "update public.cook_dressing_recipe set weighed_g = 1400 where session_id = %s and cooked"
)


@dataclass(frozen=True, slots=True)
class Household:
    id: UUID
    members: tuple[UUID, UUID]  # Sam, puis Léa
    to_store: UUID  # la session à ranger


def seed_households(bench: Bench, count: int) -> list[Household]:
    """`count` foyers chargés comme celui de `ops/preuve_courses.py`, puis les statistiques de la base."""
    households = []
    for _ in range(count):
        parameters = preuve_courses.household_parameters()
        with bench.connection.transaction():
            preuve_courses.load_household(bench.connection, parameters)
            bench.connection.execute(WEIGH_THE_DISHES, (parameters["a_ranger"],))
            bench.claim(parameters["foyer"], [parameters["sam"], parameters["lea"]])
        households.append(
            Household(parameters["foyer"], (parameters["sam"], parameters["lea"]), parameters["a_ranger"])
        )
    bench.connection.execute(preuve_courses.ANALYZE)
    return households


def checks(bench: Bench, household: Household, people: Sequence[Person]) -> tuple[str, list[Write]]:
    """Les « Pris » de la course : tous sur la première ligne d'aliment à acheter, à la version lue."""
    with bench.connection.transaction(force_rollback=True):
        shopping_list = preuve_courses.read_list_as(bench.connection, household.members[0])
    line = next(
        line for line in preuve_courses.lines_to_buy(shopping_list) if line["line_key"].startswith("food:")
    )
    return line["line_key"], [
        Write(
            "PUT",
            f"/api/v1/shopping-lines/{line['line_key']}/taken",
            people[index % len(people)].token,
            {"taken": line["to_buy"]},
            key=str(uuid4()),
            if_match=f'"v{line["version"]}"',
        )
        for index in range(PRESSES)
    ]


def stocked_from(bench: Bench, household: Household, line_key: str) -> int:
    """Les articles que la ligne a mis au placard."""
    return bench.count(
        "select count(*) from public.stock_item where household_id = %s and shopping_line_id = %s",
        (household.id, line_key),
    )


def check_discrepancy(checked: int, already: int, stocked: int) -> str | None:
    """L'écart à « une ligne cochée une fois, un article au placard », ou rien."""
    if (checked, already) != (1, PRESSES - 1):
        return f"{checked} cochages et {already} « déjà fait » pour {PRESSES} appuis sur la même ligne"
    if stocked != 1:
        return f"la ligne a mis {stocked} articles au placard"
    return None


def check_race(bench: Bench, target: Target, household: Household, say: Say) -> None:
    people = [bench.open_session(member) for member in household.members]
    line_key, writes = checks(bench, household, people)
    result = race(target, writes, [CHECKED, ALREADY_CHECKED])
    stocked = stocked_from(bench, household, line_key)
    checked, already = result.counts[CHECKED.name], result.counts[ALREADY_CHECKED.name]
    discrepancy = check_discrepancy(checked, already, stocked)
    if discrepancy is None and result.unexpected:
        discrepancy = "un « Pris » a reçu une autre réponse que `200 checked` ou `200 already_done`"
    if discrepancy is not None:
        raise Discrepancy(discrepancy)
    say(
        f"   {checked} cochage, {already} « déjà fait » ({result.retries} reprises comme le front"
        " après un 5xx) ; un seul article au placard."
    )


@dataclass(frozen=True, slots=True)
class Storage:
    storages: int
    portions: int
    portions_listed: int  # celles que le rangement rend à chaque appui
    debits: int
    debited_foods: int
    state: str


def storage_discrepancy(stored: int, already: int, storage: Storage) -> str | None:
    """L'écart à « un appui range, les autres trouvent la session rangée, une fois », ou rien."""
    if (stored, already) != (1, PRESSES - 1):
        return f"{stored} rangements et {already} « déjà rangée » pour {PRESSES} « Tout ranger »"
    if storage.storages != 1 or storage.state != "stored":
        return f"{storage.storages} rangements, et la session est `{storage.state}`"
    if storage.portions != storage.portions_listed or storage.portions == 0:
        return f"{storage.portions} barquettes en base pour {storage.portions_listed} rendues"
    if storage.debits != storage.debited_foods or storage.debits == 0:
        return f"{storage.debits} retraits du placard pour {storage.debited_foods} aliments"
    return None


def read_storage(bench: Bench, session: UUID) -> Storage:
    row = bench.connection.execute(
        "select (select count(*) from public.cook_storage where session_id = %(session)s),"
        " (select count(*) from public.portion where cook_session_id = %(session)s),"
        " (select coalesce(sum(cardinality(portion_ids)), 0) from public.cook_storage"
        "   where session_id = %(session)s),"
        " (select count(*) from public.cook_pantry_debit where session_id = %(session)s),"
        " (select count(distinct (food_id, measure)) from public.cook_pantry_debit"
        "   where session_id = %(session)s),"
        " (select state from public.cook_session where id = %(session)s)",
        {"session": session},
    ).fetchone()
    assert row is not None  # noqa: S101  # un `select` sans `from` rend une ligne
    return Storage(*row)


def storage_race(bench: Bench, target: Target, household: Household, say: Say) -> None:
    people = [bench.open_session(member) for member in household.members]
    result = run_k6(
        "rangements.js",
        {
            "api": target.api,
            "origin": target.origin,
            "session": str(household.to_store),
            "tokens": [person.token for person in people],
            "presses": PRESSES,
        },
    )
    stored = round(result.value("ranges", "count"))
    already = round(result.value("deja_ranges", "count"))
    storage = read_storage(bench, household.to_store)
    discrepancy = storage_discrepancy(stored, already, storage)
    if discrepancy is None and not result.passed:
        discrepancy = "un « Tout ranger » a reçu une autre réponse que `200` ou `409 session_deja_rangee`"
    if discrepancy is not None:
        raise Discrepancy(discrepancy)
    retries = round(result.value("reprises", "count"))
    say(
        f"   {stored} rangement, {already} « déjà rangée » ({retries} reprises) ;"
        f" la base a rangé une fois : {storage.portions} barquettes, {storage.debits} retraits du placard."
    )


def stages(bench: Bench, target: Target, say: Say) -> bool:
    say(f"1. {HOUSEHOLDS} foyers de deux personnes, un an de cuisine chacun.")
    households = seed_households(bench, HOUSEHOLDS)
    readers = [bench.open_session(member) for household in households for member in household.members]
    say(f"2. {len(readers)} lecteurs de la liste pendant {READ_DURATION} :")
    held = read_load(target, readers, SHOPPING_LIST_PATH, say, revalidate=True)
    say(f"3. {PRESSES} « Pris » ensemble sur la même ligne :")
    check_race(bench, target, households[0], say)
    say(f"4. {PRESSES} « Tout ranger » ensemble sur la même session :")
    storage_race(bench, target, households[1], say)
    return held


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, say: Say = print) -> int:
    return prove(
        argv, environ, say, description="Preuve de charge de la liste et du rangement (C10).", stages=stages
    )


if __name__ == "__main__":
    sys.exit(main())
