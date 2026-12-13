"""Le p95 de `public.semaine_etat` sur un foyer d'un an d'historique (plan « Semaine et Frigo », W7d).

La mesure de `ops/mesure_semaine.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge de deux.
"""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_semaine

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def test_la_semaine_d_un_an_d_historique_se_lit_en_100_ms_au_p95_et_ne_laisse_rien() -> None:
    with connecte(DSN_ADMIN) as connexion:
        resultat = mesure_semaine.measure(connexion)
        restant = connexion.execute(
            "select count(*) from public.household where id = %s", (resultat.household,)
        ).fetchone()

    assert resultat.volume == mesure_semaine.Volume(
        slots=1488, extras=1464, portions=420, live_portions=40, entries=365
    )
    semaine = resultat.week
    demain = (date.fromisoformat(semaine["today"]) + timedelta(days=1)).isoformat()
    assert {personne["first_name"] for personne in semaine["people"]} == {"Sam", "Léa"}
    assert len(semaine["days"]) == 14
    # le pire cas : aucune des cinq premières situations ne s'applique
    assert semaine["bubble"]["kind"] == "all_set"
    assert semaine["bubble"]["next"]["day"] == demain
    assert semaine["fresh"]["count"] == 0
    cartes = [carte for jour in semaine["days"] for repas in jour["meals"] for carte in repas["cards"]]
    assert len(cartes) == 14 * 2
    assert {carte["label"]["code"] for carte in cartes if carte["label"]} == {"eaten", "to_take_out"}
    assert len(resultat.durations_ms) == mesure_semaine.CALLS
    assert "Execution Time" in resultat.slowest_plan
    assert resultat.percentile(95) <= mesure_semaine.P95_LIMIT_MS
    assert restant == (0,)
