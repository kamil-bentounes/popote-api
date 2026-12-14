"""La mesure de la banque sur données réelles, en nombres seulement (plan des évaluations, § 3.3, K9)."""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ops"))

import ia_banque_mesure as mesure


class TestLesLignes:
    def test_sans_operation_validee_il_le_dit(self) -> None:
        assert mesure.bank_lines(mesure.BankMeasure(kept=0, corrected=0)) == [
            "Aucune opération rangée par le modèle n'a été validée cette semaine."
        ]

    def test_en_deca_de_dix_les_nombres_sans_taux(self) -> None:
        text = " ".join(mesure.bank_lines(mesure.BankMeasure(kept=2, corrected=7)))
        assert "Gardées telles quelles : 2 ; corrigées : 7." in text
        assert "Trop peu pour un taux : il en faut 10." in text
        assert "%" not in text and "POPOTE_BUDGET_CLASSEMENT_PAR_MODELE" not in text

    def test_a_85_pour_cent_le_classement_reste(self) -> None:
        text = " ".join(mesure.bank_lines(mesure.BankMeasure(kept=17, corrected=3)))
        assert "Gardées telles quelles : 17 ; corrigées : 3 ; gardées : 85,0 %." in text
        assert "POPOTE_BUDGET_CLASSEMENT_PAR_MODELE" not in text

    def test_sous_85_pour_cent_il_dit_de_couper_le_classement_par_le_modele(self) -> None:
        text = " ".join(mesure.bank_lines(mesure.BankMeasure(kept=16, corrected=4)))
        assert "gardées : 80,0 %" in text
        assert "`POPOTE_BUDGET_CLASSEMENT_PAR_MODELE=false`" in text
        assert "le classement par règles continue" in text


class TestLesGardeFous:
    def test_une_semaine_hors_lundi_ne_lit_rien(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as raised:
            mesure.main(["--semaine", "2027-01-05"], environ={})
        assert raised.value.code == 2
        assert "lundi" in capsys.readouterr().err

    def test_sans_base_designee_rien_n_est_lu(self) -> None:
        said: list[str] = []
        code = mesure.main([], environ={}, say=said.append, now=lambda: datetime(2027, 1, 18, 12, tzinfo=UTC))
        assert code == 2
        assert said == ["La variable POPOTE_ADMIN_DSN est absente ou illisible : aucune base n'est désignée."]
