#!/usr/bin/env python3
"""Prouve sous charge, sur l'essai, l'écran « Aujourd'hui » et ses parts (plan « Aujourd'hui », A11b).

Ce que le script fait, et vérifie lui-même :
1. 25 foyers de deux personnes, Sam et Léa, chacun avec l'année d'historique de `ops/mesure_today.py`, et une
   session pour chacune des 50 personnes ;
2. k6 : les 50 lisent `GET /api/v1/me/today` pendant 2 minutes, une lecture toutes les 6 s chacune : p95 sous
   300 ms (spec § 9.3) et rien d'autre que `200` ;
3. k6 : un foyer de deux a 10 parts de chili au frigo ; 25 « Mangé » partent ensemble, chacun sur un repas
   libre des 7 derniers jours (seules les parts manquent) : exactement 10 acceptés et 15
   `409 part_plus_disponible`, et la base garde 10 saisies et plus aucune part au frigo ;
4. à la fin, même après un échec, rien ne reste (`ops/_charge.py`).

Ce que le plan demande aussi sur l'essai, et qu'un autre outil prouve : les migrations avant le code et
`tests/db` rejoué après (le job `migre-essai`), le p95 de P1 côté base (`ops/mesure_today.py`).

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a     # lu sans rien afficher
    uv run python ops/preuve_aujourdhui.py --a-blanc   # lectures seules
    uv run python ops/preuve_aujourdhui.py             # la preuve, sur l'essai
    uv run python ops/preuve_aujourdhui.py --locale    # la répétition, contre la pile et l'API locales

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
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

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
from mesure_today import CHARGEMENT, JOURS_D_HISTORIQUE

from popote_api.domain.moment import REPAS_BASE, moment_de

HOUSEHOLDS: Final = 25
PORTIONS: Final = 10
TAPS: Final = 25
PAST_DAYS: Final = 7  # `POST /me/meal-entries` : un repas d'aujourd'hui ou des 7 jours passés
DISH: Final = "Chili sin carne"
STOCK_DISH: Final[Mapping[str, Any]] = {
    "type": "stock_dish",
    "dish": {"recipe_id": None, "label": DISH, "location": "frigo", "state": "au_frais"},
}
TODAY_PATH: Final = "/api/v1/me/today"
MEAL_ENTRIES_PATH: Final = "/api/v1/me/meal-entries"
EATEN: Final = Outcome("manges", 201)
EXHAUSTED: Final = Outcome("refuses", 409, "code", ("part_plus_disponible",))


def today(now: datetime) -> date:
    """Le jour d'« Aujourd'hui » à `now`, celui que l'API lira."""
    return moment_de(now).day


def seed_today_households(bench: Bench, count: int, now: datetime) -> list[UUID]:
    """`count` foyers chargés comme celui de `ops/mesure_today.py` ; rend leurs personnes, deux par foyer."""
    moment = moment_de(now)
    people: list[UUID] = []
    for _ in range(count):
        household, sam, lea = uuid4(), uuid4(), uuid4()
        parameters = {
            "foyer": household,
            "graine": str(household),
            "sam": sam,
            "lea": lea,
            "jour": moment.day,
            "repas": REPAS_BASE[moment.meal],
            "historique": JOURS_D_HISTORIQUE,
        }
        with bench.connection.transaction():
            for statement in CHARGEMENT:
                bench.connection.execute(statement, parameters)
            bench.claim(household, [sam, lea])
        people += [sam, lea]
    return people


def seed_portions_household(bench: Bench) -> tuple[UUID, list[UUID]]:
    """Un foyer de deux et ses `PORTIONS` parts de chili au frigo, prêtes avant le plus vieux repas visé."""
    household, people = bench.add_household(["Sam", "Léa"])
    bench.connection.execute(
        "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
        " location, prepared_at, expires_at)"
        " select %s, %s, 340, 480, 31, 5, 40, 15, 'frigo', current_date - %s, now() + interval '3 days'"
        " from generate_series(1, %s)",
        (household, DISH, PAST_DAYS + 1, PORTIONS),
    )
    return household, people


def taps(people: Sequence[Person], day: date) -> list[Write]:
    """Un « Mangé » du chili par repas libre : chaque midi et chaque soir des 7 jours passés, pour chacun.

    Chaque appui a sa clé d'idempotence et son identifiant de saisie, comme deux appuis du front.
    """
    meals = [
        (person, day - timedelta(days=gap), meal)
        for gap in range(1, PAST_DAYS + 1)
        for meal in ("lunch", "dinner")
        for person in people
    ]
    return [
        Write(
            "POST",
            MEAL_ENTRIES_PATH,
            person.token,
            {
                "id": str(uuid4()),
                "day": eaten_on.isoformat(),
                "meal": meal,
                "habit_id": None,
                "items": [STOCK_DISH],
            },
            key=str(uuid4()),
        )
        for person, eaten_on, meal in meals[:TAPS]
    ]


def portions_left(bench: Bench, household: UUID) -> tuple[int, int]:
    """Les saisies vivantes du foyer, et ses parts encore à manger (au frais ou décongelées)."""
    return (
        bench.count(
            "select count(*) from public.meal_entry where household_id = %s and cancelled_at is null",
            (household,),
        ),
        bench.count(
            "select count(*) from public.portion"
            " where household_id = %s and state in ('au_frais', 'decongelee')",
            (household,),
        ),
    )


def portions_discrepancy(eaten: int, refused: int, entries: int, available: int) -> str | None:
    """L'écart à « exactement autant de succès que de parts », ou rien."""
    if eaten != PORTIONS:
        return f"{eaten} « Mangé » acceptés pour {PORTIONS} parts"
    if refused != TAPS - PORTIONS:
        return f"{refused} refus `part_plus_disponible` au lieu de {TAPS - PORTIONS}"
    if (entries, available) != (PORTIONS, 0):
        return f"la base garde {entries} saisies et {available} part au frigo"
    return None


def portion_race(bench: Bench, target: Target, say: Say) -> None:
    """La course aux parts ; `Discrepancy` si un « Mangé » de trop passe, ou si la base ne suit pas."""
    household, members = seed_portions_household(bench)
    people = [bench.open_session(member) for member in members]
    result = race(target, taps(people, today(datetime.now(UTC))), [EATEN, EXHAUSTED])
    eaten, refused = result.counts[EATEN.name], result.counts[EXHAUSTED.name]
    entries, available = portions_left(bench, household)
    discrepancy = portions_discrepancy(eaten, refused, entries, available)
    if discrepancy is None and result.unexpected:
        discrepancy = "un « Mangé » a reçu une autre réponse que `201` ou `409 part_plus_disponible`"
    if discrepancy is not None:
        raise Discrepancy(discrepancy)
    say(
        f"   {eaten} acceptés, {refused} refusés ({result.retries} reprises comme le front après un 5xx) ;"
        f" la base garde {entries} saisies et aucune part au frigo."
    )


def stages(bench: Bench, target: Target, say: Say) -> bool:
    say(f"1. {HOUSEHOLDS} foyers de deux personnes, un an d'historique chacun.")
    people = [
        bench.open_session(member) for member in seed_today_households(bench, HOUSEHOLDS, datetime.now(UTC))
    ]
    say(f"2. {len(people)} lecteurs pendant {READ_DURATION} :")
    reads_held = read_load(target, people, TODAY_PATH, say)
    say(f"3. {TAPS} « Mangé » ensemble sur {PORTIONS} parts :")
    portion_race(bench, target, say)
    return reads_held


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, say: Say = print) -> int:
    return prove(argv, environ, say, description="Preuve de charge d'« Aujourd'hui » (A11b).", stages=stages)


if __name__ == "__main__":
    sys.exit(main())
