"""Les jours d'une part en base (0270, 0272) rendent ce que rend l'oracle de la spec (`_modele_dates.py`).

2 000 tirages à graine fixe, de 2026 à 2028 : pour chaque part (au frigo, au congélateur, sortie, mangée,
jetée) et chaque jour où on la regarde, `private.jour_limite`, `etat_de_la_part` et `urgence_de_la_part`
disent ce que dit l'oracle ; et l'état bascule à « à jeter » exactement à 0 h de Paris le jour de sa date,
jours de 23 h et de 25 h compris.
Lecture seule : les parts viennent de `unnest(...)`, aucune ligne n'est écrite.
"""

import random
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta
from typing import Any, get_args

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from _modele_dates import COLUMNS, KEEPING_DAYS, PARIS, Portion, Where, paris_day, state, urgency

pytestmark = pytest.mark.integration

SEED = 20261114
DRAWS = 2000
FIRST_DAY, LAST_DAY = date(2026, 1, 1), date(2028, 12, 31)
# Les jours de 25 h et de 23 h du calendrier tiré, et leurs lendemains : une date y tombe à coup sûr.
CLOCK_CHANGE_DAYS = [
    date(2026, 10, 25),
    date(2027, 3, 28),
    date(2027, 10, 31),
    date(2028, 3, 26),
    date(2028, 10, 29),
]
DAYS_OF_THE_DATE = [day + timedelta(days=after) for day in CLOCK_CHANGE_DAYS for after in (0, 1)]

JUDGE = """
  select d.due_on, private.etat_de_la_part(x.location, x.state, d.due_on, x.today),
         private.urgence_de_la_part(x.location, x.state, d.due_on, x.today)
    from unnest(%s::text[], %s::text[], %s::date[], %s::date[], %s::date[], %s::date[]) with ordinality
           as x(location, state, cooked_on, frozen_on, taken_out_on, today, position)
   cross join lateral (
           select private.jour_limite(x.location, x.state, x.cooked_on, x.frozen_on, x.taken_out_on) as due_on
         ) d
   order by x.position
"""
STATE_AT = """
  select private.etat_de_la_part(x.location, x.state, x.due_on, private.jour_de_paris(x.instant))
    from unnest(%s::text[], %s::text[], %s::date[], %s::timestamptz[]) with ordinality
           as x(location, state, due_on, instant, position)
   order by x.position
"""


@pytest.fixture(scope="module")
def admin() -> Iterator[psycopg.Connection[Any]]:
    with connecte(DSN_ADMIN) as connexion:
        connexion.autocommit = True
        yield connexion


def draw_portions_and_days() -> list[tuple[Portion, date]]:
    """Une part et le jour où on la regarde : du jour qui fait courir sa date à trois jours après celle-ci."""
    rng = random.Random(SEED)
    span = (LAST_DAY - FIRST_DAY).days
    draws = []
    for _ in range(DRAWS):
        portion = Portion(rng.choice(get_args(Where)), FIRST_DAY + timedelta(days=rng.randint(0, span)))
        today = portion.start + timedelta(days=rng.randint(0, (portion.due_on - portion.start).days + 3))
        draws.append((portion, today))
    return draws


def stored_columns(portion: Portion) -> tuple[str, str, date, date | None, date | None]:
    """Les colonnes qu'écrit la base : une part congelée a été cuite avant, une part sortie congelée avant."""
    location, state_column = COLUMNS[portion.where]
    if portion.where == "freezer":
        return location, state_column, portion.start - timedelta(days=1), portion.start, None
    if portion.where == "taken_out":
        frozen_on = portion.start - timedelta(days=30)
        return location, state_column, frozen_on - timedelta(days=1), frozen_on, portion.start
    return location, state_column, portion.start, None, None


def judged_by_the_database(
    admin: psycopg.Connection[Any], draws: list[tuple[Portion, date]]
) -> list[tuple[date, str, dict[str, Any] | None]]:
    columns = [stored_columns(portion) for portion, _ in draws]
    return admin.execute(
        JUDGE, [*map(list, zip(*columns, strict=True)), [today for _, today in draws]]
    ).fetchall()


def test_la_base_compte_les_jours_et_dit_les_mots_de_la_spec(admin: psycopg.Connection[Any]) -> None:
    draws = draw_portions_and_days()
    judged = judged_by_the_database(admin, draws)

    differences = [
        (portion, today, got)
        for (portion, today), got in zip(draws, judged, strict=True)
        if got != (portion.due_on, state(portion, today), urgency(portion, today))
    ]
    assert differences == []
    # Le tirage n'est pas vide de sens : chaque état et chaque mot du tableau y paraît.
    assert {s for _, s, _ in judged} == {"fridge", "freezer", "taken_out", "to_discard", "eaten", "discarded"}
    assert {u["code"] for _, _, u in judged if u} == {
        "days_left", "last_day_tomorrow", "eat_today", "to_discard", "freezer_until", "finish_within",
        "taken_out_today", "taken_out_yesterday",
    }  # fmt: skip


def portions_due_on_clock_change_days() -> list[Portion]:
    """Les parts vivantes tirées, et une de chaque sorte due un jour de changement d'heure ou le lendemain."""
    living: list[Where] = ["fridge", "freezer", "taken_out"]
    drawn = [portion for portion, _ in draw_portions_and_days() if portion.where in living]
    forced = [
        Portion(where, due_on - timedelta(days=KEEPING_DAYS[where]))
        for where in living
        for due_on in DAYS_OF_THE_DATE
    ]
    return drawn + forced


def test_une_part_passe_a_jeter_a_0_h_de_paris_le_jour_de_sa_date(admin: psycopg.Connection[Any]) -> None:
    portions = portions_due_on_clock_change_days()
    assert {portion.due_on for portion in portions} >= set(DAYS_OF_THE_DATE)
    # La dernière seconde de la veille, puis le premier instant du jour, construits en heure de Paris.
    judged = [
        (portion, instant)
        for portion in portions
        for instant in (
            datetime.combine(portion.due_on - timedelta(days=1), time(23, 59, 59), PARIS),
            datetime.combine(portion.due_on, time(0), PARIS),
        )
    ]
    rows = admin.execute(
        STATE_AT,
        [
            [COLUMNS[portion.where][0] for portion, _ in judged],
            [COLUMNS[portion.where][1] for portion, _ in judged],
            [portion.due_on for portion, _ in judged],
            [instant for _, instant in judged],
        ],
    ).fetchall()

    expected = [state(portion, paris_day(instant)) for portion, instant in judged]
    assert [state_in_database for (state_in_database,) in rows] == expected
    assert expected[1::2] == ["to_discard"] * len(portions)
    assert "to_discard" not in expected[0::2]
