"""Le p95 de la liste de courses et de « Tout ranger » sur un foyer d'un an d'historique (Cuisiner C10).

La mesure de `ops/preuve_courses.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge.
"""

import sys
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import preuve_courses

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def test_la_liste_et_le_rangement_d_un_an_d_historique_tiennent_100_ms_au_p95_et_ne_laissent_rien() -> None:
    with connecte(DSN_ADMIN) as connexion:
        resultat = preuve_courses.measure(connexion)
        restant = connexion.execute(
            "select count(*) from public.household where id = %s", (resultat.household,)
        ).fetchone()

    # le placard : 60 produits chargés, plus les 30 achats que Léa a cochés ; les lignes : 60 d'avant, plus
    # ses 30 cochées et ses 5 articles
    assert resultat.volume == preuve_courses.Volume(
        sessions=55, open_sessions=3, recipes=40, products=90, prices=60, lines=95
    )
    liste = resultat.shopping_list
    lignes = [ligne for rayon in liste["aisles"] for ligne in rayon["lines"]] + liste["at_home"]
    # les 60 aliments des trois sessions ouvertes, plus les articles ajoutés à la main
    assert len(lignes) == 65
    assert sum(ligne["for"]["manual"] for ligne in lignes) == len(preuve_courses.MANUAL_ARTICLES)
    assert liste["counts"] == {"done": preuve_courses.CHECKED_LINES, "total": 50}
    # 15 aliments couverts par le placard : « Déjà chez toi » se calcule, et le coût de tout le reste
    assert len(liste["at_home"]) == 15
    assert liste["estimate_cents"] is not None
    assert resultat.storage == {"status": "ok", "portions": 12}
    for mesure in (resultat.shopping_list_ms, resultat.storage_ms):
        assert len(mesure.durations_ms) == preuve_courses.CALLS
        assert "Execution Time" in mesure.slowest_plan
        assert mesure.percentile(95) <= preuve_courses.P95_LIMIT_MS
    assert restant == (0,)
