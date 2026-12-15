"""Les jobs planifiés de la prod ne font rien tant que `PROD_ACTIVE` (environnement `prod`) ne vaut pas `oui`.

Un `if` de job ne voit pas les variables d'un environnement : GitHub ne les donne qu'une fois le job entré
dedans. La porte est donc la première étape de chaque job, et toutes les suivantes en dépendent.
"""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
PLANIFIES_DE_PROD = ("departs.yml", "push-veille.yml", "budget-lectures.yml", "reveil-prod.yml")
OUVERTE = "steps.porte.outputs.ouverte == 'oui'"


def _environnements(job: dict[str, Any]) -> list[str]:
    environnement = job.get("environment")
    if environnement == "${{ matrix.environnement }}":
        return list(job["strategy"]["matrix"]["environnement"])
    return [environnement] if environnement else []


def _jobs_de_prod(fichier: str) -> list[dict[str, Any]]:
    workflow = yaml.safe_load((WORKFLOWS / fichier).read_text())
    return [job for job in workflow["jobs"].values() if "prod" in _environnements(job)]


def _ouvre_la_porte(porte: dict[str, Any], matrice: str, prod_active: str, sortie: Path) -> str:
    valeurs = {"${{ matrix.environnement }}": matrice, "${{ vars.PROD_ACTIVE }}": prod_active}
    environnement = {nom: valeurs.get(valeur, valeur) for nom, valeur in porte["env"].items()}
    subprocess.run(  # noqa: S603  # le script lu est celui du dépôt
        ["/bin/bash", "-euo", "pipefail", "-c", porte["run"]],
        env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(sortie), **environnement},
        check=True,
        capture_output=True,
    )
    (ligne,) = sortie.read_text().splitlines()
    return ligne


@pytest.mark.parametrize("fichier", PLANIFIES_DE_PROD)
def test_chaque_passe_planifiee_a_son_job_de_prod(fichier: str) -> None:
    workflow = yaml.safe_load((WORKFLOWS / fichier).read_text())
    # PyYAML lit la clé `on` comme le booléen vrai.
    assert "schedule" in workflow[True]
    assert len(_jobs_de_prod(fichier)) == 1


@pytest.mark.parametrize("fichier", PLANIFIES_DE_PROD)
def test_aucune_etape_de_prod_ne_passe_une_porte_fermee(fichier: str) -> None:
    (job,) = _jobs_de_prod(fichier)
    porte, *suivantes = job["steps"]
    assert porte["id"] == "porte"
    assert "if" not in porte
    assert porte["env"]["PROD_ACTIVE"] == "${{ vars.PROD_ACTIVE }}"
    assert suivantes
    assert all(etape.get("if") == OUVERTE for etape in suivantes)


@pytest.mark.parametrize("fichier", PLANIFIES_DE_PROD)
@pytest.mark.parametrize(
    ("prod_active", "attendu"),
    [
        ("oui", "ouverte=oui"),
        ("", "ouverte=non"),
        ("non", "ouverte=non"),
        ("Oui", "ouverte=non"),
        ("oui ", "ouverte=non"),
    ],
)
def test_la_porte_de_la_prod_ne_s_ouvre_que_sur_oui(
    fichier: str, prod_active: str, attendu: str, tmp_path: Path
) -> None:
    (job,) = _jobs_de_prod(fichier)
    assert _ouvre_la_porte(job["steps"][0], "prod", prod_active, tmp_path / "sortie") == attendu


@pytest.mark.parametrize("fichier", ("departs.yml", "push-veille.yml", "budget-lectures.yml"))
def test_la_jambe_de_l_essai_passe_la_porte_sans_prod_active(fichier: str, tmp_path: Path) -> None:
    (job,) = _jobs_de_prod(fichier)
    assert "essai" in _environnements(job)
    assert _ouvre_la_porte(job["steps"][0], "essai", "", tmp_path / "sortie") == "ouverte=oui"
