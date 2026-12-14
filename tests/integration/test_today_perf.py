"""Le p95 de `public.aujourdhui_etat` sur un foyer d'un an d'historique (plan « Aujourd'hui », A6d).

La mesure de `ops/mesure_today.py`, rejouée sur la base locale avec le même volume. La borne est celle de
l'essai (100 ms) : la base locale, plus rapide, laisse à l'essai une marge de deux.

Une base de CI ne porte que le foyer mesuré : une lecture qui parcourt toute une table y reste rapide, puis
s'effondre quand d'autres foyers la remplissent (1,4 s au p95 sous 50 lecteurs, #1051). Le second test compte,
table par table, les lignes lues par l'écran parmi quelques voisins, puis parmi deux fois plus : un compte,
à la différence d'une durée, ne dépend pas de la charge de la machine ; et des lignes, à la différence des
pages, ne dépendent pas du plan choisi pour lire celles du foyer. Jamais seul : sur des tables qui ne portent
que lui, parcourir une table entière est le bon plan, et l'écart mesuré serait celui d'une bascule de plan.
Un plan qui suit l'index du foyer sans borner les jours ne lit pas les voisins, mais relit toute l'année
du foyer : le même test vérifie que l'écran lit moins de cases que le foyer n'en a.
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from _connexions import DSN_ADMIN, connecte

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_today

# Une bascule de plan relit au plus quelques lignes du foyer (6 mesurées) ; lire toutes les cases d'une année
# sans s'arrêter au foyer ajoute les 365 de chaque voisin, et parcourir une table, des milliers.
LIGNES_DE_PLUS_TOLEREES = 100
VOISINS = 3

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


def test_l_ecran_d_un_foyer_ne_lit_ni_ses_voisins_ni_toute_son_annee() -> None:
    maintenant = datetime.now(UTC)
    with connecte(DSN_ADMIN) as connexion:
        parmi_peu = mesure_today.mesure(connexion, maintenant, voisins=VOISINS, appels=1)
        parmi_plus = mesure_today.mesure(connexion, maintenant, voisins=2 * VOISINS, appels=1)

    assert parmi_peu.volume == parmi_plus.volume
    de_plus = {
        table: lues - parmi_peu.lignes_lues.get(table, 0)
        for table, lues in parmi_plus.lignes_lues.items()
        if lues - parmi_peu.lignes_lues.get(table, 0) > LIGNES_DE_PLUS_TOLEREES
    }
    assert de_plus == {}
    cases_lues = [resultat.lignes_lues.get("meal_slot", 0) for resultat in (parmi_peu, parmi_plus)]
    assert max(cases_lues) < parmi_peu.volume.cases, cases_lues
