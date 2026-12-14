"""Le p95 de `public.jour_detail` sur un foyer d'un an d'historique (plan « Semaine et Frigo », W21).

La mesure de `ops/mesure_jour.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge.
"""

import sys
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_jour

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def test_la_journee_d_hier_d_un_an_d_historique_se_lit_en_100_ms_au_p95_et_ne_laisse_rien() -> None:
    with connecte(DSN_ADMIN) as connexion:
        resultat = mesure_jour.measure(connexion)
        restant = connexion.execute(
            "select count(*) from public.household where id = %s", (resultat.household,)
        ).fetchone()

    jour = resultat.day
    # Léa lit la journée de Sam : midi et dîner mangés, leurs extras, la barquette, l'objectif de ce jour.
    assert (jour["person_id"], jour["complete"], jour["marked"]) == (str(resultat.sam), True, False)
    assert [ligne["label"] for ligne in jour["blocks"]["lunch"]["lines"]] == ["Sandwich"]
    assert sorted(ligne["kind"] for ligne in jour["blocks"]["dinner"]["lines"]) == ["free", "portion"]
    assert jour["gauges"] == {
        "energy_kcal": 660,
        "protein_g": 39,
        "goal": {"energy_kcal": 2200, "protein_g": 130},
    }
    assert len(resultat.durations_ms) == mesure_jour.CALLS
    assert "Execution Time" in resultat.slowest_plan
    assert resultat.percentile(95) <= mesure_jour.P95_LIMIT_MS
    assert restant == (0,)
