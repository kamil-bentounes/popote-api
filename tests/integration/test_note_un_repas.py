"""Noter un repas (0234) : la surface de la fonction d'écriture.

`public.note_un_repas` écrit sous ses propres verrous dans des tables où aucun rôle n'écrit : elle est
`security definer`, au `search_path` fixé (ses droits sont dans `test_surface.py`). Elle ne prend aucun
instant (B19) : l'horloge est celle de la base.
"""

import pytest
from _fabrique import Fabrique

pytestmark = pytest.mark.integration


def test_la_fonction_est_definer_sans_instant_au_search_path_fixe(fabrique: Fabrique) -> None:
    assert fabrique.admin.execute(
        "select pg_get_function_identity_arguments(oid), pg_get_function_result(oid), prosecdef, provolatile,"
        " proconfig from pg_proc where oid = %s::regprocedure",
        ("public.note_un_repas(uuid, date, text, date, text, uuid, jsonb)",),
    ).fetchone() == (
        "p_entry uuid, p_day date, p_meal text, p_today_day date, p_today_meal text, p_habit uuid,"
        " p_items jsonb",
        "jsonb",
        True,
        "v",
        ["search_path=public, pg_temp"],
    )
