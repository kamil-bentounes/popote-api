"""Le rapport de la semaine de l'assistant contre la base (migration 0563, plan des évaluations § 5.2, I14c).

Chaque test lit une semaine à lui, des siècles en avant : aucune purge ni aucun autre test n'y écrit, et
ce qu'il y pose part avec lui. Les tests qui ouvrent ou résolvent les alertes du rapport sont `serie` : ces
alertes valent pour toute l'instance, et le propriétaire est unique.
"""

import hashlib
import random
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN
from _fabrique import Fabrique

from popote_api.ia.llm_config import load_llm_config

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ops"))

import _semaine as semaine
import ia_rapport_hebdo as rapport
from ia_banque_mesure import BankMeasure

pytestmark = pytest.mark.integration

OWNER_GESTURE = {"POPOTE_ADMIN_DSN": DSN_ADMIN}
SMALL = "gemini_payant/gemini-3.5-flash-lite"
STRONG = "gemini_payant/gemini-4-hydrogen"
REPORT_ALERTS = ("cout_projete_hors_plafond", "fort_au_dela_de_sa_part", "retours_eleves")
OPEN_REPORT_ALERTS = (
    "select type, noeud from public.ia_alerte where type = any(%s) and resolue_le is null order by 1, 2"
)
SERIAL = pytest.mark.serie("les alertes du rapport et le propriétaire valent pour toute l'instance")

Admin = psycopg.Connection[tuple[object, ...]]


def node_name() -> str:
    return "essai_" + "".join(random.choices("abcdefghijklmnopqrstuvwxyz", k=12))  # un nom d'essai


@dataclass(frozen=True)
class Seeder:
    admin: Admin
    monday: date
    start: datetime
    end: datetime

    def at(self, hours: float) -> datetime:
        return self.start + timedelta(hours=hours)

    def after(self) -> datetime:
        """Le lundi qui suit, une heure après la fin de la semaine : elle est la dernière finie."""
        return self.end + timedelta(hours=1)

    def call(
        self,
        at: datetime,
        *,
        task: str,
        link: str | None,
        cost: int = 0,
        target: int = 0,
        mode: str = "normal",
        outcome: str = "ok",
        turn: UUID | None = None,
        person: UUID | None = None,
        node: str = "repondre",
    ) -> None:
        self.admin.execute(
            "insert into public.ia_appel (cree_le, person_id, graphe, noeud, tache, maillon_demande,"
            " maillon_servi, fournisseur, mode, cache, tentatives, jetons_entree, jetons_cache,"
            " jetons_sortie, jetons_reflexion, reserve_microusd, cout_microusd, cout_vise_microusd, duree_ms,"
            " issue, tour_id)"
            " values (%s, %s, 'fil', %s, %s, %s, %s, %s, %s, false, %s, 0, 0, 0, 0, %s, %s, %s, 10, %s, %s)",
            (
                at,
                person,
                node,
                task,
                link or SMALL,
                link,
                link and "gemini",
                mode,
                1 if link else 0,
                cost,
                cost,
                target,
                outcome,
                turn,
            ),
        )

    def step(
        self, at: datetime, turn: UUID, node: str, *, first_word: int | None = None, figures: int = 0
    ) -> None:
        self.admin.execute(
            "insert into public.ia_trace (tour_id, rang, cree_le, graphe, noeud, duree_ms, premier_mot_ms,"
            " chiffres_retires) values (%s, 1, %s, 'fil', %s, 10, %s, %s)",
            (turn, at, node, first_word, figures),
        )

    def answer(
        self, at: datetime, node: str, link: str, *, first_word: int, person: UUID | None = None
    ) -> UUID:
        """Un tour qui passe par `node` et y répond, servi par `link`."""
        turn = uuid4()
        task = "repondre_outils" if link == STRONG else "repondre_directe"
        self.call(at, task=task, link=link, cost=1000, target=3300, turn=turn, person=person, node=node)
        self.step(at, turn, node, first_word=first_word)
        return turn

    def feedback(self, at: datetime, person: UUID, node: str) -> None:
        self.admin.execute(
            "insert into public.ia_retour (fil_id, tour_id, person_id, noeud, cause, accord, cree_le,"
            " modifie_le) values (%s, %s, %s, %s, 'mauvais_chiffre', false, %s, %s)",
            (uuid4(), uuid4(), person, node, at, at),
        )


@pytest.fixture
def seeder(fabrique: Fabrique) -> Iterator[Seeder]:
    first = date(2200, 1, 1)
    monday = first + timedelta(days=(7 - first.weekday()) % 7, weeks=random.randrange(40_000))
    start, end = semaine.week_bounds(monday)
    yield Seeder(fabrique.admin, monday, start, end)
    for table in ("ia_appel", "ia_trace", "ia_retour"):
        fabrique.admin.execute(
            f"delete from public.{table} where cree_le >= %s and cree_le <= %s",  # noqa: S608 (nom écrit ici)
            (start - timedelta(days=1), end + timedelta(days=1)),
        )


@pytest.fixture
def report_alerts(fabrique: Fabrique) -> Iterator[None]:
    fabrique.admin.execute("delete from public.ia_alerte where type = any(%s)", (list(REPORT_ALERTS),))
    yield
    fabrique.admin.execute("delete from public.ia_alerte where type = any(%s)", (list(REPORT_ALERTS),))


@pytest.fixture
def owner(fabrique: Fabrique) -> Iterator[UUID]:
    """Un propriétaire abonné sur un appareil, le temps du test ; la désignation d'avant revient ensuite."""
    admin = fabrique.admin
    before = admin.execute("select person_id from private.proprietaire").fetchone()
    person = fabrique.personne(fabrique.foyer()).id
    session = fabrique.session(person)
    endpoint = f"https://push.example.test/send/{uuid4().hex}"
    admin.execute(
        "insert into public.push_subscription"
        " (person_id, session_id, endpoint, endpoint_sha256, p256dh, auth) values (%s, %s, %s, %s, %s, %s)",
        (person, session.id, endpoint, hashlib.sha256(endpoint.encode()).digest(), "B" * 87, "C" * 22),
    )
    admin.execute(
        "insert into private.proprietaire (person_id) values (%s)"
        " on conflict (singleton) do update set person_id = excluded.person_id",
        (person,),
    )
    yield person
    if before is None:
        admin.execute("delete from private.proprietaire")
    else:
        admin.execute("update private.proprietaire set person_id = %s", before)


def test_la_lecture_compte_la_semaine_et_rien_d_autre(seeder: Seeder, fabrique: Fabrique) -> None:
    calm = fabrique.personne(fabrique.foyer()).id
    spender = fabrique.personne(fabrique.foyer()).id
    node = node_name()
    for hours, first_word in ((1, 800), (2, 1000), (3, 3000)):
        seeder.answer(seeder.at(hours), node, SMALL, first_word=first_word, person=calm)
    strong_turn = seeder.answer(seeder.at(4), node, STRONG, first_word=2000, person=calm)
    seeder.call(
        seeder.at(4), task="repondre_outils", link=STRONG, cost=1000, target=3300, turn=strong_turn, node=node
    )
    seeder.call(
        seeder.at(5), task="aider", link=SMALL, cost=10_000_000, target=500, mode="reduced", person=spender
    )
    seeder.call(seeder.at(6), task="repondre_directe", link=None, mode="rest", outcome="indisponible")
    seeder.step(seeder.at(7), uuid4(), "verifier", figures=2)
    seeder.feedback(seeder.at(8), calm, node)
    seeder.call(seeder.start - timedelta(microseconds=1), task="aider", link=SMALL, cost=7)
    seeder.call(seeder.end, task="aider", link=SMALL, cost=7)

    with psycopg.connect(DSN_ADMIN) as connection:
        week = rapport.read_week(connection, seeder.monday, load_llm_config())

    assert week.tasks == (
        rapport.TaskCost("aider", calls=1, cost_microusd=10_000_000, target_microusd=500),
        rapport.TaskCost("repondre_directe", calls=3, cost_microusd=3000, target_microusd=9900),
        rapport.TaskCost("repondre_outils", calls=2, cost_microusd=2000, target_microusd=6600),
    )
    assert week.links == (
        rapport.LinkCost(SMALL, calls=4, cost_microusd=10_003_000),
        rapport.LinkCost(STRONG, calls=2, cost_microusd=2000),
    )
    assert (week.calls, week.reduced, week.rest) == (7, 1, 1)
    assert week.failures == (rapport.Failure("repondre_directe", "indisponible", calls=1),)
    assert week.withdrawn_figures == 2
    assert week.first_words == (
        rapport.FirstWord(SMALL, answers=3, p50_ms=1000, p95_ms=3000),
        rapport.FirstWord(STRONG, answers=1, p50_ms=2000, p95_ms=2000),
    )
    assert rapport.NodeFeedback(node, turns=4, feedback=1) in week.nodes
    assert (week.answers, week.strong_answers, week.strong_model) == (4, 1, "gemini-4-hydrogen")
    assert week.global_cap_microusd is not None
    assert week.households_over_cap == 1
    assert week.bank == BankMeasure(kept=0, corrected=0)


class TestLesAlertesDuRapport:
    pytestmark = SERIAL

    def test_chaque_noeud_a_la_sienne_et_la_semaine_suivante_resout_les_autres(
        self, fabrique: Fabrique, report_alerts: None
    ) -> None:
        del report_alerts
        first, second = node_name(), node_name()
        raised = "select ouverte, objet from private.ia_alertes_de_la_semaine(%s, %s, %s) order by 1, 2"
        opened = fabrique.admin.execute(raised, (True, False, [first, second, first])).fetchall()
        assert opened == sorted(
            [("cout_projete_hors_plafond", None), ("retours_eleves", first), ("retours_eleves", second)],
            key=lambda row: (row[0], row[1] or ""),
        )
        assert fabrique.admin.execute(raised, (True, False, [first])).fetchall() == []
        still_open = fabrique.admin.execute(
            OPEN_REPORT_ALERTS,
            (list(REPORT_ALERTS),),
        ).fetchall()
        assert still_open == [("cout_projete_hors_plafond", None), ("retours_eleves", first)]

    @pytest.mark.parametrize(
        ("kind", "node"),
        [("retours_eleves", None), ("fort_au_dela_de_sa_part", "repondre"), ("solde_bas", "repondre")],
        ids=["noeud-manquant", "noeud-de-trop", "noeud-sur-une-alerte-du-solde"],
    )
    def test_seule_l_alerte_d_un_noeud_porte_un_noeud(
        self, fabrique: Fabrique, report_alerts: None, kind: str, node: str | None
    ) -> None:
        del report_alerts
        with pytest.raises(psycopg.errors.CheckViolation), fabrique.admin.transaction():
            fabrique.admin.execute(
                "insert into public.ia_alerte (type, noeud, depuis) values (%s, %s, now())", (kind, node)
            )

    def test_appliquer_ecrit_le_rapport_ouvre_les_alertes_et_previent_le_proprietaire(
        self, seeder: Seeder, fabrique: Fabrique, owner: UUID, report_alerts: None, tmp_path: Path
    ) -> None:
        del report_alerts
        node = node_name()
        person = fabrique.personne(fabrique.foyer()).id
        for hours in range(10):
            seeder.answer(seeder.at(hours), node, STRONG, first_word=900, person=person)
        seeder.feedback(seeder.at(11), person, node)
        seeder.call(seeder.at(12), task="aider", link=SMALL, cost=10_000_000, target=500, person=person)
        argv = ["--semaine", seeder.monday.isoformat(), "--applique", "--report-dir", str(tmp_path)]

        said: list[str] = []
        assert rapport.main(argv, environ=OWNER_GESTURE, say=said.append, now=seeder.after) == 0
        assert rapport.main(argv, environ=OWNER_GESTURE, say=said.append, now=seeder.after) == 0

        written = (tmp_path / f"ia-semaine-{seeder.monday.isoformat()}.md").read_text(encoding="utf-8")
        assert written.startswith(f"# L'assistant, semaine du {seeder.monday:%d/%m/%Y}")
        assert str(person) not in written and str(owner) not in written
        assert [path.name for path in tmp_path.iterdir()] == [f"ia-semaine-{seeder.monday.isoformat()}.md"]
        opened = fabrique.admin.execute(
            OPEN_REPORT_ALERTS,
            (list(REPORT_ALERTS),),
        ).fetchall()
        assert opened == [
            ("cout_projete_hors_plafond", None),
            ("fort_au_dela_de_sa_part", None),
            ("retours_eleves", node),
        ]
        queued = fabrique.admin.execute(
            "select person_id, dedupe_key from public.push_outbox"
            " where kind = 'ai_weekly_report' and person_id = %s",
            (owner,),
        ).fetchall()
        assert queued == [(owner, f"ia-rapport:{seeder.monday.isoformat()}")]
        assert any("1 appareil" in line for line in said)

    def test_a_blanc_rien_n_est_ecrit(
        self, seeder: Seeder, fabrique: Fabrique, owner: UUID, report_alerts: None, tmp_path: Path
    ) -> None:
        del report_alerts
        node = node_name()
        person = fabrique.personne(fabrique.foyer()).id
        for hours in range(10):
            seeder.answer(seeder.at(hours), node, STRONG, first_word=900, person=person)
        seeder.feedback(seeder.at(11), person, node)

        said: list[str] = []
        assert (
            rapport.main(["--semaine", seeder.monday.isoformat()], environ=OWNER_GESTURE, say=said.append)
            == 0
        )

        assert any(line.startswith("# L'assistant, semaine du") for line in said)
        assert any("À blanc" in line for line in said)
        assert fabrique.admin.execute(
            "select count(*) from public.ia_alerte where type = any(%s)", (list(REPORT_ALERTS),)
        ).fetchone() == (0,)
        # Le type du rapport seul : une alerte ouverte ailleurs entre-temps prévient aussi le propriétaire.
        assert fabrique.admin.execute(
            "select count(*) from public.push_outbox where person_id = %s and kind = 'ai_weekly_report'",
            (owner,),
        ).fetchone() == (0,)

    def test_sans_proprietaire_le_rapport_s_ecrit_sans_notification(
        self, seeder: Seeder, fabrique: Fabrique, report_alerts: None, tmp_path: Path
    ) -> None:
        del report_alerts
        before = fabrique.admin.execute("select person_id from private.proprietaire").fetchone()
        fabrique.admin.execute("delete from private.proprietaire")
        try:
            said: list[str] = []
            argv = ["--semaine", seeder.monday.isoformat(), "--applique", "--report-dir", str(tmp_path)]
            assert rapport.main(argv, environ=OWNER_GESTURE, say=said.append, now=seeder.after) == 0
        finally:
            if before is not None:
                fabrique.admin.execute("insert into private.proprietaire (person_id) values (%s)", before)
        assert (tmp_path / f"ia-semaine-{seeder.monday.isoformat()}.md").exists()
        assert any("aucun propriétaire" in line for line in said)
