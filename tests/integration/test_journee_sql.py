"""La journée, la série et le moment d'un repas (0231) : ce que la composition de l'écran attend d'elles.

`public.aujourdhui_etat` (A5) les appelle et s'appuie sur leurs colonnes : ce test fige la forme. Les
deux lectures restent `security invoker`, pour que la RLS joue quand un client les atteint ; le moment d'un
repas est comparé, jour par jour, à l'heure de Paris que donne la base des fuseaux de Python.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

PARIS = ZoneInfo("Europe/Paris")


@pytest.mark.parametrize(
    ("fonction", "colonnes"),
    [
        (
            "private.journee_de(uuid, date)",
            "energy integer, protein integer, energy_exact numeric, protein_exact numeric,"
            " goals_set boolean, energy_goal integer, protein_goal integer",
        ),
        ("private.serie_de(uuid, date)", "days integer, counts_today boolean"),
    ],
)
def test_les_lectures_gardent_leur_forme_et_les_droits_de_l_appelant(
    fonction: str, colonnes: str, fabrique: Fabrique
) -> None:
    assert fabrique.admin.execute(
        "select pg_get_function_result(oid), prosecdef, provolatile, proconfig"
        " from pg_proc where oid = %s::regprocedure",
        (fonction,),
    ).fetchone() == (f"TABLE({colonnes})", False, "s", ["search_path=public, pg_temp"])


def test_le_moment_d_un_repas_est_immuable(fabrique: Fabrique) -> None:
    assert fabrique.admin.execute(
        "select pg_get_function_result(oid), prosecdef, provolatile"
        " from pg_proc where oid = 'private.moment_du_repas(date, text)'::regprocedure"
    ).fetchone() == ("timestamp with time zone", False, "i")


def test_le_moment_d_un_repas_est_midi_ou_19_h_a_paris_chaque_jour_de_deux_ans(fabrique: Fabrique) -> None:
    premier = date(2026, 1, 1)
    jours = [premier + timedelta(days=n) for n in range(731)]
    lus = fabrique.admin.execute(
        "select j, private.moment_du_repas(j, 'dejeuner'), private.moment_du_repas(j, 'diner')"
        " from unnest(%s::date[]) as j order by j",
        (jours,),
    ).fetchall()
    attendus = [
        (
            jour,
            datetime.combine(jour, time(12), PARIS).astimezone(UTC),
            datetime.combine(jour, time(19), PARIS).astimezone(UTC),
        )
        for jour in jours
    ]
    assert lus == attendus
