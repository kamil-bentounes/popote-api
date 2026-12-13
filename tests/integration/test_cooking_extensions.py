"""Allonger une cuisson et le pouce de la fin (spec § 11.6, § 4.5 ; critère 30 ; S12c).

« + 5 min » sur le minuteur d'une étape est une rallonge, ramenée aux parts écrites. Quand le foyer a
rallongé la même cuisson à ses trois dernières sessions où elle a été faite, la carte de fin propose de
l'allonger de la plus petite de ces rallonges ; rien ne change sans « Oui », et un « Non » attend trois
nouvelles sessions. Une cuisson ne raccourcit jamais toute seule, et la sortir en retard ne l'allonge pas. Le
pouce levé dit « On aime », baissé « Plus jamais » ou « pas tout de suite », qui n'écrit rien. En SQL, puis
de bout en bout.
Données inventées ; un foyer neuf par cas.
"""

import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import add_to_menu, ready_session, start_cooking, wait_until_blocked
from test_kitchen_cards import STARTED_AT
from test_learned_durations import (
    BAKE,
    CHOP,
    SEASON,
    SIMMER,
    household_recipe,
    overlay,
    plan_step,
    plan_step_id,
)
from test_plan_current_http import add_cook, pose
from test_skip_and_pause import post
from test_step_done import call, done
from test_timer_gestures import custom, gesture

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

DECIDE = "select public.cuisiner_decide_d_une_duree(%s, %s, %s, %s)"
THUMB = "select public.cuisiner_donne_un_pouce(%s, %s, %s, %s)"
BAKE_MIN = 20


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


class Kitchen:
    """Un foyer qui refait la même recette, une session par jour : hacher, mijoter, 20 min au four,
    assaisonner."""

    def __init__(self, fabrique: Fabrique) -> None:
        self.fabrique = fabrique
        self.household, self.member, self.recipe, self.steps = household_recipe(fabrique)
        self.days = 0
        self.last: UUID | None = None

    def start(self, *, servings: int = 2) -> tuple[UUID, datetime]:
        """Une session lancée, sur son plan, jusqu'au minuteur du four : la précédente a été rangée."""
        if self.last is not None:
            self.fabrique.admin.execute(
                "update public.cook_session set state = 'stored' where id = %s", (self.last,)
            )
        self.days += 1
        started_at = STARTED_AT + timedelta(days=self.days)
        session = ready_session(self.fabrique, self.household)
        add_to_menu(self.fabrique, session, self.recipe, servings=servings, position=0)
        add_cook(self.fabrique, session, 1, person_id=self.member, display_name=None)
        self.fabrique.admin.execute(
            "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
            " values (%s, 'four', 2, true)",
            (session,),
        )
        pose(self.fabrique, session)
        start_cooking(self.fabrique, session, started_at)
        for rank, nature, cook, appliance in (
            (CHOP, "hands", 1, None),
            (SIMMER, "watch", 1, None),
            (BAKE, "alone", None, "four"),
            (SEASON, "hands", 1, None),
        ):
            plan_step(
                self.fabrique,
                session,
                self.recipe,
                plan_step_id(self.recipe, rank),
                rank,
                nature,
                cook,
                appliance=appliance,
            )
        self.done(session, CHOP, started_at + timedelta(minutes=10))
        self.done(session, SIMMER, started_at + timedelta(minutes=19))
        self.last = session
        return session, started_at

    def done(self, session: UUID, rank: int, at: datetime) -> dict[str, Any]:
        result = done(self.fabrique, self.member, session, plan_step_id(self.recipe, rank), now=at)
        assert result["status"] == "ok", result
        return result

    def oven(self, session: UUID) -> tuple[UUID, datetime]:
        row = self.fabrique.admin.execute(
            "select id, ends_at from public.cook_timer where session_id = %s and step_id = %s",
            (session, plan_step_id(self.recipe, BAKE)),
        ).fetchone()
        assert row is not None
        return row[0], row[1]

    def gesture(self, session: UUID, kind: str, at: datetime) -> dict[str, Any]:
        result = gesture(self.fabrique, self.member, session, kind, self.oven(session)[0], now=at)
        assert result["status"] == "ok", result
        return result

    def cook(
        self, *, presses: int = 1, servings: int = 2, out_after_min: float | None = None
    ) -> dict[str, Any]:
        """Une session entière : `presses` fois « + 5 min » au four, « Sorti » quand il sonne (ou
        `out_after_min` après qu'il a démarré), puis « Assaisonner », la dernière étape. Rend le bilan."""
        session, started_at = self.start(servings=servings)
        for _ in range(presses):
            self.gesture(session, "plus5", started_at + timedelta(minutes=25))
        out_at = (
            self.oven(session)[1]
            if out_after_min is None
            else started_at + timedelta(minutes=19 + out_after_min)
        )
        self.gesture(session, "out", out_at)
        result = self.done(session, SEASON, out_at + timedelta(minutes=5))
        finished: dict[str, Any] = result["finished"]
        return finished

    def decide(self, accept: bool, *, session: UUID | None = None, rank: int = BAKE) -> dict[str, Any]:
        result: dict[str, Any] = call(
            self.fabrique.admin,
            self.member,
            DECIDE,
            session or self.last,
            self.recipe,
            rank,
            accept,
            now=self.ended_at() + timedelta(hours=1),
        )
        return result

    def ended_at(self) -> datetime:
        row = self.fabrique.admin.execute(
            "select ended_at from public.cook_session where id = %s", (self.last,)
        ).fetchone()
        assert row is not None and row[0] is not None
        ended_at: datetime = row[0]
        return ended_at

    def bake(self) -> tuple[int, str, int | None] | None:
        """La durée du foyer pour la cuisson au four, si elle en a une."""
        return overlay(self.fabrique, self.household).get(self.steps[BAKE])

    def proposal(self, new_minutes: int) -> list[dict[str, Any]]:
        return [{"recipe_id": str(self.recipe), "step_rank": BAKE, "new_minutes": new_minutes}]

    def extensions(self, session: UUID) -> list[tuple[UUID, Any]]:
        return self.fabrique.admin.execute(
            "select recipe_step_id, minutes from public.cook_extension where session_id = %s", (session,)
        ).fetchall()


@pytest.fixture
def kitchen(fabrique: Fabrique) -> Kitchen:
    return Kitchen(fabrique)


# ── La rallonge ──────────────────────────────────────────────────────────────


class TestTheExtension:
    def test_each_five_more_minutes_on_a_step_timer_is_an_extension(self, kitchen: Kitchen) -> None:
        session, started_at = kitchen.start()

        kitchen.gesture(session, "plus5", started_at + timedelta(minutes=25))
        kitchen.gesture(session, "plus5", started_at + timedelta(minutes=27))

        assert kitchen.extensions(session) == [(kitchen.steps[BAKE], 10)]

    def test_it_is_brought_back_to_the_written_servings(self, kitchen: Kitchen) -> None:
        # Au four, une cuisson qui suit la quantité : pour quatre, le double des deux parts écrites.
        kitchen.fabrique.admin.execute(
            "update public.recipe_step set scale_rule = 'linear' where id = %s", (kitchen.steps[BAKE],)
        )
        session, started_at = kitchen.start(servings=4)

        kitchen.gesture(session, "plus5", started_at + timedelta(minutes=25))

        assert kitchen.extensions(session) == [(kitchen.steps[BAKE], 2.5)]

    def test_a_timer_of_its_own_is_no_extension(self, kitchen: Kitchen) -> None:
        session, started_at = kitchen.start()
        timer = uuid4()
        assert custom(kitchen.fabrique, kitchen.member, session, timer_id=timer)["status"] == "ok"

        result = gesture(
            kitchen.fabrique, kitchen.member, session, "plus5", timer, now=started_at + timedelta(minutes=25)
        )

        assert result["outcome"] == "applied"
        assert kitchen.extensions(session) == []

    def test_a_merged_step_is_no_one_step_of_a_recipe(self, kitchen: Kitchen) -> None:
        # Deux étapes écrites fusionnées dans le plan : la rallonge n'est à aucune des deux.
        session, started_at = kitchen.start()
        kitchen.fabrique.admin.execute(
            "update public.cook_step_state set origin_step_ids = array[%s, %s]"
            " where session_id = %s and step_id = %s",
            (
                plan_step_id(kitchen.recipe, BAKE),
                plan_step_id(kitchen.recipe, SEASON),
                session,
                plan_step_id(kitchen.recipe, BAKE),
            ),
        )

        kitchen.gesture(session, "plus5", started_at + timedelta(minutes=25))

        assert kitchen.extensions(session) == []


# ── La proposition ───────────────────────────────────────────────────────────


class TestTheProposal:
    def test_three_sessions_in_a_row_propose_the_longer_bake_and_nothing_changes_without_yes(
        self, kitchen: Kitchen
    ) -> None:
        """Critère 30 : rallongée de 5 min à trois sessions de suite, la cuisson est proposée à 25 min ; deux
        sessions n'y suffisent pas, et la durée du foyer ne change pas d'elle-même."""
        assert kitchen.cook()["proposals"] == []
        assert kitchen.cook()["proposals"] == []

        assert kitchen.cook()["proposals"] == kitchen.proposal(BAKE_MIN + 5)
        assert kitchen.bake() is None

    def test_a_session_without_extension_breaks_the_run(self, kitchen: Kitchen) -> None:
        kitchen.cook()
        kitchen.cook(presses=0)
        kitchen.cook()

        assert kitchen.cook()["proposals"] == []
        assert kitchen.cook()["proposals"] == kitchen.proposal(BAKE_MIN + 5)

    def test_the_smallest_extension_is_proposed(self, kitchen: Kitchen) -> None:
        kitchen.cook(presses=2)
        kitchen.cook(presses=1)

        assert kitchen.cook(presses=3)["proposals"] == kitchen.proposal(BAKE_MIN + 5)

    def test_extensions_are_compared_at_the_written_servings(self, kitchen: Kitchen) -> None:
        # Pour quatre, une cuisson qui suit la quantité : 5 min de plus en valent 2,5 pour deux, soit 3.
        kitchen.fabrique.admin.execute(
            "update public.recipe_step set scale_rule = 'linear' where id = %s", (kitchen.steps[BAKE],)
        )
        kitchen.cook()
        kitchen.cook(servings=4)

        assert kitchen.cook()["proposals"] == kitchen.proposal(BAKE_MIN + 3)

    def test_a_bake_taken_out_late_three_times_is_never_proposed(self, kitchen: Kitchen) -> None:
        """Critère 30 : sortir le plat en retard ne rallonge pas sa cuisson."""
        for _ in range(3):
            finished = kitchen.cook(presses=0, out_after_min=BAKE_MIN + 15)

        assert finished["proposals"] == []
        assert kitchen.bake() is None

    def test_a_bake_is_never_shortened_on_its_own(self, kitchen: Kitchen) -> None:
        # Le foyer a dit 25 min ; sorti trois fois au bout de 12 min, le plat garde ses 25 min.
        for _ in range(3):
            kitchen.cook()
        assert kitchen.decide(True)["status"] == "ok"

        for _ in range(3):
            finished = kitchen.cook(presses=0, out_after_min=12)

        assert finished["proposals"] == []
        assert kitchen.bake() == (25, "said", None)

    def test_the_proposal_stays_on_the_bilan_of_its_session(self, kitchen: Kitchen) -> None:
        for _ in range(3):
            kitchen.cook()

        bilan = kitchen.fabrique.admin.execute(
            "select private.cuisiner_bilan(%s)", (kitchen.last,)
        ).fetchone()

        assert bilan is not None and bilan[0]["proposals"] == kitchen.proposal(BAKE_MIN + 5)


# ── « Oui », « Non » ─────────────────────────────────────────────────────────


class TestTheDecision:
    def test_yes_writes_the_duration_said_by_the_household(self, kitchen: Kitchen) -> None:
        for _ in range(3):
            kitchen.cook()

        result = kitchen.decide(True)

        assert result == {
            "status": "ok", "outcome": "applied", "recipe_id": str(kitchen.recipe), "step_rank": BAKE,
            "accepted": True, "minutes": BAKE_MIN + 5,
        }  # fmt: skip
        assert kitchen.bake() == (BAKE_MIN + 5, "said", None)

    def test_once_decided_the_proposal_leaves_the_bilan_and_a_replay_is_already_done(
        self, kitchen: Kitchen
    ) -> None:
        for _ in range(3):
            kitchen.cook()
        kitchen.decide(True)

        replay = kitchen.decide(False)
        bilan = kitchen.fabrique.admin.execute(
            "select private.cuisiner_bilan(%s)", (kitchen.last,)
        ).fetchone()

        assert (replay["outcome"], replay["accepted"], replay["minutes"]) == (
            "already_done",
            True,
            BAKE_MIN + 5,
        )
        assert bilan is not None and bilan[0]["proposals"] == []

    def test_the_next_proposal_adds_to_the_duration_said(self, kitchen: Kitchen) -> None:
        for _ in range(3):
            kitchen.cook()
        kitchen.decide(True)

        assert kitchen.cook()["proposals"] == []
        assert kitchen.cook()["proposals"] == []
        assert kitchen.cook()["proposals"] == kitchen.proposal(BAKE_MIN + 10)

    def test_no_waits_three_new_sessions_and_writes_nothing(self, kitchen: Kitchen) -> None:
        for _ in range(3):
            kitchen.cook()

        result = kitchen.decide(False)

        assert (result["outcome"], result["accepted"], result["minutes"]) == ("applied", False, BAKE_MIN)
        assert kitchen.bake() is None
        assert kitchen.cook()["proposals"] == []
        assert kitchen.cook()["proposals"] == []
        assert kitchen.cook()["proposals"] == kitchen.proposal(BAKE_MIN + 5)

    def test_a_step_not_proposed_is_not_found(self, kitchen: Kitchen) -> None:
        for _ in range(3):
            kitchen.cook()

        assert kitchen.decide(True, rank=SIMMER) == {"status": "proposition_introuvable"}
        assert kitchen.bake() is None

    def test_a_session_still_cooking_has_no_proposal_yet(self, kitchen: Kitchen) -> None:
        for _ in range(2):
            kitchen.cook()
        session, _ = kitchen.start()

        result = call(
            kitchen.fabrique.admin, kitchen.member, DECIDE, session, kitchen.recipe, BAKE, True,
            now=STARTED_AT + timedelta(days=30),
        )  # fmt: skip

        assert result == {"status": "session_etat_incompatible", "state": "cooking"}

    def test_another_household_does_not_see_the_session(self, kitchen: Kitchen) -> None:
        for _ in range(3):
            kitchen.cook()
        stranger = kitchen.fabrique.personne(kitchen.fabrique.foyer()).id

        result = call(
            kitchen.fabrique.admin, stranger, DECIDE, kitchen.last, kitchen.recipe, BAKE, True,
            now=kitchen.ended_at() + timedelta(hours=1),
        )  # fmt: skip

        assert result == {"status": "session_introuvable"}
        assert kitchen.bake() is None

    def test_two_phones_answer_at_once_one_answer_is_kept(self, kitchen: Kitchen) -> None:
        for _ in range(3):
            kitchen.cook()
        at = kitchen.ended_at() + timedelta(hours=1)
        answers: dict[bool, dict[str, Any]] = {}

        def phone(accept: bool) -> threading.Thread:
            def run() -> None:
                with connecte(DSN_ADMIN) as connection:
                    answers[accept] = call(
                        connection, kitchen.member, DECIDE, kitchen.last, kitchen.recipe, BAKE, accept, now=at
                    )

            thread = threading.Thread(target=run)
            thread.start()
            return thread

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (kitchen.last,))
            phones = [phone(True), phone(False)]
            wait_until_blocked(kitchen.fabrique, "cuisiner_decide_d_une_duree", connections=2)
        for thread in phones:
            thread.join(10)

        assert sorted(answer["outcome"] for answer in answers.values()) == ["already_done", "applied"]
        kept = next(answer["accepted"] for answer in answers.values() if answer["outcome"] == "applied")
        assert {answer["accepted"] for answer in answers.values()} == {kept}
        assert kitchen.bake() == ((BAKE_MIN + 5, "said", None) if kept else None)


# ── Le pouce ─────────────────────────────────────────────────────────────────


def preference(fabrique: Fabrique, household: UUID, recipe: UUID) -> tuple[str, int, UUID | None] | None:
    row = fabrique.admin.execute(
        "select kind, version, set_by from public.recipe_preference"
        " where household_id = %s and recipe_id = %s",
        (household, recipe),
    ).fetchone()
    return None if row is None else (row[0], row[1], row[2])


class TestTheThumb:
    def thumb(self, kitchen: Kitchen, kind: str, reason: str | None = None) -> dict[str, Any]:
        result: dict[str, Any] = call(
            kitchen.fabrique.admin, kitchen.member, THUMB, kitchen.last, kitchen.recipe, kind, reason,
            now=kitchen.ended_at() + timedelta(minutes=1),
        )  # fmt: skip
        return result

    def test_up_says_the_household_likes_it_once(self, kitchen: Kitchen) -> None:
        kitchen.cook(presses=0)

        assert self.thumb(kitchen, "up") == {
            "status": "ok",
            "recipe_id": str(kitchen.recipe),
            "preference": "like",
        }
        assert self.thumb(kitchen, "up")["preference"] == "like"
        assert preference(kitchen.fabrique, kitchen.household, kitchen.recipe) == ("like", 1, kitchen.member)

    def test_down_never_says_never_again(self, kitchen: Kitchen) -> None:
        kitchen.cook(presses=0)
        self.thumb(kitchen, "up")

        assert self.thumb(kitchen, "down", "never")["preference"] == "never"
        assert preference(kitchen.fabrique, kitchen.household, kitchen.recipe) == ("never", 2, kitchen.member)

    def test_down_not_now_writes_nothing(self, kitchen: Kitchen) -> None:
        kitchen.cook(presses=0)
        self.thumb(kitchen, "up")

        assert self.thumb(kitchen, "down", "not_now")["preference"] == "like"
        assert preference(kitchen.fabrique, kitchen.household, kitchen.recipe) == ("like", 1, kitchen.member)

    @pytest.mark.parametrize(("kind", "reason"), [("down", None), ("up", "never"), ("sideways", None)])
    def test_a_thumb_badly_said_is_refused(self, kitchen: Kitchen, kind: str, reason: str | None) -> None:
        kitchen.cook(presses=0)

        assert self.thumb(kitchen, kind, reason) == {"status": "parametre_invalide"}
        assert preference(kitchen.fabrique, kitchen.household, kitchen.recipe) is None

    def test_a_recipe_off_the_menu_is_not_found(self, kitchen: Kitchen) -> None:
        kitchen.cook(presses=0)
        kitchen.recipe = kitchen.fabrique.recette(kitchen.household)

        assert self.thumb(kitchen, "up") == {"status": "recette_introuvable"}
        assert preference(kitchen.fabrique, kitchen.household, kitchen.recipe) is None

    def test_a_session_still_cooking_takes_no_thumb(self, kitchen: Kitchen) -> None:
        kitchen.start()

        result = call(
            kitchen.fabrique.admin, kitchen.member, THUMB, kitchen.last, kitchen.recipe, "up", None,
            now=STARTED_AT + timedelta(days=30),
        )  # fmt: skip

        assert result == {"status": "session_etat_incompatible", "state": "cooking"}


# ── Les routes ───────────────────────────────────────────────────────────────


class TestTheRoutes:
    async def test_the_last_done_answers_the_proposals(
        self, application: httpx.AsyncClient, kitchen: Kitchen
    ) -> None:
        kitchen.cook()
        kitchen.cook()
        session, started_at = kitchen.start()
        kitchen.gesture(session, "plus5", started_at + timedelta(minutes=25))
        kitchen.gesture(session, "out", kitchen.oven(session)[1])

        response = await post(
            application,
            cookie(kitchen.fabrique.session(kitchen.member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "done", "target_id": plan_step_id(kitchen.recipe, SEASON)},
        )

        assert response.status_code == 200, response.text
        assert response.json()["finished"]["proposals"] == kitchen.proposal(BAKE_MIN + 5)

    async def test_yes_answers_the_new_duration(
        self, application: httpx.AsyncClient, kitchen: Kitchen
    ) -> None:
        for _ in range(3):
            kitchen.cook()

        response = await post(
            application,
            cookie(kitchen.fabrique.session(kitchen.member)),
            kitchen.last,
            "duration-proposals",
            {"recipe_id": str(kitchen.recipe), "step_rank": BAKE, "accept": True},
        )

        assert response.status_code == 200, response.text
        assert response.json() == {
            "recipe_id": str(kitchen.recipe), "step_rank": BAKE, "accepted": True, "minutes": BAKE_MIN + 5,
            "outcome": "applied",
        }  # fmt: skip

    async def test_a_step_not_proposed_is_404(self, application: httpx.AsyncClient, kitchen: Kitchen) -> None:
        kitchen.cook()

        response = await post(
            application,
            cookie(kitchen.fabrique.session(kitchen.member)),
            kitchen.last,
            "duration-proposals",
            {"recipe_id": str(kitchen.recipe), "step_rank": BAKE, "accept": True},
        )

        assert (response.status_code, response.json()["code"]) == (404, "proposition_introuvable")

    @pytest.mark.parametrize("path", ["duration-proposals", "thumbs"])
    async def test_a_session_still_cooking_is_409_with_its_state(
        self, application: httpx.AsyncClient, kitchen: Kitchen, path: str
    ) -> None:
        session, _ = kitchen.start()
        body: dict[str, Any] = {"recipe_id": str(kitchen.recipe)} | (
            {"step_rank": BAKE, "accept": True} if path == "duration-proposals" else {"kind": "up"}
        )

        response = await post(
            application, cookie(kitchen.fabrique.session(kitchen.member)), session, path, body
        )

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "cooking")

    async def test_a_thumb_answers_the_preference(
        self, application: httpx.AsyncClient, kitchen: Kitchen
    ) -> None:
        kitchen.cook(presses=0)

        response = await post(
            application,
            cookie(kitchen.fabrique.session(kitchen.member)),
            kitchen.last,
            "thumbs",
            {"recipe_id": str(kitchen.recipe), "kind": "down", "reason": "never"},
        )

        assert response.status_code == 200, response.text
        assert response.json() == {"recipe_id": str(kitchen.recipe), "preference": "never"}

    async def test_a_recipe_off_the_menu_is_404(
        self, application: httpx.AsyncClient, kitchen: Kitchen
    ) -> None:
        kitchen.cook(presses=0)

        response = await post(
            application,
            cookie(kitchen.fabrique.session(kitchen.member)),
            kitchen.last,
            "thumbs",
            {"recipe_id": str(uuid4()), "kind": "up"},
        )

        assert (response.status_code, response.json()["code"]) == (404, "recette_introuvable")

    @pytest.mark.parametrize(
        "body",
        [
            {"kind": "down"},
            {"kind": "up", "reason": "never"},
            {"kind": "down", "reason": "later"},
            {"kind": "up", "at": "2026-11-12T18:00:00+00:00"},
        ],
    )
    async def test_a_thumb_badly_said_is_422(
        self, application: httpx.AsyncClient, kitchen: Kitchen, body: dict[str, Any]
    ) -> None:
        kitchen.cook(presses=0)

        response = await post(
            application,
            cookie(kitchen.fabrique.session(kitchen.member)),
            kitchen.last,
            "thumbs",
            {"recipe_id": str(kitchen.recipe)} | body,
        )

        assert response.status_code == 422, response.text
        assert preference(kitchen.fabrique, kitchen.household, kitchen.recipe) is None
