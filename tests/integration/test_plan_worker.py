"""Le travailleur des plans contre la base : il prend un travail, calcule à part et pose le plan."""

import asyncio
import multiprocessing
import os
import signal
import time
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique
from _plan import add_step, add_to_menu, as_worker, job_state, one, plans_of, ready_session, running_job

from popote_api.domain.plan.computation import compute
from popote_api.domain.plan.scaling import MAX_PLAN_STEPS
from popote_api.infra import plan_worker
from popote_api.infra.db import Base
from popote_api.infra.plan_worker import PlanWorker

pytestmark = pytest.mark.integration

PLAN_KEYS = ("version", "chain_gap", "leave_min", "finish_min", "sequential_min", "steps", "phrases",
             "bottleneck", "bounds", "no_plan_reason")  # fmt: skip
# Quatre recettes de trente gestes pour trois cuisiniers : un calcul de deux à trois secondes.
HEAVY = {"recipes": 4, "steps": 30, "cooks": 3}


@pytest.fixture
async def worker(base: Base) -> AsyncIterator[PlanWorker]:
    worker = PlanWorker(base)
    try:
        yield worker
    finally:
        await worker.close()


def recipe(fabrique: Fabrique, household: UUID, steps: int) -> UUID:
    """Une recette pour deux de `steps` gestes actifs, de 2 à 6 minutes."""
    recipe_id = fabrique.recette(household)
    fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (recipe_id,))
    fabrique.admin.execute(
        "insert into public.recipe_step (recipe_id, ordinal, text, load_type, duration_min)"
        " select %s, rank, 'étape ' || rank, 'actif', 2 + rank %% 5 from generate_series(1, %s) rank",
        (recipe_id, steps),
    )
    return recipe_id


def two_pots(fabrique: Fabrique, household: UUID) -> UUID:
    """Deux casseroles à égoutter chacune dès sa cuisson : un seul cuisinier ne tient pas les deux."""
    recipe_id = fabrique.recette(household)
    fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (recipe_id,))
    light = add_step(fabrique, recipe_id, 1, load_type="actif", duration_min=2)
    first = add_step(fabrique, recipe_id, 2, load_type="passif", duration_min=10, appliance_type="plaques")
    second = add_step(fabrique, recipe_id, 3, load_type="passif", duration_min=10, appliance_type="plaques")
    drain_first = add_step(fabrique, recipe_id, 4, load_type="actif", duration_min=3, chained=True)
    drain_second = add_step(fabrique, recipe_id, 5, load_type="actif", duration_min=3, chained=True)
    for before, after in ((light, second), (first, drain_first), (second, drain_second)):
        fabrique.admin.execute(
            "insert into public.recipe_step_dependency (before_id, after_id) values (%s, %s)", (before, after)
        )
    return recipe_id


def kitchen(fabrique: Fabrique, *, recipes: int = 1, steps: int = 3, cooks: int = 2) -> UUID:
    """Une session prête : son menu, ses cuisiniers invités et un four, deux plaques."""
    household = fabrique.foyer()
    session = ready_session(fabrique, household)
    for position in range(recipes):
        add_to_menu(fabrique, session, recipe(fabrique, household, steps), servings=2, position=position)
    for rank in range(1, cooks + 1):
        fabrique.admin.execute(
            "insert into public.cook_session_cook (session_id, person_id, display_name, rank, present)"
            " values (%s, null, %s, %s, true)",
            (session, f"Invité {rank}", rank),
        )
    fabrique.admin.execute(
        "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
        " values (%s, 'four', 1, true), (%s, 'plaques', 2, true)",
        (session, session),
    )
    return session


def queued_job(fabrique: Fabrique, session: UUID) -> UUID:
    job = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch)"
        " select %s, s.id, s.household_id, 'plan', s.inputs_epoch from public.cook_session s where s.id = %s",
        (job, session),
    )
    return job


def expected_plan(fabrique: Fabrique, session: UUID) -> dict[str, Any]:
    """Le plan que le calcul pur tire des entrées de la session, lues par un autre travail en cours."""
    job = running_job(fabrique, session)
    read: dict[str, Any] = as_worker("select public.cuisiner_lit_les_entrees(%s, 1)", job)
    fabrique.admin.execute("delete from public.cook_job where id = %s", (job,))
    assert read["status"] == "ok"
    return compute(read["inputs"])


def posed_plan(fabrique: Fabrique, session: UUID) -> dict[str, Any]:
    return one(
        fabrique,
        f"select {', '.join(f'p.{key}' for key in PLAN_KEYS)} from public.cook_plan p"  # noqa: S608 : des noms de colonnes fixes
        " join public.cook_session s on s.current_plan_id = p.id where s.id = %s",
        session,
    )


def failure(fabrique: Fabrique, job: UUID) -> tuple[str, str | None]:
    row = one(fabrique, "select state, error_code from public.cook_job where id = %s", job)
    return row["state"], row["error_code"]


async def until(condition: Callable[[], bool], timeout_s: float = 20) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("la condition attendue n'est pas venue")
        await asyncio.sleep(0.02)


def locked_until(fabrique: Fabrique, job: UUID) -> Any:
    return one(fabrique, "select locked_until from public.cook_job where id = %s", job)["locked_until"]


class TestRun:
    async def test_the_worker_computes_and_poses_the_plan_of_the_job(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        session = kitchen(fabrique, recipes=2)
        expected = expected_plan(fabrique, session)
        job = queued_job(fabrique, session)

        assert await worker.run(job) is True

        assert job_state(fabrique, job)["state"] == "done"
        assert posed_plan(fabrique, session) == expected

    async def test_nothing_to_take_returns_false(self, worker: PlanWorker) -> None:
        assert await worker.run(uuid4()) is False

    async def test_a_menu_without_a_plan_gets_its_reason(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        household = one(fabrique, "select household_id from public.cook_session where id = %s", session)
        add_to_menu(fabrique, session, two_pots(fabrique, household["household_id"]), servings=2, position=0)
        expected = expected_plan(fabrique, session)

        await worker.run(queued_job(fabrique, session))

        assert expected["no_plan_reason"] == "proved_impossible"
        assert posed_plan(fabrique, session) == expected

    async def test_ten_households_at_once_all_get_their_plan_on_the_first_attempt(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        """La charge : dix foyers à la fois, chacun calculé du premier coup, aucun repris ni abandonné."""
        jobs = [queued_job(fabrique, kitchen(fabrique, recipes=2, steps=8)) for _ in range(10)]

        assert await asyncio.gather(*(worker.run(job) for job in jobs)) == [True] * 10

        for job in jobs:
            assert one(fabrique, "select state, attempts from public.cook_job where id = %s", job) == {
                "state": "done",
                "attempts": 1,
            }

    async def test_a_job_is_taken_only_when_a_process_is_free(
        self, fabrique: Fabrique, base: Base, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Un travail qui attend sa place reste en attente : son foyer n'a aucun travail en cours."""
        monkeypatch.setattr(plan_worker, "usable_cpus", lambda: 1)
        worker = PlanWorker(base)
        first, second = (queued_job(fabrique, kitchen(fabrique, **HEAVY)) for _ in range(2))
        try:
            running = asyncio.create_task(worker.run(first))
            await until(lambda: job_state(fabrique, first)["state"] == "running")
            waiting = asyncio.create_task(worker.run(second))
            await asyncio.sleep(0.5)

            assert job_state(fabrique, second)["state"] == "queued"
            assert await running is True
            assert await waiting is True
        finally:
            await worker.close()
        assert job_state(fabrique, second)["state"] == "done"


class TestFailures:
    async def test_a_menu_over_the_size_limit_fails_too_big(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        session = kitchen(fabrique, recipes=1, steps=MAX_PLAN_STEPS + 1)
        job = queued_job(fabrique, session)

        await worker.run(job)

        assert failure(fabrique, job) == ("failed", "trop_gros")
        assert plans_of(fabrique, session) == []

    async def test_a_step_without_minutes_fails_as_invalid_input(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        session = kitchen(fabrique)
        fabrique.admin.execute(
            "update public.recipe_step set duration_min = null where recipe_id ="
            " (select recipe_id from public.cook_session_recipe where session_id = %s) and ordinal = 2",
            (session,),
        )
        job = queued_job(fabrique, session)

        await worker.run(job)

        assert failure(fabrique, job) == ("failed", "entree_invalide")

    async def test_a_session_without_cooks_fails_as_invalid_input(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        job = queued_job(fabrique, kitchen(fabrique, cooks=0))

        await worker.run(job)

        assert failure(fabrique, job) == ("failed", "entree_invalide")

    async def test_a_computation_over_the_guard_fails_too_long(
        self, fabrique: Fabrique, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(plan_worker, "JOB_MAX_S", 0.2)
        job = queued_job(fabrique, kitchen(fabrique, **HEAVY))

        await worker.run(job)

        assert failure(fabrique, job) == ("failed", "calcul_trop_long")

    async def test_inputs_changed_during_the_computation_supersede_the_job(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        session = kitchen(fabrique, **HEAVY)
        job = queued_job(fabrique, session)
        running = asyncio.create_task(worker.run(job))
        await until(lambda: job_state(fabrique, job)["state"] == "running")

        fabrique.admin.execute(
            "update public.cook_session set inputs_epoch = inputs_epoch + 1 where id = %s", (session,)
        )
        await running

        assert job_state(fabrique, job)["state"] == "superseded"
        assert plans_of(fabrique, session) == []


class TestComputationProcess:
    @pytest.mark.serie("mesure une durée")
    async def test_the_event_loop_keeps_answering_during_a_computation(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        job = queued_job(fabrique, kitchen(fabrique, **HEAVY))
        started = time.monotonic()
        running = asyncio.create_task(worker.run(job))
        longest_gap, last = 0.0, time.monotonic()
        while not running.done():
            await asyncio.sleep(0.02)
            now = time.monotonic()
            longest_gap, last = max(longest_gap, now - last), now
        await running

        assert time.monotonic() - started > 1.5
        assert longest_gap < 0.5

    async def test_the_lease_is_renewed_while_the_computation_runs(
        self, fabrique: Fabrique, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(plan_worker, "RENEW_EVERY_S", 0.3)
        job = queued_job(fabrique, kitchen(fabrique, **HEAVY))
        running = asyncio.create_task(worker.run(job))
        await until(lambda: job_state(fabrique, job)["state"] == "running")
        first = locked_until(fabrique, job)

        await until(lambda: locked_until(fabrique, job) != first)

        assert job_state(fabrique, job)["state"] == "running"
        await running

    async def test_a_killed_computation_is_taken_again_once_its_lease_expires_and_gives_the_same_plan(
        self, fabrique: Fabrique, worker: PlanWorker
    ) -> None:
        session = kitchen(fabrique, **HEAVY)
        expected = expected_plan(fabrique, session)
        job = queued_job(fabrique, session)
        earlier = set(multiprocessing.active_children())
        running = asyncio.create_task(worker.run(job))
        await until(lambda: bool(set(multiprocessing.active_children()) - earlier))
        await asyncio.sleep(0.5)

        for child in set(multiprocessing.active_children()) - earlier:
            assert child.pid is not None
            os.kill(child.pid, signal.SIGKILL)
        assert await running is True

        assert job_state(fabrique, job)["state"] == "running"
        fabrique.admin.execute(
            "update public.cook_job set locked_until = now() - interval '1 second' where id = %s", (job,)
        )
        assert await worker.run(job) is True
        assert job_state(fabrique, job)["state"] == "done"
        assert posed_plan(fabrique, session) == expected
