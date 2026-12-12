"""La lecture des entrées et la pose du plan (0338), comme le travailleur, `popote_api`, les appelle."""

import threading
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import as_worker, ready_session, wait_until_blocked
from psycopg import errors
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.integration

VERSION = "0123456789abcdef0123456789abcdef"
PLAN: dict[str, Any] = {
    "version": VERSION,
    "chain_gap": 2,
    "leave_min": 40,
    "finish_min": 55,
    "sequential_min": 70,
    "steps": [
        {
            "id": "r:1",
            "recipe_ids": ["r"],
            "label_code": None,
            "nature": "hands",
            "appliance": None,
            "temperature": None,
            "cook": 1,
            "start": 0,
            "duration": 10,
        },
    ],
    "phrases": [{"code": "longest_first", "recipe": "r"}],
    "bottleneck": {"appliance": "four", "places": 1, "places_plus_one": 2, "gain_minutes": 10},
    "bounds": {"critical_path": 50, "held_path": 40, "hands_per_cook": 20, "appliance_load": {"four": 30}},
    "no_plan_reason": None,
}
NO_PLAN: dict[str, Any] = PLAN | {
    "leave_min": None,
    "finish_min": None,
    "sequential_min": None,
    "steps": [],
    "phrases": [],
    "bottleneck": None,
    "bounds": None,
    "no_plan_reason": "proved_impossible",
}


def running_job(fabrique: Fabrique, session: UUID, *, epoch: int = 0, attempts: int = 1) -> UUID:
    job = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_job"
        " (id, session_id, household_id, kind, inputs_epoch, state, attempts, locked_until)"
        " select %s, s.id, s.household_id, 'plan', %s, 'running', %s, now() + interval '90 seconds'"
        " from public.cook_session s where s.id = %s",
        (job, epoch, attempts, session),
    )
    return job


def read_inputs(job: UUID, attempt: int = 1) -> dict[str, Any]:
    result: dict[str, Any] = as_worker("select public.cuisiner_lit_les_entrees(%s, %s)", job, attempt)
    return result


def pose(job: UUID, plan: dict[str, Any] = PLAN, attempt: int = 1) -> dict[str, Any]:
    result: dict[str, Any] = as_worker(
        "select public.cuisiner_pose_le_plan(%s, %s, %s)", job, attempt, Jsonb(plan)
    )
    return result


def one(fabrique: Fabrique, sql: str, *parameters: object) -> dict[str, Any]:
    cursor = fabrique.admin.execute(sql, parameters)
    names = [column.name for column in cursor.description or []]
    row = cursor.fetchone()
    assert row is not None
    return dict(zip(names, row, strict=True))


def job_state(fabrique: Fabrique, job: UUID) -> dict[str, Any]:
    return one(
        fabrique,
        "select state, result_plan_id, locked_until is null as released, finished_at is not null as finished"
        " from public.cook_job where id = %s",
        job,
    )


def session_plan(fabrique: Fabrique, session: UUID) -> dict[str, Any]:
    return one(
        fabrique, "select plan_version, current_plan_id from public.cook_session where id = %s", session
    )


def plans_of(fabrique: Fabrique, session: UUID) -> list[UUID]:
    rows = fabrique.admin.execute(
        "select id from public.cook_plan where session_id = %s", (session,)
    ).fetchall()
    return [row[0] for row in rows]  # type: ignore[misc]


def add_step(fabrique: Fabrique, recipe: UUID, rank: int, **columns: object) -> UUID:
    values = {"recipe_id": recipe, "ordinal": rank, "text": f"étape {rank}"} | columns
    row = fabrique.admin.execute(
        f"insert into public.recipe_step ({', '.join(values)}) values ({', '.join(['%s'] * len(values))})"  # noqa: S608
        " returning id",
        tuple(values.values()),
    ).fetchone()
    assert row is not None
    assert isinstance(row[0], UUID)
    return row[0]


def read_step(rank: int, **fields: object) -> dict[str, object]:
    """Une étape telle que la lecture la rend ; les champs non nommés sont vides."""
    empty: dict[str, object] = {"load_type": None, "minutes": None, "scale_rule": None, "appliance": None,
                                "temperature": None, "chained": False, "depends_on": [], "food": None,
                                "gesture": None, "cut": None}  # fmt: skip
    return {"rank": rank} | empty | fields


def add_to_menu(fabrique: Fabrique, session: UUID, recipe: UUID, *, servings: int, position: int) -> None:
    fabrique.admin.execute(
        "insert into public.cook_session_recipe (session_id, recipe_id, servings, position)"
        " values (%s, %s, %s, %s)",
        (session, recipe, servings, position),
    )


class TestReadInputs:
    def test_the_worker_reads_the_menu_the_cooks_and_the_appliances_of_the_session(
        self, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        session = ready_session(fabrique, household)
        food = fabrique.admin.execute("select id from public.food order by id limit 1").fetchone()
        assert food is not None
        stew, salad, dropped = (fabrique.recette(household) for _ in range(3))
        fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (stew,))
        chop = add_step(fabrique, stew, 1, load_type="actif", duration_min=7.5, scale_rule="linear",
                        food_id=food[0], verb="emincer", cut="lamelles")  # fmt: skip
        add_step(fabrique, stew, 2, load_type="passif", duration_min=40, scale_rule="fixed",
                 appliance_type="four", temperature_c=180, chained=True)  # fmt: skip
        stir = add_step(fabrique, stew, 3, load_type="bloquant", duration_min=5)
        fabrique.admin.execute(
            "insert into public.recipe_step_dependency (before_id, after_id) values (%s, %s)", (chop, stir)
        )
        add_step(fabrique, salad, 1)
        add_to_menu(fabrique, session, salad, servings=3, position=2)
        add_to_menu(fabrique, session, stew, servings=4, position=1)
        add_to_menu(fabrique, session, dropped, servings=2, position=0)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = now()"
            " where session_id = %s and recipe_id = %s",
            (session, dropped),
        )
        person = fabrique.personne(household)
        fabrique.admin.execute(
            "insert into public.cook_session_cook"
            " (session_id, person_id, display_name, rank, present, departed_at)"
            " values (%s, null, 'Invité', 2, true, null), (%s, %s, null, 1, true, null),"
            " (%s, null, 'Absent', 3, false, null), (%s, null, 'Parti', 4, true, now())",
            (session, session, person.id, session, session),
        )
        fabrique.admin.execute(
            "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
            " values (%s, 'four', 1, true), (%s, 'plaque', 4, true), (%s, 'vapeur', 2, false)",
            (session, session, session),
        )
        fabrique.admin.execute("update public.cook_session set inputs_epoch = 3 where id = %s", (session,))
        job = running_job(fabrique, session, epoch=3)

        assert read_inputs(job) == {
            "status": "ok",
            "inputs": {
                "session_id": str(session),
                "epoch": 3,
                "menu": [
                    {"recipe_id": str(stew), "servings": 4, "recipe": {"yield_servings": 2, "steps": [
                        read_step(1, load_type="actif", minutes=7.5, scale_rule="linear", food=str(food[0]),
                                  gesture="emincer", cut="lamelles"),
                        read_step(2, load_type="passif", minutes=40, scale_rule="fixed", appliance="four",
                                  temperature=180, chained=True),
                        read_step(3, load_type="bloquant", minutes=5, depends_on=[1]),
                    ]}},
                    {"recipe_id": str(salad), "servings": 3, "recipe": {"yield_servings": None,
                                                                        "steps": [read_step(1)]}},
                ],
                "cooks": [1, 2],
                "appliances": {"four": 1, "plaque": 4},
            },
        }  # fmt: skip

    def test_a_recipe_gone_from_the_base_reads_as_none(self, fabrique: Fabrique) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        gone = uuid4()
        add_to_menu(fabrique, session, gone, servings=2, position=1)

        inputs = read_inputs(running_job(fabrique, session))["inputs"]

        assert inputs["menu"] == [{"recipe_id": str(gone), "servings": 2, "recipe": None}]

    @pytest.mark.parametrize(
        ("state", "attempts", "attempt"),
        [("running", 2, 1), ("queued", 0, 1), ("superseded", 1, 1)],
        ids=["attempt-taken-over", "queued", "superseded"],
    )
    def test_a_worker_that_does_not_hold_the_job_reads_nothing(
        self, fabrique: Fabrique, state: str, attempts: int, attempt: int
    ) -> None:
        job = running_job(fabrique, ready_session(fabrique, fabrique.foyer()), attempts=attempts)
        fabrique.admin.execute(
            "update public.cook_job set state = %s,"
            " locked_until = case when %s = 'running' then locked_until end,"
            " finished_at = case when %s = 'superseded' then now() end where id = %s",
            (state, state, state, job),
        )

        assert read_inputs(job, attempt) == {"status": "perime"}

    def test_a_job_whose_session_inputs_changed_is_superseded_not_read(self, fabrique: Fabrique) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)
        fabrique.admin.execute("update public.cook_session set inputs_epoch = 1 where id = %s", (session,))

        assert read_inputs(job) == {"status": "superseded"}
        assert job_state(fabrique, job) == {
            "state": "superseded",
            "result_plan_id": None,
            "released": True,
            "finished": True,
        }


class TestPose:
    def test_the_plan_is_posed_and_becomes_the_current_plan_of_the_session(self, fabrique: Fabrique) -> None:
        household = fabrique.foyer()
        session = ready_session(fabrique, household)
        version_before = one(fabrique, "select version from public.cook_session where id = %s", session)[
            "version"
        ]
        job = running_job(fabrique, session)

        result = pose(job)

        [plan] = plans_of(fabrique, session)
        assert result == {"status": "ok", "plan_id": str(plan), "version": VERSION}
        stored = one(
            fabrique,
            "select household_id, inputs_epoch, version, chain_gap, leave_min, finish_min, sequential_min,"
            " steps, phrases, bottleneck, bounds, no_plan_reason from public.cook_plan where id = %s",
            plan,
        )
        assert stored == {"household_id": household, "inputs_epoch": 0} | PLAN
        assert session_plan(fabrique, session) == {"plan_version": VERSION, "current_plan_id": plan}
        assert one(fabrique, "select version from public.cook_session where id = %s", session)["version"] > (
            version_before
        )
        assert job_state(fabrique, job) == {
            "state": "done",
            "result_plan_id": plan,
            "released": True,
            "finished": True,
        }

    def test_a_menu_without_a_plan_is_posed_with_its_reason(self, fabrique: Fabrique) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)

        assert pose(job, NO_PLAN)["status"] == "ok"

        [plan] = plans_of(fabrique, session)
        stored = one(
            fabrique, "select no_plan_reason, steps, leave_min from public.cook_plan where id = %s", plan
        )
        assert stored == {"no_plan_reason": "proved_impossible", "steps": [], "leave_min": None}
        assert session_plan(fabrique, session) == {"plan_version": VERSION, "current_plan_id": plan}

    def test_a_version_already_posed_for_the_session_is_reused(self, fabrique: Fabrique) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        pose(running_job(fabrique, session))
        [plan] = plans_of(fabrique, session)
        fabrique.admin.execute(
            "update public.cook_session set inputs_epoch = 1, plan_version = null, current_plan_id = null"
            " where id = %s",
            (session,),
        )
        again = running_job(fabrique, session, epoch=1)

        assert pose(again, PLAN | {"leave_min": 41}) == {
            "status": "ok",
            "plan_id": str(plan),
            "version": VERSION,
        }

        assert plans_of(fabrique, session) == [plan]
        assert one(fabrique, "select leave_min from public.cook_plan where id = %s", plan) == {
            "leave_min": 40
        }
        assert session_plan(fabrique, session) == {"plan_version": VERSION, "current_plan_id": plan}
        assert job_state(fabrique, again)["result_plan_id"] == plan

    @pytest.mark.parametrize(("attempts", "attempt"), [(2, 1), (1, 2)], ids=["taken-over", "unknown-attempt"])
    def test_a_worker_that_does_not_hold_the_job_poses_nothing(
        self, fabrique: Fabrique, attempts: int, attempt: int
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session, attempts=attempts)

        assert pose(job, attempt=attempt) == {"status": "perime"}

        assert plans_of(fabrique, session) == []
        assert session_plan(fabrique, session) == {"plan_version": None, "current_plan_id": None}
        assert job_state(fabrique, job)["state"] == "running"

    def test_an_unknown_job_poses_nothing(self) -> None:
        assert pose(uuid4()) == {"status": "perime"}

    def test_a_session_still_shopping_takes_its_plan(self, fabrique: Fabrique) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)
        fabrique.admin.execute("update public.cook_session set state = 'shopping' where id = %s", (session,))

        assert pose(job)["status"] == "ok"

    @pytest.mark.parametrize(
        "change",
        [
            "update public.cook_session set inputs_epoch = 1 where id = %s",
            "update public.cook_session set state = 'cooking' where id = %s",
            "update public.cook_session set state = 'cancelled' where id = %s",
        ],
        ids=["inputs-changed", "already-cooking", "cancelled"],
    )
    def test_a_plan_the_session_no_longer_waits_for_is_superseded_not_posed(
        self, fabrique: Fabrique, change: str
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)
        fabrique.admin.execute(change, (session,))

        assert pose(job) == {"status": "superseded"}

        assert plans_of(fabrique, session) == []
        assert session_plan(fabrique, session) == {"plan_version": None, "current_plan_id": None}
        assert job_state(fabrique, job) == {
            "state": "superseded",
            "result_plan_id": None,
            "released": True,
            "finished": True,
        }

    def test_the_pose_waits_for_a_session_write_then_sees_its_new_inputs(self, fabrique: Fabrique) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)
        posed: list[dict[str, Any]] = []

        with connecte(DSN_ADMIN) as writer:
            writer.execute("select 1 from public.cook_session where id = %s for update", (session,))
            poser = threading.Thread(target=lambda: posed.append(pose(job)))
            poser.start()
            wait_until_blocked(fabrique, "cuisiner_pose_le_plan")
            writer.execute("update public.cook_session set inputs_epoch = 1 where id = %s", (session,))
            writer.commit()
        poser.join(timeout=10)

        assert posed == [{"status": "superseded"}]
        assert plans_of(fabrique, session) == []

    @pytest.mark.parametrize(
        ("plan", "error"),
        [
            (
                {key: value for key, value in PLAN.items() if key != "bottleneck"},
                errors.InvalidParameterValue,
            ),
            (PLAN | {"phrase": []}, errors.InvalidParameterValue),
            (PLAN | {"version": "0123456789ABCDEF0123456789ABCDEF"}, errors.CheckViolation),
            (PLAN | {"version": "0123"}, errors.CheckViolation),
            (PLAN | {"leave_min": -1}, errors.CheckViolation),
            (PLAN | {"finish_min": 39}, errors.CheckViolation),
            (PLAN | {"bounds": None}, errors.CheckViolation),
            (PLAN | {"steps": {}}, errors.CheckViolation),
            (PLAN | {"no_plan_reason": "not_found"}, errors.CheckViolation),
            (NO_PLAN | {"steps": PLAN["steps"]}, errors.CheckViolation),
            (NO_PLAN | {"no_plan_reason": "gave_up"}, errors.CheckViolation),
            (PLAN | {"leave_min": "forty"}, errors.InvalidTextRepresentation),
        ],
        ids=[
            "missing-key",
            "unknown-key",
            "version-upper-case",
            "version-short",
            "negative-leave",
            "finish-before-leave",
            "plan-without-bounds",
            "steps-not-a-list",
            "plan-and-reason",
            "reason-and-steps",
            "unknown-reason",
            "not-a-number",
        ],
    )
    def test_a_malformed_plan_is_refused(
        self, fabrique: Fabrique, plan: dict[str, Any], error: type[Exception]
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)

        with pytest.raises(error):
            pose(job, plan)
        assert plans_of(fabrique, session) == []
        assert job_state(fabrique, job)["state"] == "running"


class TestConstraints:
    def test_the_current_plan_belongs_to_the_session(self, fabrique: Fabrique) -> None:
        household = fabrique.foyer()
        first, second = ready_session(fabrique, household), ready_session(fabrique, household)
        pose(running_job(fabrique, first))
        [plan] = plans_of(fabrique, first)

        with pytest.raises(errors.ForeignKeyViolation):
            fabrique.admin.execute(
                "update public.cook_session set plan_version = %s, current_plan_id = %s where id = %s",
                (VERSION, plan, second),
            )

    def test_the_plan_version_and_the_current_plan_go_together(self, fabrique: Fabrique) -> None:
        session = ready_session(fabrique, fabrique.foyer())

        with pytest.raises(errors.CheckViolation):
            fabrique.admin.execute(
                "update public.cook_session set plan_version = %s where id = %s", (VERSION, session)
            )

    def test_a_done_job_names_a_plan_of_its_session(self, fabrique: Fabrique) -> None:
        household = fabrique.foyer()
        first, second = ready_session(fabrique, household), ready_session(fabrique, household)
        pose(running_job(fabrique, first))
        [plan] = plans_of(fabrique, first)
        job = running_job(fabrique, second)
        done = "update public.cook_job set state = 'done', locked_until = null, finished_at = now()"

        with pytest.raises(errors.CheckViolation):
            fabrique.admin.execute(f"{done} where id = %s", (job,))
        with pytest.raises(errors.ForeignKeyViolation):
            fabrique.admin.execute(f"{done}, result_plan_id = %s where id = %s", (plan, job))

    def test_a_session_and_its_current_plan_are_deleted_together(self, fabrique: Fabrique) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        pose(running_job(fabrique, session))

        fabrique.admin.execute("delete from public.cook_session where id = %s", (session,))

        assert plans_of(fabrique, session) == []
