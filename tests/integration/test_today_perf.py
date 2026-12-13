"""Le p95 de `public.aujourdhui_etat` sur un foyer d'un an d'historique (plan « Aujourd'hui », A6d).

La mesure de `ops/mesure_today.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge de deux.
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_today

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def test_l_ecran_d_un_an_d_historique_se_lit_en_100_ms_au_p95_et_ne_laisse_rien() -> None:
    with connecte(DSN_ADMIN) as connexion:
        resultat = mesure_today.mesure(connexion, datetime.now(UTC))
        restant = connexion.execute(
            "select count(*) from public.household where id = %s", (resultat.foyer,)
        ).fetchone()

    assert resultat.volume == mesure_today.Volume(cases=738, extras=1460, parts=402, saisies=365)
    ecran = resultat.ecran
    assert ecran["person"]["first_name"] == "Sam"
    assert ecran["streak"]["days"] > 0
    assert ecran["meal_row"]["state"] == "planned"
    assert ecran["meal_row"]["other_ate_planned"] == {"first_name": "Léa"}
    assert ecran["chore"]["kind"] == "discard_thawed"
    assert ecran["worlds"]["week"]["state"] == "upcoming"
    assert len(resultat.durees_ms) == mesure_today.APPELS
    assert "Execution Time" in resultat.plan_le_plus_lent
    assert resultat.centile(95) <= mesure_today.SEUIL_P95_MS
    assert restant == (0,)
