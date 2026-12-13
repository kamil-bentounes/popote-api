"""Le p95 de `public.budget_etat` (B1) sur un an de budget, puis avec cinq fois plus de dépenses.

Budget cœur C5 et C14.

La mesure de `ops/mesure_budget.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge.
"""

import sys
from datetime import datetime, time
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_budget

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def le_14_passe() -> datetime:
    """Le dernier 14 à 10 h : l'état lu ne dépend pas du jour où tourne la CI."""
    maintenant = datetime.now(mesure_budget.PARIS)
    moment = datetime.combine(maintenant.date().replace(day=14), time(10), mesure_budget.PARIS)
    if moment <= maintenant:
        return moment
    return (
        moment.replace(month=moment.month - 1)
        if moment.month > 1
        else moment.replace(year=moment.year - 1, month=12)
    )


@pytest.mark.parametrize(("facteur", "operations"), [(1, 900), (5, 4_500)])
def test_b1_se_lit_en_100_ms_au_p95_sur_un_an_de_budget_et_ne_laisse_rien(
    facteur: int, operations: int
) -> None:
    with connecte(DSN_ADMIN) as connexion:
        resultat = mesure_budget.mesure(connexion, facteur, le_14_passe())
        restant = connexion.execute(
            "select count(*) from public.household where id = %s", (resultat.foyer,)
        ).fetchone()

    volume = resultat.volume
    assert operations * 0.8 <= volume.operations <= operations * 1.1
    assert (volume.mois, volume.charges, volume.a_ranger) == (mesure_budget.MOIS_OUVERTS, 10, 4)
    assert volume.lectures >= 2 * 300
    etat = resultat.etat
    assert etat["setup"]["state"] == "posed"
    assert etat["bank"]["state"] == "connected"
    assert etat["review"]["state"] == "due"
    assert etat["tile"]["state"] == "monthly_review"
    assert len(resultat.durees_ms) == mesure_budget.APPELS
    assert "Execution Time" in resultat.plan_le_plus_lent
    assert resultat.centile(95) <= mesure_budget.SEUIL_P95_MS
    assert restant == (0,)
