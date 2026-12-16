"""Ce qui met un recalcul en file (spec § 11.4, S13c ; critère 16).

Une étape finie à plus de 5 minutes de son plan, une étape passée ou ratée, un départ, une arrivée, un
appareil en moins, une reprise après une pause, « + 5 min » qui repousse une cuisson de plus de 5 minutes de
son plan, et une recette retirée en cuisine mettent un travail `replan` en file, dans la transaction du geste.
Un seul attend par session ; rien n'est mis en file hors de la cuisson. L'écran qui relit sa cuisine lance le
recalcul qui attend. Données inventées ; un foyer neuf par cas.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _fabrique import Fabrique
from _plan import job_state, one
from test_failed_step import cooking, failed, two_dishes
from test_kitchen_cards import NOW, STARTED_AT, cook_ids
from test_kitchen_crew import outage, presence
from test_kitchen_http import read_kitchen
from test_plan_current_http import household_of
from test_plan_jobs_http import StartedJobs, member_of
from test_plan_worker import kitchen, until
from test_replan_pose import cards_of_each_cook, current_plan, started_kitchen
from test_skip_and_pause import pause, post, resume, skip
from test_step_done import call, done
from test_step_undone import undo
from test_timer_gestures import gesture

from popote_api.infra.db import Base, BaseIndisponibleError
from popote_api.infra.plan_worker import PlanWorker

pytestmark = pytest.mark.integration

REMOVE = "select public.cuisiner_retire_une_recette(%s, %s, %s)"


def planned(fabrique: Fabrique) -> tuple[UUID, UUID]:
    """La session de `cooking` sur un plan de dix minutes par étape, où le hachage finit à `NOW`, la cuisson
    10 minutes plus tard."""
    session, member = cooking(fabrique)
    current_plan(
        fabrique,
        session,
        {"chop": 30, "mix": 30, "bake": 40, "rest": 40, "sauce": 40, "plate": 50, "garnish": 40},
        durations=dict.fromkeys(("chop", "mix", "bake", "rest", "sauce", "plate", "garnish"), 10),
    )
    return session, member


def replans(fabrique: Fabrique, session: UUID) -> list[str]:
    """Les raisons des recalculs en file de la session."""
    rows = fabrique.admin.execute(
        "select replan_reason from public.cook_job"
        " where session_id = %s and kind = 'replan' and state = 'queued' order by created_at",
        (session,),
    ).fetchall()
    return [reason for (reason,) in rows]  # type: ignore[misc]


def forget_replans(fabrique: Fabrique, session: UUID) -> None:
    fabrique.admin.execute("delete from public.cook_job where session_id = %s", (session,))


def lease_the_replan(fabrique: Fabrique, session: UUID) -> None:
    """Le recalcul en file est pris, et son bail court encore."""
    fabrique.admin.execute(
        "update public.cook_job set state = 'running', attempts = 1, locked_until = now() + interval '90s'"
        " where session_id = %s and kind = 'replan'",
        (session,),
    )


def guest(fabrique: Fabrique, session: UUID) -> str:
    return cook_ids(fabrique, session)[2]


def remove(fabrique: Fabrique, person: UUID, session: UUID, recipe: UUID) -> dict[str, Any]:
    """Retire la recette à la version courante de la session, à l'heure réelle d'une cuisine lancée par
    l'API."""
    version = one(fabrique, "select version from public.cook_session where id = %s", session)["version"]
    result: dict[str, Any] = call(
        fabrique.admin, person, REMOVE, session, version, recipe, now=datetime.now(UTC)
    )
    return result


class TestTheGapToThePlan:
    @pytest.mark.parametrize(("late_min", "expected"), [(-6, ["ecart"]), (-5, []), (5, []), (6, ["ecart"])])
    def test_a_step_finished_more_than_5_minutes_off_its_plan_asks_a_replan(
        self, fabrique: Fabrique, late_min: int, expected: list[str]
    ) -> None:
        session, member = planned(fabrique)

        assert (
            done(fabrique, member, session, "chop", now=NOW + timedelta(minutes=late_min))["status"] == "ok"
        )

        assert replans(fabrique, session) == expected

    def test_a_pause_before_the_end_pushes_the_planned_end(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        fabrique.admin.execute(
            "insert into public.cook_pause (session_id, from_at, to_at) values (%s, %s, %s)",
            (session, STARTED_AT + timedelta(minutes=20), STARTED_AT + timedelta(minutes=26)),
        )

        done(fabrique, member, session, "chop", now=NOW + timedelta(minutes=6))

        assert replans(fabrique, session) == []

    def test_undoing_a_fait_asks_nothing(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        key = uuid4()
        done(fabrique, member, session, "chop", key=key)

        assert undo(fabrique, member, session, key, now=NOW + timedelta(minutes=1))["status"] == "ok"

        assert replans(fabrique, session) == []


class TestTheGestures:
    def test_a_skipped_step_asks_a_replan(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)

        assert (
            skip(fabrique, member, session, "garnish", cook=UUID(guest(fabrique, session)))["status"] == "ok"
        )

        assert replans(fabrique, session) == ["passee"]

    def test_a_failed_step_redone_asks_a_replan(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        done(fabrique, member, session, "chop")

        assert failed(fabrique, member, session, "chop", "redo")["status"] == "ok"

        assert replans(fabrique, session) == ["ratee"]

    def test_a_failed_step_dropped_asks_a_replan(self, fabrique: Fabrique) -> None:
        session, member, _, _ = two_dishes(fabrique)

        assert failed(fabrique, member, session, "bake", "drop")["state"] == "cooking"

        assert replans(fabrique, session) == ["ratee"]

    def test_a_cook_who_leaves_asks_a_replan(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)

        assert presence(fabrique, member, session, guest(fabrique, session), False)["state"] == "cooking"

        assert replans(fabrique, session) == ["depart"]

    def test_a_cook_who_comes_back_asks_a_replan(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        presence(fabrique, member, session, guest(fabrique, session), False)
        forget_replans(fabrique, session)

        presence(fabrique, member, session, guest(fabrique, session), True)

        assert replans(fabrique, session) == ["arrivee"]

    def test_the_last_cook_who_leaves_pauses_the_kitchen_and_asks_nothing(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        presence(fabrique, member, session, guest(fabrique, session), False)
        forget_replans(fabrique, session)

        assert presence(fabrique, member, session, cook_ids(fabrique, session)[1], False)["state"] == "paused"

        assert replans(fabrique, session) == []

    def test_an_appliance_out_asks_a_replan(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)

        outage(fabrique, member, session, "four")

        assert replans(fabrique, session) == ["panne"]

    def test_a_pause_asks_nothing_and_its_resumption_asks_a_replan(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        pause(fabrique, member, session)

        assert replans(fabrique, session) == []
        assert resume(fabrique, member, session)["state"] == "cooking"
        assert replans(fabrique, session) == ["reprise"]

    def test_an_appliance_out_during_a_pause_asks_nothing(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        pause(fabrique, member, session)

        outage(fabrique, member, session, "four")

        assert replans(fabrique, session) == []

    def test_plus_5_asks_a_replan_once_the_cooking_ends_more_than_5_minutes_after_its_plan(
        self, fabrique: Fabrique
    ) -> None:
        session, member = planned(fabrique)
        done(fabrique, member, session, "chop")
        bake = one(
            fabrique, "select id from public.cook_timer where session_id = %s and step_id = 'bake'", session
        )

        gesture(fabrique, member, session, "plus5", bake["id"])
        assert replans(fabrique, session) == []
        gesture(fabrique, member, session, "plus5", bake["id"])
        assert replans(fabrique, session) == ["rallonge"]

    def test_two_events_keep_one_replan_waiting_with_the_first_reason(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        skip(fabrique, member, session, "garnish", cook=UUID(guest(fabrique, session)))

        outage(fabrique, member, session, "four")

        assert replans(fabrique, session) == ["passee"]

    def test_a_replan_running_does_not_keep_another_from_waiting(self, fabrique: Fabrique) -> None:
        session, member = planned(fabrique)
        outage(fabrique, member, session, "four")
        lease_the_replan(fabrique, session)

        skip(fabrique, member, session, "garnish", cook=UUID(guest(fabrique, session)))

        assert replans(fabrique, session) == ["passee"]


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def recipes_by_start(fabrique: Fabrique, session: UUID) -> tuple[UUID, UUID]:
    """La recette de la carte en main du seul cuisinier, puis l'autre, que rien n'a commencée."""
    in_hand = one(
        fabrique,
        "select st.recipe_ids[1] as recipe from private.cuisiner_cartes_en_cours(%s, now()) c"
        " join public.cook_step_state st on st.session_id = %s and st.step_id = c.step_id",
        session,
        session,
    )["recipe"]
    other = one(
        fabrique,
        "select recipe_id from public.cook_session_recipe where session_id = %s and recipe_id <> %s",
        session,
        in_hand,
    )["recipe_id"]
    return in_hand, other


def step_states(fabrique: Fabrique, session: UUID, recipe: UUID) -> set[str]:
    rows = fabrique.admin.execute(
        "select distinct state from public.cook_step_state where session_id = %s and %s = any (recipe_ids)",
        (session, recipe),
    ).fetchall()
    return {state for (state,) in rows}  # type: ignore[misc]


def skip_all(fabrique: Fabrique, session: UUID, recipe: UUID) -> None:
    fabrique.admin.execute(
        "update public.cook_step_state set state = 'skipped' where session_id = %s and %s = any (recipe_ids)",
        (session, recipe),
    )


class TestTheRemovalOfARecipeWhileCooking:
    async def started_alone(self, application: httpx.AsyncClient, fabrique: Fabrique) -> tuple[UUID, UUID]:
        session = kitchen(fabrique, recipes=2, cooks=1)
        await started_kitchen(application, fabrique, session)
        return session, fabrique.personne(household_of(fabrique, session)).id

    async def test_a_recipe_not_started_leaves_the_menu_and_asks_a_replan(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member = await self.started_alone(application, fabrique)
        kept, removed = recipes_by_start(fabrique, session)

        result = remove(fabrique, member, session, removed)

        assert (result["status"], result["state"]) == ("ok", "cooking")
        assert step_states(fabrique, session, removed) == {"dropped"}
        assert step_states(fabrique, session, kept) == {"todo"}
        assert one(
            fabrique,
            "select dropped_at is not null as dropped from public.cook_session_recipe"
            " where session_id = %s and recipe_id = %s",
            session,
            removed,
        ) == {"dropped": True}
        assert replans(fabrique, session) == ["retiree"]

    async def test_a_recipe_whose_step_is_in_hand_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member = await self.started_alone(application, fabrique)
        started, _ = recipes_by_start(fabrique, session)

        assert remove(fabrique, member, session, started) == {"status": "recette_commencee"}

        assert step_states(fabrique, session, started) == {"todo"}
        assert replans(fabrique, session) == []

    async def test_removing_what_was_left_to_do_finishes_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member = await self.started_alone(application, fabrique)
        finished, removed = recipes_by_start(fabrique, session)
        skip_all(fabrique, session, removed)
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'done', done_at = now()"
            " where session_id = %s and %s = any (recipe_ids)",
            (session, finished),
        )

        assert remove(fabrique, member, session, removed)["state"] == "to_store"

    async def test_removing_the_last_recipe_stops_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member = await self.started_alone(application, fabrique)
        started, removed = recipes_by_start(fabrique, session)
        skip_all(fabrique, session, removed)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = now()"
            " where session_id = %s and recipe_id = %s",
            (session, started),
        )
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'dropped'"
            " where session_id = %s and %s = any (recipe_ids)",
            (session, started),
        )

        assert remove(fabrique, member, session, removed)["state"] == "stopped"


@pytest.fixture
def started(fabrique: Fabrique) -> StartedJobs:
    return StartedJobs(fabrique)


@pytest.fixture
def watched(base: Base, monkeypatch: pytest.MonkeyPatch, started: StartedJobs) -> httpx.AsyncClient:
    app = application_de_test(base, monkeypatch)
    app.state.plan_worker = started
    return client_de(app)


class TestTheReadingThatStartsTheReplan:
    async def test_the_kitchen_read_starts_the_replan_waiting(
        self, watched: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session, member = planned(fabrique)
        outage(fabrique, member, session, "four")
        job = one(
            fabrique, "select id from public.cook_job where session_id = %s and kind = 'replan'", session
        )["id"]

        response = await read_kitchen(watched, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        assert started.jobs == [job]

    async def test_a_replan_computing_within_its_lease_is_not_started_again(
        self, watched: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session, member = planned(fabrique)
        outage(fabrique, member, session, "four")
        lease_the_replan(fabrique, session)

        response = await read_kitchen(watched, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        assert started.jobs == []


class TestTheReadingThatSaysTheReplan:
    """Le recalcul d'un départ, d'une arrivée ou d'une panne part après la réponse du geste : tant qu'il
    attend ou tourne, la cuisine lue le dit, et sa fin est encore celle du plan d'avant (§ 11.4 : « la fin
    est redite »)."""

    async def test_the_kitchen_says_a_replan_waiting_or_computing(
        self, watched: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member = planned(fabrique)
        forget_replans(fabrique, session)
        headers = member_of(fabrique, session)
        before = (await read_kitchen(watched, headers, session)).json()

        outage(fabrique, member, session, "four")
        waiting = (await read_kitchen(watched, headers, session)).json()
        lease_the_replan(fabrique, session)
        computing = (await read_kitchen(watched, headers, session)).json()

        assert (before["replanning"], waiting["replanning"], computing["replanning"]) == (False, True, True)

    @pytest.mark.parametrize(
        ("state", "error_code"), [("done", None), ("failed", "calcul_abandonne"), ("superseded", None)]
    )
    async def test_a_replan_over_is_no_longer_said(
        self, watched: httpx.AsyncClient, fabrique: Fabrique, state: str, error_code: str | None
    ) -> None:
        session, member = planned(fabrique)
        outage(fabrique, member, session, "four")
        fabrique.admin.execute(
            "update public.cook_job j set state = %s, error_code = %s, finished_at = now(),"
            " result_plan_id = case when %s = 'done' then s.current_plan_id end"
            " from public.cook_session s"
            " where s.id = j.session_id and j.session_id = %s and j.kind = 'replan'",
            (state, error_code, state, session),
        )

        response = await read_kitchen(watched, member_of(fabrique, session), session)

        assert response.json()["replanning"] is False


class TestTheGestureThatStartsTheReplan:
    """Le recalcul d'un départ, d'une arrivée ou d'une panne part sans attendre qu'un écran relise sa
    cuisine : celui qui s'en va ne la relit plus (critère 16)."""

    @pytest.mark.parametrize(
        ("path", "body"),
        [("cooks/{guest}/departures", None), ("appliance-outages", {"appliance": "four"})],
    )
    async def test_the_gesture_starts_its_replan_once_written(
        self,
        watched: httpx.AsyncClient,
        fabrique: Fabrique,
        started: StartedJobs,
        path: str,
        body: dict[str, Any] | None,
    ) -> None:
        session, _ = planned(fabrique)

        response = await post(
            watched, member_of(fabrique, session), session, path.format(guest=guest(fabrique, session)), body
        )

        assert response.status_code == 200, response.text
        assert started.jobs == [job_of(fabrique, session)]
        assert started.visible == [True]

    async def test_an_arrival_starts_its_replan(
        self, watched: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session, member = planned(fabrique)
        presence(fabrique, member, session, guest(fabrique, session), False)
        forget_replans(fabrique, session)

        response = await post(
            watched, member_of(fabrique, session), session, f"cooks/{guest(fabrique, session)}/arrivals"
        )

        assert response.status_code == 200, response.text
        assert started.jobs == [job_of(fabrique, session)]

    async def test_the_last_cook_leaving_pauses_and_starts_nothing(
        self, watched: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session, member = planned(fabrique)
        presence(fabrique, member, session, guest(fabrique, session), False)
        forget_replans(fabrique, session)

        response = await post(
            watched,
            member_of(fabrique, session),
            session,
            f"cooks/{cook_ids(fabrique, session)[1]}/departures",
        )

        assert response.json()["state"] == "paused"
        assert started.jobs == []

    async def test_a_base_failure_after_the_answer_is_logged_by_its_type_only(
        self,
        watched: httpx.AsyncClient,
        fabrique: Fabrique,
        started: StartedJobs,
        base: Base,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        session, _ = planned(fabrique)

        def unavailable(_: UUID) -> Any:
            raise BaseIndisponibleError("donnée à ne pas journaliser")

        monkeypatch.setattr(base, "personne", unavailable)

        response = await post(
            watched, member_of(fabrique, session), session, f"cooks/{guest(fabrique, session)}/departures"
        )

        assert response.status_code == 200, response.text
        assert started.jobs == []
        assert "BaseIndisponibleError" in caplog.text
        assert "donnée à ne pas journaliser" not in caplog.text


def job_of(fabrique: Fabrique, session: UUID) -> UUID:
    job: UUID = one(
        fabrique, "select id from public.cook_job where session_id = %s and kind = 'replan'", session
    )["id"]
    return job


@pytest.fixture
async def working(base: Base, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    app = application_de_test(base, monkeypatch)
    app.state.plan_worker = worker = PlanWorker(base)
    try:
        yield client_de(app)
    finally:
        await worker.close()


class TestACookWhoLeaves:
    async def test_the_plan_is_redone_for_the_one_left_without_moving_his_card(
        self, working: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """Critère 16 : l'invitée s'en va ; le plan est refait pour le cuisinier qui reste, sa carte en main
        n'a pas bougé."""
        session = kitchen(fabrique, recipes=2, cooks=2)
        await started_kitchen(working, fabrique, session)
        headers = member_of(fabrique, session)
        member = fabrique.personne(household_of(fabrique, session)).id
        in_hand = one(
            fabrique,
            "select step_id from private.cuisiner_cartes_en_cours(%s, now()) where cook_index = 1",
            session,
        )
        presence(fabrique, member, session, guest(fabrique, session), False)
        job = one(
            fabrique, "select id from public.cook_job where session_id = %s and kind = 'replan'", session
        )

        await read_kitchen(working, headers, session)
        await until(lambda: job_state(fabrique, job["id"])["state"] == "done")

        assert set(cards_of_each_cook(fabrique, session)) == {1}
        assert (
            one(
                fabrique,
                "select step_id from private.cuisiner_cartes_en_cours(%s, now()) where cook_index = 1",
                session,
            )
            == in_hand
        )
