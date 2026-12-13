"""Le recalcul en cours de cuisine côté base (S13b) : lire ce qui reste, poser le plan qui le tient.

Un travail `replan` se lit à l'époque courante de la session, pas à celle de sa demande : il recalcule ce qui
reste à l'heure de sa lecture, les étapes en cours avec les minutes qui leur restent. Sa pose réécrit l'ordre
et les cuisiniers des étapes à faire ; une époque passée entre la lecture et la pose le refuse, et un autre
recalcul est remis en file. Données inventées ; un foyer neuf par cas.
"""

import threading
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _connexions import DSN_ADMIN, DSN_API, connecte
from _fabrique import Fabrique
from _plan import add_to_menu, job_state, one, take, wait_until_blocked
from psycopg import errors
from psycopg.types.json import Jsonb
from test_kitchen_cards import NOW, RECIPE, STARTED_AT, launched, read, timer
from test_plan_current_http import household_of, pose
from test_plan_jobs_http import member_of
from test_plan_worker import kitchen, two_pots
from test_session_start_http import start

from popote_api.domain.plan.replan import compute_replan
from popote_api.infra.db import Base
from popote_api.infra.plan_worker import PlanWorker

pytestmark = pytest.mark.integration

VERSION = "0123456789abcdef0123456789abcdef"


def as_worker_at(now: datetime, sql: str, *parameters: object) -> Any:
    """Un appel du travailleur à l'heure `now` de la base."""
    with connecte(DSN_API) as connection:
        connection.execute("set local lock_timeout = '2s'")
        connection.execute("select set_config('popote.maintenant', %s, true)", (now.isoformat(),))
        row = connection.execute(sql, parameters).fetchone()
        connection.commit()
    assert row is not None
    return row[0]


def kitchen_step(
    fabrique: Fabrique,
    session: UUID,
    step_id: str,
    rank: int,
    cook: int | None,
    *,
    nature: str = "hands",
    duration: int = 10,
    depends_on: tuple[str, ...] = (),
    state: str = "todo",
    done_at: datetime | None = None,
    appliance: str | None = None,
    temperature: int | None = None,
    places: int = 1,
    link: tuple[str, str, int] | None = None,
) -> None:
    before, kind, max_gap = link or (None, None, None)
    fabrique.admin.execute(
        "insert into public.cook_step_state (session_id, step_id, recipe_ids, origin_step_ids, rank, text,"
        " nature, duration_min, appliance, temperature, depends_on, cook_index, state, done_at, places,"
        " link_before, link_kind, link_max_gap)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            session,
            step_id,
            [RECIPE],
            [step_id],
            rank,
            f"Étape {step_id}",
            nature,
            duration,
            appliance,
            temperature,
            list(depends_on),
            cook,
            state,
            done_at,
            places,
            before,
            kind,
            max_gap,
        ),
    )


def current_plan(
    fabrique: Fabrique,
    session: UUID,
    starts: dict[str, int],
    *,
    version: str = VERSION,
    durations: dict[str, int] | None = None,
) -> UUID:
    """Pose en direct le plan du départ, ses étapes commençant à `starts` et durant `durations` ; les autres
    champs sont neutres. Il remplace le plan posé : un seul est ancré au départ."""
    steps = [
        {"id": step, "start": start, "duration": (durations or {}).get(step)}
        for step, start in starts.items()
    ]
    plan = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_plan (id, session_id, household_id, version, inputs_epoch, chain_gap,"
        " leave_min, finish_min, sequential_min, steps, phrases, bounds, origin_at)"
        " select %s, s.id, s.household_id, %s, s.inputs_epoch, 2, 60, 70, null, %s, '[]', '{}', s.started_at"
        " from public.cook_session s where s.id = %s",
        (plan, version, Jsonb(steps), session),
    )
    fabrique.admin.execute(
        "update public.cook_session set current_plan_id = %s, plan_version = %s where id = %s",
        (plan, version, session),
    )
    fabrique.admin.execute(
        "update public.cook_plan set origin_at = null where session_id = %s and id <> %s", (session, plan)
    )
    return plan


def under_way(fabrique: Fabrique) -> UUID:
    """Une cuisine à deux, 40 minutes après son départ, après une pause de 6 minutes. Le hachage est fait ;
    le gâteau cuit (7 min 30 s restent) ; le rôti a sonné mais n'est pas sorti ; le repos a fini à son
    minuteur ; chaque cuisinier tient sa carte depuis la minute 10 ; le service attend le gâteau ; les herbes
    sont passées, la salade est tombée ; le dressage attend la sauce et le service."""
    session = launched(fabrique)
    step = kitchen_step
    step(fabrique, session, "chop", 1, 1, state="done", done_at=STARTED_AT + timedelta(minutes=10))
    step(
        fabrique,
        session,
        "bake",
        2,
        None,
        nature="alone",
        duration=30,
        depends_on=("chop",),
        appliance="four",
        temperature=180,
    )
    step(
        fabrique,
        session,
        "roast",
        3,
        None,
        nature="alone",
        duration=20,
        depends_on=("chop",),
        appliance="plaques",
        places=2,
    )
    step(fabrique, session, "rest", 4, None, nature="alone", duration=5, depends_on=("chop",))
    step(fabrique, session, "sauce", 5, 2, duration=40, depends_on=("chop",))
    step(fabrique, session, "serve", 6, 1, duration=5, depends_on=("bake",), link=("bake", "exit", 0))
    step(fabrique, session, "garnish", 7, 1)
    step(fabrique, session, "herbs", 8, 2, duration=3, state="skipped")
    step(fabrique, session, "plate", 9, 2, nature="watch", duration=5, depends_on=("sauce", "serve"))
    step(fabrique, session, "salad", 10, 2, state="dropped")
    timer(fabrique, session, "bake", ends_at=NOW + timedelta(minutes=7, seconds=30))
    timer(fabrique, session, "roast", ends_at=NOW - timedelta(minutes=2))
    timer(fabrique, session, "rest", ends_at=NOW - timedelta(minutes=1))
    fabrique.admin.execute(
        "insert into public.cook_pause (session_id, from_at, to_at) values (%s, %s, %s)",
        (session, STARTED_AT + timedelta(minutes=20), STARTED_AT + timedelta(minutes=26)),
    )
    # Le dressage, refait après un « Raté », n'est pas dans le plan courant.
    current_plan(
        fabrique, session, {"bake": 10, "roast": 10, "rest": 10, "sauce": 10, "serve": 40, "garnish": 10}
    )
    return session


def replan_job(fabrique: Fabrique, session: UUID, *, epoch: int = 0) -> UUID:
    job = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch)"
        " select %s, s.id, s.household_id, 'replan', %s from public.cook_session s where s.id = %s",
        (job, epoch, session),
    )
    return job


def bump_epoch(fabrique: Fabrique, session: UUID, by: int = 1) -> None:
    fabrique.admin.execute(
        "update public.cook_session set inputs_epoch = inputs_epoch + %s where id = %s", (by, session)
    )


def read_replan(job: UUID, now: datetime = NOW) -> dict[str, Any]:
    taken = take(job)
    assert taken is not None
    result: dict[str, Any] = as_worker_at(
        now, "select public.cuisiner_lit_les_entrees(%s, %s)", job, taken["attempt"]
    )
    return result


def pose_replan(job: UUID, plan: dict[str, Any], attempt: int = 1) -> dict[str, Any]:
    result: dict[str, Any] = as_worker_at(
        NOW, "select public.cuisiner_pose_le_plan(%s, %s, %s)", job, attempt, Jsonb(plan)
    )
    return result


def queued_replans(fabrique: Fabrique, session: UUID) -> list[int]:
    rows = fabrique.admin.execute(
        "select inputs_epoch from public.cook_job"
        " where session_id = %s and kind = 'replan' and state = 'queued'",
        (session,),
    ).fetchall()
    return [epoch for (epoch,) in rows]  # type: ignore[misc]


def kitchen_order(fabrique: Fabrique, session: UUID) -> dict[str, tuple[int, int | None, int]]:
    rows = fabrique.admin.execute(
        "select step_id, rank, cook_index, duration_min from public.cook_step_state where session_id = %s",
        (session,),
    ).fetchall()
    return {str(step_id): (rank, cook, duration) for step_id, rank, cook, duration in rows}  # type: ignore[misc]


def residual_step(
    step_id: str, cook: int | None, start: int, duration: int, remaining: int | None, **fields: object
) -> dict[str, Any]:
    return {
        "id": step_id,
        "recipe_ids": [str(RECIPE)],
        "label_code": None,
        "nature": "hands",
        "duration": duration,
        "appliance": None,
        "temperature": None,
        "places": 1,
        "link": None,
        "depends_on": [],
        "cook": cook,
        "start": start,
        "remaining": remaining,
    } | fields


class TestTheReplanInputs:
    def test_a_replan_reads_what_remains_with_the_minutes_left_to_the_steps_under_way(
        self, fabrique: Fabrique
    ) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)

        result = read_replan(job)

        assert result == {
            "status": "ok",
            "inputs": {
                "session_id": str(session),
                "previous_version": VERSION,
                "chain_gap": 2,
                "cooks": [1, 2],
                "appliances": {"four": 1, "plaques": 2},
                "steps": [
                    residual_step(
                        "bake",
                        None,
                        10,
                        30,
                        8,
                        nature="alone",
                        appliance="four",
                        temperature=180,
                        depends_on=["chop"],
                    ),
                    residual_step(
                        "roast",
                        None,
                        10,
                        20,
                        1,
                        nature="alone",
                        appliance="plaques",
                        places=2,
                        depends_on=["chop"],
                    ),
                    residual_step("sauce", 2, 10, 40, 16, depends_on=["chop"]),
                    residual_step(
                        "serve",
                        1,
                        40,
                        5,
                        None,
                        depends_on=["bake"],
                        link={"before": "bake", "kind": "exit", "max_gap": 0},
                    ),
                    residual_step("garnish", 1, 10, 10, 1),
                    residual_step("plate", 2, 0, 5, None, nature="watch", depends_on=["sauce", "serve"]),
                ],
            },
        }

    def test_the_inputs_read_during_a_pause_count_no_minute_of_it(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))
        fabrique.admin.execute(
            "insert into public.cook_pause (session_id, from_at) values (%s, %s)", (session, NOW)
        )

        inputs = read_replan(replan_job(fabrique, session), now=NOW + timedelta(minutes=5))["inputs"]

        assert {step["id"]: step["remaining"] for step in inputs["steps"]}["sauce"] == 16

    def test_a_replan_asked_at_an_older_epoch_is_read_at_the_current_one_and_its_hour(
        self, fabrique: Fabrique
    ) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session, epoch=0)
        bump_epoch(fabrique, session, 3)

        assert read_replan(job)["status"] == "ok"

        row = one(
            fabrique, "select state, inputs_epoch, inputs_read_at from public.cook_job where id = %s", job
        )
        assert row == {"state": "running", "inputs_epoch": 3, "inputs_read_at": NOW}

    def test_a_first_plan_asked_at_an_older_epoch_is_still_superseded(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)
        job = uuid4()
        fabrique.admin.execute(
            "insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch)"
            " select %s, s.id, s.household_id, 'plan', 0 from public.cook_session s where s.id = %s",
            (job, session),
        )
        bump_epoch(fabrique, session)

        assert take(job) is None
        assert job_state(fabrique, job)["state"] == "superseded"


class TestThePoseOfAReplan:
    def test_the_plan_of_what_remains_reorders_the_steps_to_do_from_the_hour_of_its_reading(
        self, fabrique: Fabrique
    ) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        before = kitchen_order(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])

        posed = pose_replan(job, plan)

        assert posed["status"] == "ok", posed
        row = one(
            fabrique,
            "select p.id, p.version, p.origin_at, p.inputs_epoch, s.current_plan_id, s.plan_version"
            " from public.cook_plan p join public.cook_session s on s.id = p.session_id"
            " where p.id = %s",
            UUID(posed["plan_id"]),
        )
        assert row == {
            "id": row["id"],
            "version": plan["version"],
            "origin_at": NOW,
            "inputs_epoch": 0,
            "current_plan_id": row["id"],
            "plan_version": plan["version"],
        }
        after = kitchen_order(fabrique, session)
        assert after == before | {
            step["id"]: (10 + position, step["cook"], before[step["id"]][2])
            for position, step in enumerate(plan["steps"], start=1)
        }
        assert {step["id"] for step in plan["steps"]} == {
            "bake",
            "roast",
            "sauce",
            "serve",
            "garnish",
            "plate",
        }
        assert job_state(fabrique, job)["state"] == "done"

    def test_the_steps_under_way_keep_their_cook_and_start_now(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])

        assert pose_replan(job, plan)["status"] == "ok"

        placed = {step["id"]: (step["cook"], step["start"], step["duration"]) for step in plan["steps"]}
        assert placed["sauce"] == (2, 0, 16)
        assert placed["garnish"] == (1, 0, 1)
        assert placed["bake"] == (None, 0, 8)
        assert read(fabrique, session, 2)["current"]["step_id"] == "sauce"
        assert read(fabrique, session, 1)["current"]["step_id"] == "garnish"

    def test_the_same_plan_found_again_starts_again_from_the_new_reading(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)
        first = replan_job(fabrique, session)
        plan = compute_replan(read_replan(first)["inputs"])
        first_plan = pose_replan(first, plan)["plan_id"]
        second = replan_job(fabrique, session)
        later = NOW + timedelta(seconds=20)
        read_replan(second, now=later)

        posed = pose_replan(second, plan)

        assert posed["plan_id"] == first_plan
        assert one(fabrique, "select origin_at from public.cook_plan where id = %s", UUID(first_plan)) == {
            "origin_at": later
        }

    def test_an_input_changed_during_the_computation_refuses_the_plan_and_asks_another(
        self, fabrique: Fabrique
    ) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])
        bump_epoch(fabrique, session)

        assert pose_replan(job, plan) == {"status": "superseded"}

        assert job_state(fabrique, job)["state"] == "superseded"
        assert queued_replans(fabrique, session) == [1]
        assert one(
            fabrique,
            "select replan_reason from public.cook_job where session_id = %s and state = 'queued'",
            session,
        ) == {"replan_reason": "perimee"}
        assert one(fabrique, "select plan_version from public.cook_session where id = %s", session) == {
            "plan_version": VERSION
        }

    def test_a_replan_already_waiting_is_not_doubled(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])
        replan_job(fabrique, session, epoch=0)
        bump_epoch(fabrique, session)

        assert pose_replan(job, plan) == {"status": "superseded"}

        assert queued_replans(fabrique, session) == [0]

    def test_a_kitchen_finished_during_the_computation_asks_nothing_more(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])
        fabrique.admin.execute(
            "update public.cook_session set state = 'to_store', ended_at = %s where id = %s", (NOW, session)
        )

        assert pose_replan(job, plan) == {"status": "superseded"}

        assert queued_replans(fabrique, session) == []

    def test_a_gesture_that_holds_the_session_during_the_pose_refuses_the_plan(
        self, fabrique: Fabrique
    ) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as gesture:
            gesture.execute("select 1 from public.cook_session where id = %s for update", (session,))
            gesture.execute(
                "update public.cook_session set inputs_epoch = inputs_epoch + 1 where id = %s", (session,)
            )
            pose = threading.Thread(target=lambda: results.update(posed=pose_replan(job, plan)))
            pose.start()
            wait_until_blocked(fabrique, "cuisiner_pose_le_plan")
            gesture.commit()
        pose.join()

        assert results["posed"] == {"status": "superseded"}
        assert queued_replans(fabrique, session) == [1]

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param(lambda steps: [*steps, {**steps[0], "id": "chop"}], id="une étape déjà faite"),
            pytest.param(lambda steps: [*steps, {**steps[0], "id": "ailleurs"}], id="une étape inconnue"),
        ],
    )
    def test_a_plan_that_names_no_step_to_do_is_a_fault_of_the_worker(
        self, fabrique: Fabrique, change: Any
    ) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])

        with pytest.raises(errors.InvalidParameterValue):
            pose_replan(job, plan | {"steps": change(plan["steps"])})

        assert job_state(fabrique, job)["state"] == "running"

    def test_a_replan_without_a_plan_is_a_fault_of_the_worker(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])
        nothing = plan | {
            "leave_min": None,
            "finish_min": None,
            "sequential_min": None,
            "steps": [],
            "phrases": [],
            "bottleneck": None,
            "bounds": None,
            "no_plan_reason": "not_found",
        }

        with pytest.raises(errors.InvalidParameterValue):
            pose_replan(job, nothing)

    def test_a_replan_that_finds_no_plan_fails_and_the_kitchen_keeps_its_own(
        self, fabrique: Fabrique
    ) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        read_replan(job)

        assert (
            as_worker_at(NOW, "select public.cuisiner_abandonne_le_travail(%s, 1, 'sans_plan')", job) is True
        )

        assert one(fabrique, "select state, error_code from public.cook_job where id = %s", job) == {
            "state": "failed",
            "error_code": "sans_plan",
        }
        assert one(fabrique, "select plan_version from public.cook_session where id = %s", session) == {
            "plan_version": VERSION
        }


class TestTheFinishOfTheKitchen:
    def test_the_finish_counts_from_the_reading_of_the_replan_and_its_pauses_since(
        self, fabrique: Fabrique
    ) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        plan = compute_replan(read_replan(job)["inputs"])
        pose_replan(job, plan)
        fabrique.admin.execute(
            "insert into public.cook_pause (session_id, from_at, to_at) values (%s, %s, %s)",
            (session, NOW + timedelta(minutes=2), NOW + timedelta(minutes=5)),
        )

        finish_at = read(fabrique, session, 1, now=NOW + timedelta(minutes=10))["finish_at"]

        assert datetime.fromisoformat(finish_at) == NOW + timedelta(minutes=plan["finish_min"] + 3)

    def test_the_first_plan_counts_from_the_start_and_every_pause(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)

        finish_at = read(fabrique, session, 1)["finish_at"]

        assert datetime.fromisoformat(finish_at) == STARTED_AT + timedelta(minutes=70 + 6)

    def test_the_gap_to_the_plan_is_measured_against_the_plan_of_the_start(self, fabrique: Fabrique) -> None:
        session = under_way(fabrique)
        job = replan_job(fabrique, session)
        pose_replan(job, compute_replan(read_replan(job)["inputs"]))
        fabrique.admin.execute(
            "update public.cook_session set state = 'to_store', ended_at = %s where id = %s",
            (STARTED_AT + timedelta(minutes=86), session),
        )

        assert one(fabrique, "select private.cuisiner_bilan(%s) as bilan", session) == {
            "bilan": {"real_min": 80, "planned_min": 70, "delta_min": 10, "proposals": []}
        }


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
async def worker(base: Base) -> AsyncIterator[PlanWorker]:
    worker = PlanWorker(base)
    try:
        yield worker
    finally:
        await worker.close()


def cards_of_each_cook(fabrique: Fabrique, session: UUID) -> dict[int, list[str]]:
    rows = fabrique.admin.execute(
        "select cook_index, step_id from public.cook_step_state"
        " where session_id = %s and cook_index is not null order by rank",
        (session,),
    ).fetchall()
    cards: dict[int, list[str]] = {}
    for cook, step_id in rows:
        cards.setdefault(cook, []).append(step_id)
    return cards


async def started_kitchen(application: httpx.AsyncClient, fabrique: Fabrique, session: UUID) -> None:
    response = await start(
        application, member_of(fabrique, session), session, pose(fabrique, session)["version"]
    )
    assert response.status_code == 200, response.text


class TestTheWorker:
    async def test_a_kitchen_just_started_is_replanned_without_moving_a_card(
        self, application: httpx.AsyncClient, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        session = kitchen(fabrique, recipes=2)
        await started_kitchen(application, fabrique, session)
        cards = cards_of_each_cook(fabrique, session)
        job = replan_job(fabrique, session)

        assert await worker.run(job) is True

        assert job_state(fabrique, job)["state"] == "done"
        assert cards_of_each_cook(fabrique, session) == cards

    async def test_a_kitchen_whose_hob_goes_out_keeps_its_plan(
        self, application: httpx.AsyncClient, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        session = kitchen(fabrique, recipes=0)
        add_to_menu(
            fabrique, session, two_pots(fabrique, household_of(fabrique, session)), servings=2, position=0
        )
        await started_kitchen(application, fabrique, session)
        launched_plan = one(
            fabrique, "select current_plan_id from public.cook_session where id = %s", session
        )
        fabrique.admin.execute(
            "update public.cook_session_appliance set available = false where session_id = %s"
            " and appliance_code = 'plaques'",
            (session,),
        )
        job = one(
            fabrique, "select id from public.cook_job where session_id = %s and kind = 'replan'", session
        )["id"]

        await worker.run(job)

        assert one(fabrique, "select state, error_code from public.cook_job where id = %s", job) == {
            "state": "failed",
            "error_code": "sans_plan",
        }
        assert (
            one(fabrique, "select current_plan_id from public.cook_session where id = %s", session)
            == launched_plan
        )
