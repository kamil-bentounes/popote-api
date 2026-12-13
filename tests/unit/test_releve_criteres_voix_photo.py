"""Tests de ops/releve_criteres_voix_photo.py : les critères de voix et de photo, et leurs preuves."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import releve_criteres_voix_photo as outil

CUISINER = """# Le monde « Cuisiner »

## 3. Carte

1. Sam photographie une recette : hors des critères, ce point n'est pas relevé.

## 20. Critères d'acceptation (scénarios au clic)

Cinquante critères, joués avec une horloge fixée.

1. *Quand* Sam photographie une recette, *alors* le récapitulatif marque « supposé ».
2. *Quand* Sam choisit 10 parts, *alors* le menu suit.
3. *Négatif :* aucune notification ne porte un montant ;
   à la voix, aucun montant n'est dit.
4. *Quand* deux réponses se contredisent, *alors* la contradiction est dite.

Une note après les critères parle de photo, sans en être un.

## 21. Points ouverts

5. Une photo hors des critères.
"""


def specs(dossier: Path, **textes: str) -> Path:
    dossier.mkdir(exist_ok=True)
    for nom, texte in textes.items():
        (dossier / f"{nom}.md").write_text(texte, encoding="utf-8")
    return dossier


def preuves(fichier: Path, *lignes: str) -> Path:
    tableau = ["| Critère | Preuve | Ce qui manque |", "|---|---|---|", *lignes]
    fichier.write_text("# Preuves de 0.6\n\n" + "\n".join(tableau) + "\n", encoding="utf-8")
    return fichier


def releve(dossier: Path, fichier: Path) -> int:
    return outil.main([str(dossier), "--preuves", str(fichier)])


def test_seuls_les_points_de_voix_et_de_photo_des_criteres_sont_releves(tmp_path: Path) -> None:
    dossier = specs(tmp_path / "specs", **{"2026-11-14-monde-cuisiner-design": CUISINER})

    criteres = outil.read_criteria(dossier)

    assert [critere.name for critere in criteres] == ["monde-cuisiner/1", "monde-cuisiner/3"]


def test_un_critere_se_lit_avec_ses_lignes_de_suite(tmp_path: Path) -> None:
    dossier = specs(tmp_path / "specs", **{"2026-11-14-monde-cuisiner-design": CUISINER})

    (_, suite) = outil.read_criteria(dossier)

    assert suite.text == (
        "*Négatif :* aucune notification ne porte un montant ; à la voix, aucun montant n'est dit."
    )


def test_une_ligne_vide_au_milieu_d_un_critere_ne_le_coupe_pas(tmp_path: Path) -> None:
    texte = "## 9. Critères d'acceptation\n\n1. *Quand* Sam lit une recette,\n\n   *alors* il la dicte.\n"
    dossier = specs(tmp_path / "specs", **{"2026-11-13-parcours-entrer-design": texte})

    (critere,) = outil.read_criteria(dossier)

    assert critere.text == "*Quand* Sam lit une recette, *alors* il la dicte."


@pytest.mark.parametrize(
    "phrase",
    [
        "Sam dicte la liste.",
        "La Dictée s'arrête.",
        "Le mode vocal parle.",
        "Les messages vocaux partent.",
        "Une Étiquette se lit.",
        "Une etiquette sans accent se lit.",
        "Le ticket de caisse se lit.",
        "Les photos partent.",
        "La voix se tait.",
    ],
)
def test_chaque_mot_de_voix_ou_de_photo_releve_le_critere(tmp_path: Path, phrase: str) -> None:
    dossier = specs(tmp_path / "specs", socle=f"## 1. Critères d'acceptation\n\n1. {phrase}\n")

    assert [critere.name for critere in outil.read_criteria(dossier)] == ["socle/1"]


@pytest.mark.parametrize(
    "phrase", ["Une contradiction est dite.", "Une prédiction se trompe.", "Un zoom téléphoto."]
)
def test_un_mot_qui_ne_fait_que_contenir_la_racine_ne_releve_rien(tmp_path: Path, phrase: str) -> None:
    dossier = specs(tmp_path / "specs", socle=f"## 1. Critères d'acceptation\n\n1. {phrase}\n")

    assert outil.read_criteria(dossier) == []


def test_un_critere_sans_preuve_reste_ouvert_et_est_dit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dossier = specs(tmp_path / "specs", **{"2026-11-14-monde-cuisiner-design": CUISINER})
    fichier = preuves(tmp_path / "preuves.md", "| monde-cuisiner/1 | `tests/unit/test_photos.py` | |")

    code = releve(dossier, fichier)

    sortie = capsys.readouterr().out
    assert code == 1
    assert "2 critères de voix et de photo : 1 fermé, 1 ouvert." in sortie
    assert "monde-cuisiner/3 : *Négatif :* aucune notification" in sortie
    assert "monde-cuisiner/1 :" not in sortie


@pytest.mark.parametrize("cellule", ["", "—", "  —  "])
def test_une_preuve_vide_ou_un_tiret_laisse_le_critere_ouvert(tmp_path: Path, cellule: str) -> None:
    dossier = specs(tmp_path / "specs", socle="## 1. Critères d'acceptation\n\n1. La voix se tait.\n")
    fichier = preuves(tmp_path / "preuves.md", f"| socle/1 |{cellule}| la route J2 |")

    assert releve(dossier, fichier) == 1


def test_tout_critere_prouve_rend_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dossier = specs(tmp_path / "specs", **{"2026-11-14-monde-cuisiner-design": CUISINER})
    fichier = preuves(
        tmp_path / "preuves.md",
        "| `monde-cuisiner/1` | `tests/unit/test_photos.py` | |",
        "| `monde-cuisiner/3` | `tests/unit/ia/test_parlable.py` | |",
    )

    assert releve(dossier, fichier) == 0
    assert "2 critères de voix et de photo : 2 fermés, 0 ouvert." in capsys.readouterr().out


def test_une_preuve_qui_ne_vise_aucun_critere_releve_est_dite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dossier = specs(tmp_path / "specs", socle="## 1. Critères d'acceptation\n\n1. La voix se tait.\n")
    fichier = preuves(tmp_path / "preuves.md", "| socle/1 | un test | |", "| socle/7 | un autre | |")

    code = releve(dossier, fichier)

    assert code == 1
    assert "Preuves sans critère relevé :\n  socle/7" in capsys.readouterr().out


def test_un_dossier_sans_aucune_section_de_criteres_est_une_erreur(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dossier = specs(tmp_path / "specs", socle="# Le socle\n\n## 1. Carte\n\n1. La voix se tait.\n")

    assert releve(dossier, preuves(tmp_path / "preuves.md")) == 2
    assert "Aucune section « Critères d'acceptation »" in capsys.readouterr().err


def test_un_dossier_absent_est_une_erreur(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert releve(tmp_path / "absent", preuves(tmp_path / "preuves.md")) == 2
    assert "n'est pas un dossier" in capsys.readouterr().err


def test_un_fichier_de_preuves_absent_est_une_erreur(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dossier = specs(tmp_path / "specs", socle="## 1. Critères d'acceptation\n\n1. La voix se tait.\n")

    assert releve(dossier, tmp_path / "absent.md") == 2
    assert "Preuves illisibles" in capsys.readouterr().err


def test_un_numero_en_double_dans_une_spec_est_une_erreur(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    texte = "## 1. Critères d'acceptation\n\n1. La voix se tait.\n1. Une photo part.\n"
    dossier = specs(tmp_path / "specs", socle=texte)

    assert releve(dossier, preuves(tmp_path / "preuves.md")) == 2
    assert "socle/1 en double" in capsys.readouterr().err


def test_deux_specs_du_meme_nom_sont_une_erreur(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    texte = "## 1. Critères d'acceptation\n\n1. La voix se tait.\n"
    dossier = specs(
        tmp_path / "specs", **{"2026-11-12-socle-design": texte, "2026-12-01-socle-design": texte}
    )

    assert releve(dossier, preuves(tmp_path / "preuves.md")) == 2
    assert "socle/1 en double" in capsys.readouterr().err


def test_une_preuve_en_double_est_une_erreur(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dossier = specs(tmp_path / "specs", socle="## 1. Critères d'acceptation\n\n1. La voix se tait.\n")
    fichier = preuves(tmp_path / "preuves.md", "| socle/1 | un test | |", "| socle/1 | — | |")

    assert releve(dossier, fichier) == 2
    assert "socle/1 en double" in capsys.readouterr().err


def test_le_titre_des_criteres_se_reconnait_avec_l_apostrophe_typographique(tmp_path: Path) -> None:
    dossier = specs(tmp_path / "specs", socle="## 1. Critères d\u2019acceptation\n\n1. La voix se tait.\n")

    assert [critere.name for critere in outil.read_criteria(dossier)] == ["socle/1"]
