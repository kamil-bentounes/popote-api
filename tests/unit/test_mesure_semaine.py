"""Les garde-fous de `ops/mesure_semaine.py` : la prod et tout projet hors liste blanche sont refusés avant
toute connexion ; le centile est celui du rang le plus proche."""

import sys
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import mesure_semaine

PROD = "postgresql://postgres.mjlxfffdirlqmmjzhorg:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres"
INCONNU = "postgresql://postgres.abcdefghijklmnopqrst:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres"


def interdit_de_se_connecter(*_: object, **__: object) -> None:
    raise AssertionError("le garde-fou aurait dû refuser avant toute connexion")


@pytest.mark.parametrize("dsn", [PROD, INCONNU, "-h evil", "mysql://127.0.0.1/x"])
def test_une_cible_hors_de_l_essai_est_refusee_avant_toute_connexion(
    dsn: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MESURE_SEMAINE_DSN", dsn)
    monkeypatch.setenv("ESSAI_REF", "zyxwvutsrqponmlkjihg")
    monkeypatch.setattr(mesure_semaine.psycopg, "connect", interdit_de_se_connecter)

    assert mesure_semaine.main() == 2
    sortie = capsys.readouterr()
    assert "x@" not in sortie.out + sortie.err


def test_le_centile_est_celui_du_rang_le_plus_proche() -> None:
    resultat = mesure_semaine.Result(
        household=uuid4(),
        volume=mesure_semaine.Volume(slots=0, extras=0, portions=0, live_portions=0, entries=0),
        week={},
        durations_ms=tuple(float(n) for n in range(100, 0, -1)),
        slowest_plan="",
    )

    assert (resultat.percentile(50), resultat.percentile(95), resultat.percentile(99)) == (50.0, 95.0, 99.0)
