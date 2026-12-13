"""Le p95 de `public.bilan_jours`, 28 jours d'un foyer d'un an d'historique (plan « Semaine et Frigo », W9).

La mesure de `ops/mesure_bilan.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge.
"""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_bilan

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def test_le_bilan_de_28_jours_d_un_an_d_historique_se_lit_en_100_ms_au_p95_et_ne_laisse_rien() -> None:
    with connecte(DSN_ADMIN) as connexion:
        resultat = mesure_bilan.measure(connexion)
        restant = connexion.execute(
            "select count(*) from public.household where id = %s", (resultat.household,)
        ).fetchone()

    bilan = resultat.review
    hier = date.fromisoformat(bilan["days"][-1]["day"])
    changement = hier - timedelta(days=13)
    # Sam lit le bilan de Léa : 28 jours complets, chacun jugé contre l'objectif valable ce jour-là.
    assert (bilan["person_id"], bilan["period"]) == (str(resultat.lea), "last_28_days")
    assert [jour["day"] for jour in bilan["days"]] == [
        (hier - timedelta(days=ecart)).isoformat() for ecart in range(27, -1, -1)
    ]
    assert all(jour["complete"] and not jour["marked"] for jour in bilan["days"])
    assert {(jour["energy_kcal"], jour["protein_g"]) for jour in bilan["days"]} == {(660, 39)}
    assert [jour["goal"] for jour in bilan["days"]] == [
        {"energy_kcal": 2000, "protein_g": 120}
        if date.fromisoformat(jour["day"]) < changement
        else {"energy_kcal": 2200, "protein_g": 130}
        for jour in bilan["days"]
    ]
    assert bilan["streak"]["days"] > 28
    assert len(resultat.durations_ms) == mesure_bilan.CALLS
    assert "Execution Time" in resultat.slowest_plan
    assert resultat.percentile(95) <= mesure_bilan.P95_LIMIT_MS
    assert restant == (0,)
