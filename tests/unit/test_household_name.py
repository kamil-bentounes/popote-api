"""Le nom du foyer (spec Foyer et réglages § 8) : sa forme, vérifiée avant la base. Noms inventés."""

import pytest

from popote_api.domain.household_name import MAX_LENGTH, household_name


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("A", "A"),
        ("a" * MAX_LENGTH, "a" * MAX_LENGTH),
        ("  Chez nous  ", "Chez nous"),
        ("\u00a0La cabane\u3000", "La cabane"),
        ("Cafe\u0301", "Café"),
        ("<b>Hameçon</b>", "<b>Hameçon</b>"),
        ("L'atelier & co. 🍲", "L'atelier & co. 🍲"),
        ("Le 12, rue de la Paix", "Le 12, rue de la Paix"),
    ],
)
def test_un_nom_admis_est_rendu_en_nfc_sans_blancs_autour(written: str, kept: str) -> None:
    assert household_name(written) == kept


@pytest.mark.parametrize(
    "written",
    [
        "",
        "   ",
        "\u3000",
        "a" * (MAX_LENGTH + 1),
        " " + "a" * (MAX_LENGTH + 1) + " ",
        "Chez\x00nous",
        "Chez\ud800nous",
        "Chez\tnous",
        "Chez\nnous",
        "Chez\x7fnous",
        "Chez\u0085nous",
        "Chez\u00adnous",
        "Chez\u061cnous",
        "Chez\u200bnous",
        "Chez\u200enous",
        "Chez\u202enous",
        "Chez\u2028nous",
        "Chez\u2060nous",
        "Chez\u2066nous",
        "Chez\ufeffnous",
        "https://piege.example",
        "HTTP:piege",
        "voir www.piege.example",
        "ftp://piege",
        "WWW.PIEGE",
    ],
)
def test_un_nom_refuse_est_none(written: str) -> None:
    assert household_name(written) is None


def test_la_longueur_se_compte_en_caracteres_apres_nfc() -> None:
    # 40 « é » écrits décomposés font 80 points de code, 40 une fois composés.
    assert household_name("e\u0301" * MAX_LENGTH) == "é" * MAX_LENGTH
