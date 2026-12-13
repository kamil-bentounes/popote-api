"""Les bornes et le jour d'effet des objectifs : les mêmes en Python et en SQL (G1, G2).

La route borne la valeur avant d'écrire et dit « dès demain » à l'aperçu ; la base, seule à poser la date,
refuse ce qu'elle ne reconnaît pas. Un écart entre les deux ferait refuser un choix que l'écran proposait.
"""

from datetime import UTC, date, datetime, time

import pytest
from _fabrique import Fabrique

from popote_api.domain.goals import BOUNDS, effective_day
from popote_api.formats import PARIS

pytestmark = pytest.mark.integration

INSTANTS = [
    datetime.combine(jour, heure, PARIS)
    for jour, heure in [
        (date(2026, 11, 14), time(0)),
        (date(2026, 11, 14), time(23, 58)),
        (date(2026, 11, 15), time(0, 2)),
        (date(2026, 10, 25), time(0)),
        (date(2026, 10, 25), time(1, 30)),
        (date(2026, 10, 25), time(23, 59)),
        (date(2027, 3, 28), time(0)),
        (date(2027, 3, 28), time(3, 30)),
        (date(2027, 3, 28), time(23, 59)),
        (date(2027, 1, 31), time(23, 59)),
        (date(2027, 2, 28), time(23, 59)),
        (date(2027, 4, 30), time(23, 59)),
        (date(2027, 12, 31), time(23, 59)),
        (date(2028, 1, 1), time(0)),
        (date(2028, 2, 28), time(23, 59)),
        (date(2028, 2, 29), time(0)),
        (date(2028, 2, 29), time(23, 59)),
    ]
] + [
    # Les instants où l'UTC et Paris ne donnent pas le même jour.
    datetime(2026, 12, 31, 23, 30, tzinfo=UTC),
    datetime(2027, 6, 30, 22, 30, tzinfo=UTC),
    datetime(2027, 6, 30, 21, 59, tzinfo=UTC),
]


def test_les_bornes_de_la_base_sont_celles_du_domaine(fabrique: Fabrique) -> None:
    assert fabrique.admin.execute(
        "select goal, minimum, maximum, step from private.bornes_des_objectifs() order by goal"
    ).fetchall() == [
        (goal, bound.minimum, bound.maximum, bound.step) for goal, bound in sorted(BOUNDS.items())
    ]


@pytest.mark.parametrize("premiere_fois", [True, False])
def test_le_jour_d_effet_de_la_base_est_celui_du_domaine(fabrique: Fabrique, premiere_fois: bool) -> None:
    lus = fabrique.admin.execute(
        "select private.jour_d_effet(i, %s)"
        " from unnest(%s::timestamptz[]) with ordinality as l (i, n) order by n",
        (premiere_fois, INSTANTS),
    ).fetchall()

    assert [ligne[0] for ligne in lus] == [effective_day(i, first_time=premiere_fois) for i in INSTANTS]
