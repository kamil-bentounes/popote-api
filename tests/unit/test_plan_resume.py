"""La reprise des travaux du plan, sans base : un vidage par processus, jamais plus, borné dans le temps,
et la route interne qui la lance ; le lancement d'un travail par la route qui le demande ou le lit."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable
from contextlib import AsyncExitStack
from typing import cast
from uuid import UUID, uuid4

import psycopg
import pytest
from _commun import reglages
from test_internes import SECRET, app_interne, appel, introuvable

from popote_api.infra import plan_worker
from popote_api.infra.db import Base
from popote_api.infra.plan_worker import PlanWorker
from popote_api.main import create_app

ROUTE = "/internal/cooking/jobs/resume"
BOUND_S = 1


class Queue:
    """Un faux `run` : un appel prend un travail tant qu'il en reste ; `hold` le retient jusqu'à `release`."""

    def __init__(self, jobs: int, *, hold: bool = False) -> None:
        self.left = jobs
        self.hold = hold
        self.release = asyncio.Event()
        self.emptied = asyncio.Event()
        self.running = 0
        self.most_running = 0
        self.cancelled = 0
        self.taken: list[UUID | None] = []
        self.finished = asyncio.Event()

    async def run(self, job: UUID | None = None) -> bool:
        self.taken.append(job)
        if self.left == 0:
            self.emptied.set()
            return False
        self.left -= 1
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        try:
            await (self.release.wait() if self.hold else asyncio.sleep(0.01))
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.running -= 1
            self.finished.set()
        return True


@pytest.fixture
async def worker(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[PlanWorker]:
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    monkeypatch.setattr(plan_worker, "RESUME_WAIT_S", 0.2)
    worker = PlanWorker(cast(Base, None))
    try:
        yield worker
    finally:
        await bounded(worker.close())


async def bounded[T](call: Awaitable[T]) -> T:
    """Un appel qui ne rend pas la main échoue au lieu de bloquer la suite."""
    return await asyncio.wait_for(call, BOUND_S)


def drains(worker: PlanWorker, monkeypatch: pytest.MonkeyPatch, queue: Queue) -> Queue:
    monkeypatch.setattr(worker, "run", queue.run)
    return queue


class TestResume:
    async def test_it_drains_the_queue_with_one_drain_per_process(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=5))

        assert await bounded(worker.resume()) == 0

        assert (queue.left, queue.most_running) == (0, 2)

    async def test_a_resume_while_draining_starts_no_other_drain(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=5, hold=True))

        assert await bounded(worker.resume()) == 2
        assert await bounded(worker.resume()) == 2

        assert (queue.left, queue.most_running) == (3, 2)

    async def test_it_returns_after_its_wait_and_the_drains_go_on(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=3, hold=True))

        assert await bounded(worker.resume()) == 2

        queue.release.set()
        await bounded(queue.emptied.wait())
        assert queue.left == 0

    async def test_a_resume_after_the_queue_emptied_drains_again(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=1))
        assert await bounded(worker.resume()) == 0
        queue.left = 4

        assert await bounded(worker.resume()) == 0

        assert (queue.left, queue.most_running) == (0, 2)

    async def test_a_failing_drain_stops_and_logs_only_the_error_type(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        async def fails(job: UUID | None = None) -> bool:
            raise psycopg.OperationalError("connexion refusée pour mot-de-passe-secret")

        monkeypatch.setattr(worker, "run", fails)

        with caplog.at_level(logging.WARNING, logger=plan_worker.__name__):
            assert await bounded(worker.resume()) == 0

        assert "OperationalError" in caplog.text
        assert "secret" not in caplog.text

    async def test_close_cancels_the_drains(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=5, hold=True))
        assert await bounded(worker.resume()) == 2

        await bounded(worker.close())

        assert (queue.cancelled, queue.running) == (2, 0)


async def settled() -> None:
    """Laisse tourner les tâches lancées jusqu'à leur première attente."""
    for _ in range(5):
        await asyncio.sleep(0)


class TestStart:
    async def test_it_runs_the_job_without_waiting_for_it(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=1, hold=True))
        job = uuid4()

        await worker.start(job)
        await settled()

        assert (queue.taken, queue.running) == ([job], 1)

    async def test_a_job_still_running_here_is_not_started_twice(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=5, hold=True))
        job, other = uuid4(), uuid4()

        await worker.start(job)
        await worker.start(job)
        await worker.start(other)
        await settled()

        assert queue.taken == [job, other]

    async def test_a_finished_job_can_be_started_again(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=5))
        job = uuid4()
        await worker.start(job)
        await bounded(queue.finished.wait())
        await settled()

        await worker.start(job)
        await settled()

        assert queue.taken == [job, job]

    async def test_a_failing_job_logs_only_the_error_type(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        failed = asyncio.Event()

        async def fails(job: UUID | None = None) -> bool:
            failed.set()
            raise psycopg.OperationalError("connexion refusée pour mot-de-passe-secret")

        monkeypatch.setattr(worker, "run", fails)

        with caplog.at_level(logging.WARNING, logger=plan_worker.__name__):
            await worker.start(uuid4())
            await bounded(failed.wait())
            await settled()

        assert "OperationalError" in caplog.text
        assert "secret" not in caplog.text

    async def test_close_cancels_the_started_jobs(
        self, worker: PlanWorker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = drains(worker, monkeypatch, Queue(jobs=5, hold=True))
        await worker.start(uuid4())
        await worker.start(uuid4())
        await settled()

        await bounded(worker.close())

        assert (queue.cancelled, queue.running) == (2, 0)


class TestTheRoute:
    async def test_signed_it_resumes_and_answers_with_the_drains_still_running(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = app_interne()
        monkeypatch.setattr(plan_worker, "RESUME_WAIT_S", 0.05)
        queue = drains(app.state.plan_worker, monkeypatch, Queue(jobs=5, hold=True))
        try:
            retour = await appel(app, "POST", ROUTE, b"{}")
        finally:
            await bounded(app.state.plan_worker.close())

        assert (retour.status, retour.corps) == (200, b'{"draining":2}')
        assert queue.left == 3

    async def test_unsigned_it_answers_404_and_resumes_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = app_interne()
        queue = drains(app.state.plan_worker, monkeypatch, Queue(jobs=1))

        retour = await appel(app, "POST", ROUTE, b"{}", en_tetes={})

        assert introuvable(retour)
        assert queue.left == 1


async def test_the_shutdown_of_the_app_cancels_the_drains(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(reglages("local", internal_secret=SECRET))
    monkeypatch.setattr(plan_worker, "RESUME_WAIT_S", 0.05)
    queue = drains(app.state.plan_worker, monkeypatch, Queue(jobs=5, hold=True))

    async with AsyncExitStack() as stack:
        # Le démarrage bâtit les routes, plus long que la borne : seuls la reprise et l'arrêt sont bornés.
        await stack.enter_async_context(app.router.lifespan_context(app))
        assert await bounded(app.state.plan_worker.resume()) == 2
        await bounded(stack.aclose())

    assert (queue.cancelled, queue.running) == (2, 0)
