"""Les garde-fous de `ops/mesure_jour.py` : la prod et tout projet hors liste blanche sont refusés avant
toute connexion."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_jour

PROD = "postgresql://postgres.mjlxfffdirlqmmjzhorg:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres"
INCONNU = "postgresql://postgres.abcdefghijklmnopqrst:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres"


def interdit_de_se_connecter(*_: object, **__: object) -> None:
    raise AssertionError("le garde-fou aurait dû refuser avant toute connexion")


@pytest.mark.parametrize("dsn", [PROD, INCONNU, "-h evil", "mysql://127.0.0.1/x"])
def test_une_cible_hors_de_l_essai_est_refusee_avant_toute_connexion(
    dsn: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MESURE_JOUR_DSN", dsn)
    monkeypatch.setenv("ESSAI_REF", "zyxwvutsrqponmlkjihg")
    monkeypatch.setattr(mesure_jour.psycopg, "connect", interdit_de_se_connecter)

    assert mesure_jour.main() == 2
    sortie = capsys.readouterr()
    assert "x@" not in sortie.out + sortie.err
