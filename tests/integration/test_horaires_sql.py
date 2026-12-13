"""`private.fin_du_repas` (la base) et `meal_schedule.meal_end` (l'application) disent la même heure (D17).

Les deux décident quand un repas est passé : la base pour ses cases, l'application pour `valid_until`. Chaque
jour du 20 octobre 2026 au 5 avril 2027, qui couvre les deux changements d'heure (25 octobre, 28 mars).
"""

from datetime import date, datetime

import pytest
from _fabrique import Fabrique

from popote_api.domain.meal_schedule import meal_end
from popote_api.domain.moment import REPAS_BASE

pytestmark = pytest.mark.integration

PREMIER_JOUR = date(2026, 10, 20)
DERNIER_JOUR = date(2027, 4, 5)


def test_la_base_et_l_application_disent_la_meme_fin_de_repas(fabrique: Fabrique) -> None:
    lignes = fabrique.admin.execute(
        "select j::date, m.meal, private.fin_du_repas(j::date, m.meal)"
        "  from generate_series(%s::date, %s::date, interval '1 day') as j"
        " cross join unnest(%s::text[]) as m (meal)",
        (PREMIER_JOUR, DERNIER_JOUR, list(REPAS_BASE.values())),
    ).fetchall()
    repas_de_l_api = {code: repas for repas, code in REPAS_BASE.items()}

    ecarts: list[tuple[date, str, datetime, datetime]] = [
        (jour, code, fin, meal_end(jour, repas_de_l_api[code]))
        for jour, code, fin in lignes
        if fin != meal_end(jour, repas_de_l_api[code])
    ]

    assert len(lignes) == 2 * ((DERNIER_JOUR - PREMIER_JOUR).days + 1)
    assert ecarts == []
