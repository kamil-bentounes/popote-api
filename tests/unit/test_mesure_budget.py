"""Les garde-fous de `ops/mesure_budget.py` : la prod et tout projet hors liste blanche sont refusés avant
toute connexion ; le centile est celui du rang le plus proche."""

import sys
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_budget

PROD = "postgresql://postgres.mjlxfffdirlqmmjzhorg:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres"
INCONNU = "postgresql://postgres.abcdefghijklmnopqrst:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres"


def interdit_de_se_connecter(*_: object, **__: object) -> None:
    raise AssertionError("le garde-fou aurait dû refuser avant toute connexion")


@pytest.mark.parametrize("dsn", [PROD, INCONNU, "-h evil", "mysql://127.0.0.1/x"])
def test_une_cible_hors_de_l_essai_est_refusee_avant_toute_connexion(
    dsn: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MESURE_BUDGET_DSN", dsn)
    monkeypatch.setenv("ESSAI_REF", "zyxwvutsrqponmlkjihg")
    monkeypatch.setattr(mesure_budget.psycopg, "connect", interdit_de_se_connecter)

    assert mesure_budget.main() == 2
    sortie = capsys.readouterr()
    assert "x@" not in sortie.out + sortie.err


def test_le_centile_est_celui_du_rang_le_plus_proche() -> None:
    resultat = mesure_budget.Resultat(
        foyer=uuid4(),
        volume=mesure_budget.Volume(operations=0, mois=0, charges=0, lectures=0, a_ranger=0),
        etat={},
        durees_ms=tuple(float(n) for n in range(100, 0, -1)),
        plan_le_plus_lent="",
    )

    assert (resultat.centile(50), resultat.centile(95), resultat.centile(99)) == (50.0, 95.0, 99.0)
