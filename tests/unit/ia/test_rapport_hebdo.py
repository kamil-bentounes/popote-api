"""Le rapport de la semaine de l'assistant (plan des évaluations de l'IA, § 5.2, I14c) : la semaine qu'il
mesure, les trois alertes qu'il en tire, ce qu'il écrit et ses garde-fous. Aucune base : la lecture est dans
`tests/integration/ia/test_rapport_hebdo_base.py`.
"""

import sys
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ops"))

import _semaine as semaine
import ia_rapport_hebdo as rapport
from ia_banque_mesure import BankMeasure

from popote_api.ia.llm_config import PresetName, load_llm_config, model_id_of

MONDAY = date(2027, 1, 4)
START, END = semaine.week_bounds(MONDAY)


def week(**changes: Any) -> rapport.Week:
    """Une semaine tranquille : rien n'y dépasse un seuil."""
    calm = rapport.Week(
        monday=MONDAY,
        start=START,
        end=END,
        tasks=(
            rapport.TaskCost("repondre_directe", calls=300, cost_microusd=700_000, target_microusd=990_000),
        ),
        links=(rapport.LinkCost("gemini_payant/gemini-3.5-flash-lite", calls=300, cost_microusd=700_000),),
        calls=320,
        reduced=16,
        rest=5,
        failures=(rapport.Failure("repondre_directe", "refus_modele", calls=2),),
        withdrawn_figures=3,
        first_words=(
            rapport.FirstWord("gemini_payant/gemini-3.5-flash-lite", answers=280, p50_ms=900, p95_ms=2100),
        ),
        nodes=(rapport.NodeFeedback("repondre", turns=280, feedback=7),),
        answers=280,
        strong_answers=14,
        strong_model="gemini-4-hydrogen",
        global_cap_microusd=50_000_000,
        households_over_cap=0,
        bank=BankMeasure(kept=40, corrected=2),
        open_alerts=(),
    )
    return replace(calm, **changes)


class TestLaSemaine:
    def test_elle_court_du_lundi_6_h_au_lundi_6_h_heure_de_paris(self) -> None:
        assert (START, END) == (datetime(2027, 1, 4, 5, tzinfo=UTC), datetime(2027, 1, 11, 5, tzinfo=UTC))

    def test_celle_du_passage_a_l_heure_d_ete_dure_une_heure_de_moins(self) -> None:
        start, end = semaine.week_bounds(date(2027, 3, 22))
        assert (start, end) == (datetime(2027, 3, 22, 5, tzinfo=UTC), datetime(2027, 3, 29, 4, tzinfo=UTC))

    def test_elle_commence_un_lundi(self) -> None:
        with pytest.raises(ValueError, match="lundi"):
            semaine.week_bounds(date(2027, 1, 5))

    @pytest.mark.parametrize(
        ("now", "monday"),
        [
            (datetime(2027, 1, 11, 4, 59, tzinfo=UTC), date(2026, 12, 28)),
            (datetime(2027, 1, 11, 5, 0, tzinfo=UTC), date(2027, 1, 4)),
            (datetime(2027, 1, 17, 22, 0, tzinfo=UTC), date(2027, 1, 4)),
        ],
        ids=["lundi-5-h-59-a-paris", "lundi-6-h-a-paris", "dimanche-soir"],
    )
    def test_par_defaut_c_est_la_derniere_semaine_finie(self, now: datetime, monday: date) -> None:
        assert semaine.last_full_week(now) == monday


def test_le_fort_est_le_modele_que_le_reglage_qualite_met_en_tete_de_repondre() -> None:
    config = load_llm_config()
    first = config.presets[PresetName("qualite")].tasks["repondre_outils"].first
    assert first is not None
    assert rapport.strong_model(config) == model_id_of(first) == "gemini-4-hydrogen"


def test_les_taches_de_reponse_existent() -> None:
    assert set(rapport.ANSWER_TASKS) <= set(load_llm_config().tasks)


class TestLesAlertes:
    def test_une_semaine_tranquille_n_en_ouvre_aucune(self) -> None:
        assert rapport.alerts_of(week()) == rapport.Alerts(
            projected_over_cap=False, strong_over_target=False, nodes=()
        )

    @pytest.mark.parametrize(
        ("cost", "over"),
        [(11_666_666, False), (11_666_667, True)],
        ids=["projete-au-plafond", "projete-au-dela"],
    )
    def test_le_cout_projete_sur_trente_jours_au_dela_du_plafond_global(self, cost: int, over: bool) -> None:
        tasks = (rapport.TaskCost("repondre_directe", calls=1, cost_microusd=cost, target_microusd=cost),)
        alerts = rapport.alerts_of(week(tasks=tasks, global_cap_microusd=50_000_000))
        assert alerts.projected_over_cap is over

    def test_un_foyer_au_dela_de_son_plafond_du_mois_suffit(self) -> None:
        assert rapport.alerts_of(week(households_over_cap=1)).projected_over_cap

    def test_sans_taux_de_change_le_plafond_global_n_est_pas_compare(self) -> None:
        assert not rapport.alerts_of(week(global_cap_microusd=None)).projected_over_cap

    @pytest.mark.parametrize(
        ("answers", "strong", "over"),
        [(200, 13, False), (200, 14, True), (9, 9, False)],
        ids=["a-1-3-fois-la-part", "au-dela", "trop-peu-de-reponses"],
    )
    def test_le_fort_au_dela_de_1_3_fois_sa_part_visee(self, answers: int, strong: int, over: bool) -> None:
        assert rapport.alerts_of(week(answers=answers, strong_answers=strong)).strong_over_target is over

    def test_ce_n_est_pas_ca_au_dela_de_5_pour_cent_sur_un_noeud(self) -> None:
        nodes = (
            rapport.NodeFeedback("aiguillage", turns=200, feedback=10),
            rapport.NodeFeedback("repondre", turns=200, feedback=11),
            rapport.NodeFeedback("aider", turns=9, feedback=9),
            rapport.NodeFeedback("resumer", turns=0, feedback=1),
        )
        assert rapport.alerts_of(week(nodes=nodes)).nodes == ("repondre",)


class TestLeRapport:
    def test_il_dit_chaque_mesure_du_plan(self) -> None:
        text = rapport.markdown(week(), rapport.alerts_of(week()), wake="non mesuré")
        for heading in (
            "# L'assistant, semaine du 04/01/2027",
            "## Coût",
            "## Modes",
            "## Échecs",
            "## Premier mot",
            "## « Ce n'est pas ça »",
            "## Réponses au fort",
            "## Banque",
            "## Réveil du conteneur",
            "## Alertes ouvertes",
        ):
            assert heading in text
        assert "| repondre_directe | 300 | 0,7000 $ | 0,9900 $ | 0,71 |" in text
        assert "| gemini_payant/gemini-3.5-flash-lite | 280 | 900 | 2 100 |" in text
        assert "| repondre | 280 | 7 | 2,5 % |" in text
        assert "| repondre_directe | refus_modele | 2 |" in text
        assert "Chiffres sans source retirés : 3." in text
        assert "mode réduit 16 (5,0 %), repos 5 (1,6 %)" in text
        assert "`gemini-4-hydrogen` : 14 réponses sur 280 (5,0 %)" in text
        assert "projeté sur 30 jours : 3,0000 $ ; plafond global du mois : 50,0000 $" in text
        assert "Gardées telles quelles : 40 ; corrigées : 2 ; gardées : 95,2 %." in text

    def test_il_nomme_les_alertes_de_la_semaine_et_les_alertes_ouvertes(self) -> None:
        opened = rapport.OpenAlert("retours_eleves", "repondre", datetime(2027, 1, 11, 5, tzinfo=UTC))
        nodes = (rapport.NodeFeedback("repondre", turns=100, feedback=6),)
        text = rapport.markdown(
            week(nodes=nodes, open_alerts=(opened,)), rapport.alerts_of(week(nodes=nodes)), wake="1 200 ms"
        )
        assert "« Ce n'est pas ça » au-delà de 5 % : `repondre`." in text
        assert "| retours_eleves | repondre | 11/01/2027 06:00 |" in text
        assert "Réveil du conteneur : 1 200 ms." in text

    def test_sans_taux_de_change_il_le_dit(self) -> None:
        text = rapport.markdown(week(global_cap_microusd=None), rapport.alerts_of(week()), wake="non mesuré")
        assert "aucun taux de change valable" in text

    def test_une_semaine_vide_ne_divise_pas_par_zero(self) -> None:
        empty = week(
            tasks=(),
            links=(),
            calls=0,
            reduced=0,
            rest=0,
            failures=(),
            first_words=(),
            nodes=(),
            answers=0,
            strong_answers=0,
            bank=BankMeasure(kept=0, corrected=0),
        )
        text = rapport.markdown(empty, rapport.alerts_of(empty), wake="non mesuré")
        assert "Aucun appel cette semaine." in text
        assert "Aucune opération rangée par le modèle n'a été validée cette semaine." in text
        assert "`gemini-4-hydrogen` : 0 réponse sur 0." in text


class TestLesGardeFous:
    @pytest.mark.parametrize(
        ("argv", "said"),
        [
            (["--applique"], "--report-dir"),
            (["--applique", "--report-dir", "/nulle-part/rapports"], "n'existe pas"),
            (["--semaine", "2027-01-05"], "lundi"),
        ],
        ids=["appliquer-sans-dossier", "dossier-absent", "semaine-hors-lundi"],
    )
    def test_une_erreur_d_utilisation_ne_lit_rien(
        self, argv: list[str], said: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as raised:
            rapport.main(argv, environ={})
        assert raised.value.code == 2
        assert said in capsys.readouterr().err

    def test_appliquer_ne_porte_que_sur_la_derniere_semaine_finie(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Les alertes disent l'état présent : une semaine plus ancienne en rouvrirait de résolues.
        argv = ["--semaine", "2027-01-04", "--applique", "--report-dir", str(tmp_path)]
        with pytest.raises(SystemExit) as raised:
            rapport.main(argv, environ={}, now=lambda: datetime(2027, 1, 18, 12, tzinfo=UTC))
        assert raised.value.code == 2
        assert "dernière semaine finie" in capsys.readouterr().err

    def test_sans_base_designee_rien_n_est_lu(self) -> None:
        said: list[str] = []
        assert rapport.main(["--semaine", "2027-01-04"], environ={}, say=said.append) == 2
        assert any("POPOTE_ADMIN_DSN" in line for line in said)
