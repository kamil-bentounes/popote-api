"""Le p95 de `public.aujourdhui_etat` sur un foyer d'un an d'historique (plan « Aujourd'hui », A6d).

La mesure de `ops/mesure_today.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge de deux.

Une base de CI ne porte que le foyer mesuré : une lecture qui parcourt toute une table y reste rapide, puis
s'effondre quand d'autres foyers la remplissent (1,4 s au p95 sous 50 lecteurs, #1051). Le second test compte
les pages lues par l'écran, seul puis avec des voisins : un compte, à la différence d'une durée, ne dépend pas
de la charge de la machine.
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_today

# Le premier appel lit encore les catalogues : le compte retenu est le plus petit de quelques appels.
APPELS_COMPTES = 5
# Un index qui gagne un niveau ajoute une page par descente ; parcourir les lignes des voisins en ajoute des
# centaines au moins.
PAGES_DE_PLUS_TOLEREES = 50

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
    assert ecran["chore"]["kind"] == "discard"
    assert ecran["worlds"]["week"]["state"] == "upcoming"
    assert len(resultat.durees_ms) == mesure_today.APPELS
    assert "Execution Time" in resultat.plan_le_plus_lent
    assert resultat.centile(95) <= mesure_today.SEUIL_P95_MS
    assert restant == (0,)


def test_l_ecran_d_un_foyer_ne_lit_pas_les_lignes_de_ses_voisins() -> None:
    maintenant = datetime.now(UTC)
    with connecte(DSN_ADMIN) as connexion:
        seul = mesure_today.mesure(connexion, maintenant, appels=APPELS_COMPTES)
        entoure = mesure_today.mesure(connexion, maintenant, voisins=True, appels=APPELS_COMPTES)

    assert seul.volume == entoure.volume
    assert min(entoure.pages) - min(seul.pages) <= PAGES_DE_PLUS_TOLEREES
