"""Le p95 de `public.frigo_etat` sur un foyer d'un an d'historique (plan « Semaine et Frigo », W8d).

La mesure de `ops/mesure_frigo.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge.
"""

import sys
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_frigo

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def test_le_frigo_d_un_an_d_historique_se_lit_en_100_ms_au_p95_et_ne_laisse_rien() -> None:
    with connecte(DSN_ADMIN) as connexion:
        resultat = mesure_frigo.measure(connexion)
        restant = connexion.execute(
            "select count(*) from public.household where id = %s", (resultat.household,)
        ).fetchone()

    assert resultat.volume == mesure_frigo.Volume(slots=1480, portions=420, live_portions=40, products=60)
    frigo = resultat.fridge
    assert frigo["door"] == {
        "state": "ok",
        "portions": 40,
        "dishes": 10,
        "to_take_out": 0,
        "to_discard": 0,
        "single_dish": None,
    }
    # le pire cas : la bulle passe toutes ses situations avant de dire que tout est frais
    assert frigo["bubble"] == {"kind": "all_fresh"}
    lieux = frigo["places"]
    assert [len(lieux["fridge"]["dishes"]), len(lieux["freezer"]["dishes"])] == [4, 6]
    assert sum(plat["take_out"] is not None for plat in lieux["freezer"]["dishes"]) == 4
    produits = [lieux[lieu]["products"] for lieu in ("fridge", "freezer", "pantry")]
    assert [len(liste) for liste in produits] == [20, 20, 20]
    assert sum(produit["to_check"] for liste in produits for produit in liste) == 15
    assert len(resultat.durations_ms) == mesure_frigo.CALLS
    assert "Execution Time" in resultat.slowest_plan
    assert resultat.percentile(95) <= mesure_frigo.P95_LIMIT_MS
    assert restant == (0,)
