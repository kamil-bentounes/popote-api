"""Les preuves de charge de l'essai (`ops/_charge.py` et `ops/preuve_*.py`).

Les garde-fous avant toute connexion, k6 nourri sans qu'aucun jeton ne paraisse, et les verdicts.
"""

import json
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import _charge
import preuve_aujourdhui
import preuve_budget
import preuve_courses_sous_charge
import preuve_cuisine
import preuve_recettes
import preuve_semaine_frigo

from popote_api.security.debit import ECRITURE, ECRITURE_PAR_ADRESSE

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


@pytest.mark.parametrize(
    "main",
    [
        preuve_aujourdhui.main,
        preuve_budget.main,
        preuve_semaine_frigo.main,
        preuve_courses_sous_charge.main,
        preuve_cuisine.main,
        preuve_recettes.main,
    ],
)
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
    assert vu["contenu"]["revalidate"] is False


def test_chaque_lecteur_peut_lire_son_propre_chemin_sous_un_seul_nom() -> None:
    lance, vus = k6_factice()
    personnes = [_charge.Person(uuid4(), f"{JETON}-{rang}") for rang in range(2)]
    chemins = [f"/api/v1/cooking-sessions/{uuid4()}/kitchen" for _ in personnes]

    _charge.read_load(_charge.LOCAL, personnes, "…/kitchen", [].append, paths=chemins, run=lance)
    _charge.read_load(_charge.LOCAL, personnes, "/api/v1/me/week", [].append, run=lance)

    assert (vus[0]["contenu"]["path"], vus[0]["contenu"]["paths"]) == ("…/kitchen", chemins)
    assert vus[1]["contenu"]["paths"] == ["/api/v1/me/week"] * 2
    with pytest.raises(ValueError, match="un chemin par personne"):
        _charge.read_load(_charge.LOCAL, personnes, "…/kitchen", [].append, paths=chemins[:1], run=lance)


def test_la_relecture_renvoie_l_etag_et_dit_la_part_de_304() -> None:
    lance, vus = k6_factice(
        returncode=_charge.THRESHOLDS_CROSSED,
        metrics={
            "http_req_duration": {"p(95)": 95.0},
            "http_reqs": {"count": 1000},
            "revalidees": {"passes": 420, "fails": 580, "value": 0.42},
            "checks": {"passes": 1000, "fails": 0, "value": 1},
        },
    )
    dit: list[str] = []

    tenu = _charge.read_load(
        _charge.LOCAL,
        [_charge.Person(uuid4(), JETON)],
        "/api/v1/me/week",
        dit.append,
        revalidate=True,
        run=lance,
    )

    assert not tenu
    assert vus[0]["contenu"]["revalidate"] is True
    assert dit == [
        "   /api/v1/me/week : 1000 lectures, 42% en 304, p95 95 ms (cible 300 ms), 0 refus : DÉPASSÉ."
    ]


def test_une_course_donne_ses_ecritures_a_k6_sans_jeton_dans_la_commande_et_rend_ses_comptes() -> None:
    lance, vus = k6_factice(metrics={"passes": {"count": 1}, "reprises": {"count": 2}})
    ecriture = _charge.Write("PUT", "/api/v1/x", JETON, {"taken": []}, key="cle", if_match='"v3"')
    passe, refuse = _charge.Outcome("passes", 200), _charge.Outcome("refuses", 409, "code", ("deja",))

    course = _charge.race(_charge.LOCAL, [ecriture], [passe, refuse], run=lance)

    (vu,) = vus
    assert vu["contenu"]["writes"] == [
        {
            "method": "PUT",
            "path": "/api/v1/x",
            "token": JETON,
            "body": {"taken": []},
            "key": "cle",
            "if_match": '"v3"',
        }
    ]
    assert vu["contenu"]["outcomes"][1] == {
        "name": "refuses",
        "status": 409,
        "field": "code",
        "values": ["deja"],
    }
    assert JETON not in " ".join(vu["commande"]) and JETON not in repr(ecriture)
    assert course == _charge.Race(counts={"passes": 1, "refuses": 0}, retries=2, unexpected=False)


def test_une_reponse_que_la_course_n_attendait_pas_est_dite() -> None:
    lance, _ = k6_factice(returncode=_charge.THRESHOLDS_CROSSED)

    assert _charge.race(_charge.LOCAL, [], [_charge.Outcome("passes", 200)], run=lance).unexpected


def test_le_debit_de_lecture_reste_sous_la_limite_par_adresse() -> None:
    lectures_par_minute = preuve_aujourdhui.HOUSEHOLDS * 2 * 60 / _charge.READ_PAUSE_S
    assert lectures_par_minute < 600  # `LECTURE_PAR_ADRESSE` de `security/debit.py`


@pytest.mark.parametrize(
    ("ecritures", "personnes"),
    [
        (preuve_aujourdhui.TAPS, 2),
        (preuve_semaine_frigo.DISCARDS, 2),
        (preuve_courses_sous_charge.PRESSES, 2),
        # Chaque utilisateur virtuel appuie au plus une fois sur chaque étape de son cuisinier.
        (preuve_cuisine.PRESSERS * preuve_cuisine.STEPS_PER_COOK, preuve_cuisine.RACE_COOKS),
    ],
)
def test_une_course_reste_sous_les_limites_d_ecriture(ecritures: int, personnes: int) -> None:
    # Au-delà, le débit refuserait des écritures (`429`) que la course compterait comme inattendues.
    assert ecritures <= ECRITURE_PAR_ADRESSE.quota
    assert -(-ecritures // personnes) <= ECRITURE.quota


def test_chaque_mange_vise_un_repas_libre_des_sept_derniers_jours() -> None:
    aujourd_hui = date(2026, 12, 14)
    personnes = [_charge.Person(uuid4(), f"{JETON}-sam"), _charge.Person(uuid4(), f"{JETON}-lea")]

    appuis = preuve_aujourdhui.taps(personnes, aujourd_hui)

    assert len(appuis) == preuve_aujourdhui.TAPS
    repas = {(appui.token, appui.body["day"], appui.body["meal"]) for appui in appuis}
    assert len(repas) == len(appuis)
    jours = {date.fromisoformat(str(appui.body["day"])) for appui in appuis}
    assert jours <= {aujourd_hui - timedelta(days=ecart) for ecart in range(1, 8)}
    assert {appui.body["meal"] for appui in appuis} == {"lunch", "dinner"}
    assert len({appui.key for appui in appuis}) == len({appui.body["id"] for appui in appuis}) == 25
    assert all(appui.body["items"] == [preuve_aujourdhui.STOCK_DISH] for appui in appuis)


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


@pytest.mark.parametrize(
    ("jetes", "refuses", "en_base", "gestes", "ecart"),
    [
        (10, 15, 10, 10, None),
        (11, 14, 10, 10, "11 « Jeter » acceptés pour 10 parts"),
        (10, 14, 10, 10, "14 refus au lieu de 15"),
        (10, 15, 9, 10, "la base garde 9 parts jetées et 10 gestes « Jeter » pour 10 parts"),
        (10, 15, 10, 11, "la base garde 10 parts jetées et 11 gestes « Jeter » pour 10 parts"),
    ],
)
def test_chaque_part_ne_se_jette_qu_une_fois(
    jetes: int, refuses: int, en_base: int, gestes: int, ecart: str | None
) -> None:
    assert preuve_semaine_frigo.discard_discrepancy(jetes, refuses, en_base, gestes) == ecart


@pytest.mark.parametrize(
    ("coches", "deja", "au_placard", "ecart"),
    [
        (1, 24, 1, None),
        (2, 23, 1, "2 cochages et 23 « déjà fait » pour 25 appuis sur la même ligne"),
        (0, 24, 0, "0 cochages et 24 « déjà fait » pour 25 appuis sur la même ligne"),
        (1, 24, 2, "la ligne a mis 2 articles au placard"),
    ],
)
def test_une_ligne_ne_se_coche_qu_une_fois(
    coches: int, deja: int, au_placard: int, ecart: str | None
) -> None:
    assert preuve_courses_sous_charge.check_discrepancy(coches, deja, au_placard) == ecart


RANGEE = preuve_courses_sous_charge.Storage(
    storages=1, portions=4, portions_listed=4, debits=3, debited_foods=3, state="stored"
)


@pytest.mark.parametrize(
    ("ranges", "deja", "changement", "ecart"),
    [
        (1, 24, {}, None),
        (2, 23, {}, "2 rangements et 23 « déjà rangée » pour 25 « Tout ranger »"),
        (0, 24, {}, "0 rangements et 24 « déjà rangée » pour 25 « Tout ranger »"),
        (1, 24, {"storages": 0, "state": "ready"}, "0 rangements, et la session est `ready`"),
        (1, 24, {"state": "cooking"}, "1 rangements, et la session est `cooking`"),
        (1, 24, {"portions": 8}, "8 barquettes en base pour 4 rendues"),
        (1, 24, {"portions": 0, "portions_listed": 0}, "0 barquettes en base pour 0 rendues"),
        (1, 24, {"debits": 6}, "6 retraits du placard pour 3 aliments"),
        (1, 24, {"debits": 0, "debited_foods": 0}, "0 retraits du placard pour 0 aliments"),
    ],
)
def test_une_session_ne_se_range_qu_une_fois(
    ranges: int, deja: int, changement: dict[str, Any], ecart: str | None
) -> None:
    rangee = preuve_courses_sous_charge.Storage(**{**asdict(RANGEE), **changement})
    assert preuve_courses_sous_charge.storage_discrepancy(ranges, deja, rangee) == ecart


@pytest.mark.parametrize(
    ("faits", "changement", "ecart"),
    [
        (12, {}, None),
        (13, {}, "13 « Fait » acceptés pour 12 étapes"),
        (11, {"steps_done": 11, "gestures": 11}, "11 « Fait » acceptés pour 12 étapes"),
        (12, {"steps_done": 11}, "la base garde 11 étapes faites et 12 gestes « Fait » pour 12 étapes"),
        (12, {"gestures": 13}, "la base garde 12 étapes faites et 13 gestes « Fait » pour 12 étapes"),
        (12, {"state": "cooking"}, "après la dernière étape, la session est `cooking`"),
    ],
)
def test_chaque_etape_ne_se_fait_qu_une_fois(
    faits: int, changement: dict[str, Any], ecart: str | None
) -> None:
    cuite = preuve_cuisine.Cooked(steps_done=12, gestures=12, state="to_store")
    assert (
        preuve_cuisine.done_discrepancy(faits, preuve_cuisine.Cooked(**{**asdict(cuite), **changement}))
        == ecart
    )


def test_les_plans_donnent_leurs_sessions_a_k6_et_la_sante_seulement_si_on_la_mesure() -> None:
    lance, vus = k6_factice()
    cuisines = [(uuid4(), _charge.Person(uuid4(), JETON))]

    preuve_cuisine.plan_load(_charge.LOCAL, cuisines, start=True, run=lance)
    preuve_cuisine.plan_load(_charge.LOCAL, cuisines, start=False, health=True, run=lance)

    lancees, calculees = (vu["contenu"] for vu in vus)
    assert lancees["sessions"] == [{"id": str(cuisines[0][0]), "token": JETON}]
    assert (lancees["start"], lancees["health"]) == (True, None)
    assert calculees["start"] is False
    assert calculees["health"]["p95_ms"] == preuve_cuisine.HEALTH_P95_TARGET_MS
    assert all(JETON not in " ".join(vu["commande"]) for vu in vus)
