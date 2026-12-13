"""Le p95 de `public.etat_des_reglages` sur un foyer de trois ans (plan Foyer et réglages, G23b ; règle 2).

La mesure de `ops/mesure_reglages.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge.
"""

import sys
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_reglages

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def test_les_reglages_d_un_foyer_de_trois_ans_se_lisent_en_100_ms_au_p95_et_ne_laissent_rien(
    popote_available: str,
) -> None:
    del popote_available  # la carte Popote compte vraiment, comme sur l'essai
    with connecte(DSN_ADMIN) as connexion:
        resultat = mesure_reglages.mesure(connexion)
        restant = connexion.execute(
            "select count(*) from public.household where id = %s", (resultat.foyer,)
        ).fetchone()

    assert resultat.volume == mesure_reglages.Volume(
        cases=2200, extras=6000, observations=400, habitudes=300, signalements=40
    )
    etat = resultat.etat
    assert etat["person"]["first_name"] == "Sam"
    cartes = etat["cards"]
    assert cartes["goals"]["state"] == "set"
    assert cartes["goals"]["pending"] is not None
    assert cartes["notifications"] == {"state": "this_device", "devices_activated": 5}
    assert cartes["kitchen"]["state"] == "set"
    assert cartes["household"] == {"state": "two"}
    assert cartes["help"] == {"open_reports": 4, "fixed_unseen": 1}
    assert cartes["popote"] == {"state": "ok", "remaining_pct": 100, "blocking": None}
    assert len(resultat.durees_ms) == mesure_reglages.APPELS
    assert "Execution Time" in resultat.plan_le_plus_lent
    assert resultat.centile(95) <= mesure_reglages.SEUIL_P95_MS
    assert restant == (0,)
