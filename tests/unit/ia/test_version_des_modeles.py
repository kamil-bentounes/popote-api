"""`config_version` de `llm-config.yaml` ne se réutilise jamais : tout changement la fait monter."""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import version_des_modeles as outil

FUSIONNE = "config_version: 1.2.0\nproviders: {}\n"


def test_un_fichier_inchange_garde_sa_version() -> None:
    assert outil.erreur(FUSIONNE, FUSIONNE) is None


def test_un_fichier_absent_de_main_n_a_rien_a_comparer() -> None:
    assert outil.erreur(None, "config_version: 0.1.0\n") is None


@pytest.mark.parametrize("version", ["1.2.1", "1.3.0", "2.0.0", "1.10.0"])
def test_un_changement_qui_monte_la_version_passe(version: str) -> None:
    assert outil.erreur(FUSIONNE, f"config_version: {version}\nproviders: {{groq: {{}}}}\n") is None


@pytest.mark.parametrize(
    ("revision", "lue"),
    [
        ("config_version: 1.2.0\nproviders: {groq: {}}\n", "1.2.0"),
        ("# un commentaire de plus\nconfig_version: 1.2.0\nproviders: {}\n", "1.2.0"),
        ("config_version: 1.1.9\nproviders: {groq: {}}\n", "1.1.9"),
        ("config_version: 1.0.10\nproviders: {groq: {}}\n", "1.0.10"),
    ],
)
def test_un_changement_sans_version_plus_haute_est_refuse(revision: str, lue: str) -> None:
    assert outil.erreur(FUSIONNE, revision) == (
        f"llm-config.yaml a changé : config_version doit dépasser 1.2.0 (lue : {lue})"
    )


def test_la_ligne_de_commande_echoue_sur_une_version_reutilisee(tmp_path: Path) -> None:
    base = tmp_path / "main.yaml"
    revision = tmp_path / "branche.yaml"
    base.write_text(FUSIONNE)
    revision.write_text("config_version: 1.2.0\nproviders: {groq: {}}\n")
    commande = [sys.executable, outil.__file__, "--base", str(base), "--revision", str(revision)]

    refus = subprocess.run(commande, capture_output=True, text=True, check=False)  # noqa: S603
    revision.write_text("config_version: 1.3.0\nproviders: {groq: {}}\n")
    accord = subprocess.run(commande, capture_output=True, text=True, check=False)  # noqa: S603

    assert (refus.returncode, refus.stderr.strip()) == (
        1,
        "llm-config.yaml a changé : config_version doit dépasser 1.2.0 (lue : 1.2.0)",
    )
    assert accord.returncode == 0
