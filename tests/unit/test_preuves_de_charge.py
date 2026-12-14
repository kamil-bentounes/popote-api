"""Les preuves de charge de l'essai (`ops/_charge.py`, `ops/preuve_aujourdhui.py`, `ops/preuve_budget.py`).

Les garde-fous avant toute connexion, k6 nourri sans qu'aucun jeton ne paraisse, et les verdicts.
"""

import json
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import _charge
import preuve_aujourdhui
import preuve_budget

PROD = "postgresql://postgres.mjlxfffdirlqmmjzhorg:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres"
INCONNU = "postgresql://postgres.abcdefghijklmnopqrst:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres"
JETON = "jeton-secret-de-session"


def interdit_de_se_connecter(*_: object, **__: object) -> None:
    raise AssertionError("le garde-fou aurait dû refuser avant toute connexion")


def k6_factice(
    returncode: int = 0, metrics: dict[str, Any] | None = None
) -> tuple[Callable[..., subprocess.CompletedProcess[str]], list[dict[str, Any]]]:
    """Un k6 qui garde ce qu'il a reçu (sa commande, ses entrées et leurs droits) et écrit son bilan."""
    vus: list[dict[str, Any]] = []

    def lance(commande: Sequence[str], **_: object) -> subprocess.CompletedProcess[str]:
        entrees = Path(next(a for a in commande if a.startswith("ENTREES=")).removeprefix("ENTREES="))
        bilan = Path(commande[commande.index("--summary-export") + 1])
        vus.append(
            {
                "commande": list(commande),
                "entrees": entrees,
                "droits": stat.S_IMODE(entrees.stat().st_mode),
                "contenu": json.loads(entrees.read_text()),
            }
        )
        bilan.write_text(json.dumps({"metrics": metrics or {}}))
        return subprocess.CompletedProcess(commande, returncode)

    return lance, vus


@pytest.mark.parametrize("main", [preuve_aujourdhui.main, preuve_budget.main])
@pytest.mark.parametrize("dsn", ["", PROD, INCONNU])
def test_une_base_hors_de_l_essai_est_refusee_avant_toute_connexion(
    main: Callable[..., int], dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_charge.psycopg, "connect", interdit_de_se_connecter)
    dit: list[str] = []

    assert main([], {"ESSAI_DSN": dsn}, dit.append) == 2
    assert dit and dit[-1].startswith("REFUS")
    assert "x@" not in "".join(dit)


def test_sans_k6_la_preuve_est_refusee() -> None:
    def absent(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("k6")

    with pytest.raises(_charge.Refusal, match="k6"):
        _charge.run_k6("lectures.js", {}, run=absent)


def test_les_jetons_passent_par_un_fichier_prive_efface_apres_et_jamais_par_la_commande() -> None:
    lance, vus = k6_factice()

    _charge.run_k6("lectures.js", {"tokens": [JETON]}, run=lance)

    (vu,) = vus
    assert vu["contenu"] == {"tokens": [JETON]}
    assert vu["droits"] == 0o600
    assert not vu["entrees"].exists()
    assert JETON not in " ".join(vu["commande"])
    # k6 envoie sinon des statistiques d'usage à son éditeur.
    assert "--no-usage-report" in vu["commande"]


def test_des_seuils_franchis_sont_un_echec_et_un_k6_qui_plante_un_refus() -> None:
    franchis, _ = k6_factice(returncode=_charge.THRESHOLDS_CROSSED)
    assert not _charge.run_k6("lectures.js", {}, run=franchis).passed

    plante, _ = k6_factice(returncode=107)
    with pytest.raises(_charge.Refusal, match="107"):
        _charge.run_k6("lectures.js", {}, run=plante)


def test_la_lecture_donne_sa_cible_a_k6_et_dit_le_p95_sans_aucun_jeton() -> None:
    lance, vus = k6_factice(
        metrics={
            "http_req_duration": {"p(95)": 212.4},
            "http_reqs": {"count": 1003},
            "checks": {"passes": 1003, "fails": 0, "value": 1},
        }
    )
    personnes = [_charge.Person(uuid4(), f"{JETON}-{rang}") for rang in range(3)]
    dit: list[str] = []

    assert _charge.read_load(_charge.LOCAL, personnes, "/api/v1/me/today", dit.append, run=lance)

    (vu,) = vus
    assert vu["contenu"]["p95_ms"] == _charge.READ_P95_TARGET_MS
    assert vu["contenu"]["path"] == "/api/v1/me/today"
    assert vu["contenu"]["tokens"] == [personne.token for personne in personnes]
    assert dit == ["   /api/v1/me/today : 1003 lectures, p95 212 ms (cible 300 ms), 0 refus : tenu."]


def test_le_debit_de_lecture_reste_sous_la_limite_par_adresse() -> None:
    lectures_par_minute = preuve_aujourdhui.HOUSEHOLDS * 2 * 60 / _charge.READ_PAUSE_S
    assert lectures_par_minute < 600  # `LECTURE_PAR_ADRESSE` de `security/debit.py`


def test_chaque_mange_vise_un_repas_libre_des_sept_derniers_jours() -> None:
    aujourd_hui = date(2026, 12, 14)
    personnes = [_charge.Person(uuid4(), f"{JETON}-sam"), _charge.Person(uuid4(), f"{JETON}-lea")]

    appuis = preuve_aujourdhui.taps(personnes, aujourd_hui)

    assert len(appuis) == preuve_aujourdhui.TAPS
    repas = {(appui["token"], appui["body"]["day"], appui["body"]["meal"]) for appui in appuis}
    assert len(repas) == len(appuis)
    jours = {date.fromisoformat(appui["body"]["day"]) for appui in appuis}
    assert jours <= {aujourd_hui - timedelta(days=ecart) for ecart in range(1, 8)}
    assert {appui["body"]["meal"] for appui in appuis} == {"lunch", "dinner"}
    assert len({appui["key"] for appui in appuis}) == len({appui["body"]["id"] for appui in appuis}) == 25
    assert all(appui["body"]["items"] == [preuve_aujourdhui.STOCK_DISH] for appui in appuis)


@pytest.mark.parametrize(
    ("manges", "refuses", "saisies", "restantes", "ecart"),
    [
        (10, 15, 10, 0, None),
        (11, 14, 11, 0, "11 « Mangé » acceptés pour 10 parts"),
        (9, 15, 9, 1, "9 « Mangé » acceptés pour 10 parts"),
        (10, 14, 10, 0, "14 refus `part_plus_disponible` au lieu de 15"),
        (10, 15, 11, 0, "la base garde 11 saisies et 0 part au frigo"),
        (10, 15, 10, 1, "la base garde 10 saisies et 1 part au frigo"),
    ],
)
def test_les_parts_ne_se_mangent_qu_une_fois(
    manges: int, refuses: int, saisies: int, restantes: int, ecart: str | None
) -> None:
    assert preuve_aujourdhui.portions_discrepancy(manges, refuses, saisies, restantes) == ecart
