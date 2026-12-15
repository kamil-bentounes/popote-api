"""La liste des recettes et la fiche en 100 ms au p95 sur 1 426 recettes (Cuisiner, voie recettes, R3 et R12).

La mesure de `ops/mesure_recettes.py`, rejouée sur la base locale avec le même volume et la borne de l'essai.
La base locale est plus rapide que l'essai : la durée y tient bien avant de tenir là-bas (#1240). Les sondes
par index, elles, ne dépendent pas de la machine : une page qui sonde une table pour chaque recette du
catalogue grandit avec lui.
"""

import sys
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_recettes

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]


def test_la_liste_et_la_fiche_de_1426_recettes_se_lisent_en_100_ms_au_p95_et_ne_laissent_rien() -> None:
    with connecte(DSN_ADMIN) as connexion:
        resultat = mesure_recettes.measure(connexion)
        restant = connexion.execute(
            "select (select count(*) from public.household where id = %(foyer)s),"
            " (select count(*) from public.recipe where title like %(catalogue)s)",
            {"foyer": resultat.household, "catalogue": f"{mesure_recettes.CATALOGUE_TITLE} {resultat.seed}%"},
        ).fetchone()

    assert resultat.volume == mesure_recettes.Volume(
        recipes=100, catalogue=1326, ingredients=14260, steps=800, stock=40, cooked=40
    )
    # chaque lecture mesurée rend ce que l'écran montrerait : sinon elle ne mesurerait rien
    assert resultat.shown == {"first_page": 10, "with_fridge": 10, "search": 10, "sheet": 1}
    assert set(resultat.durations_ms) == set(mesure_recettes.READS)
    assert all(len(durations) == mesure_recettes.CALLS for durations in resultat.durations_ms.values())
    assert "Execution Time" in resultat.slowest_plan
    p95 = {read: resultat.percentile(read, 95) for read in mesure_recettes.READS}
    assert all(duration <= mesure_recettes.P95_LIMIT_MS for duration in p95.values()), p95
    # au plus une sonde par recette montrée, dans chaque table : la nutrition de la page, pas du catalogue
    assert set(resultat.index_probes) == set(mesure_recettes.LISTS)
    assert all(
        count <= resultat.shown[read]
        for read, probes in resultat.index_probes.items()
        for count in probes.values()
    ), resultat.index_probes
    assert restant == (0, 0)
