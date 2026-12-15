"""La reprise des travaux du plan, sans base : un vidage par processus, jamais plus, borné dans le temps,
et la route interne qui la lance ; le lancement d'un travail par la route qui le demande ou le lit ; le
nombre de processus, borné par le quota de CPU du conteneur."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import psycopg
import pytest
from _commun import reglages
from test_internes import SECRET, app_interne, appel, introuvable

from popote_api.infra import plan_worker
from popote_api.infra.db import Base
from popote_api.infra.plan_worker import PlanWorker, usable_cpus
from popote_api.main import build_routes, create_app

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


def machine(
    monkeypatch: pytest.MonkeyPatch, cgroup: Path, cpus: int, files: dict[str, str] | None = None
) -> None:
    """Une machine de `cpus` processeurs, et le cgroup de son conteneur fait de `files` (chemin → contenu)."""
    monkeypatch.setattr(os, "process_cpu_count", lambda: cpus)
    monkeypatch.setattr(plan_worker, "CGROUP", cgroup)
    for name, content in (files or {}).items():
        path = cgroup / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


@pytest.fixture
async def worker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[PlanWorker]:
    machine(monkeypatch, tmp_path, cpus=2)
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


def v1(quota: str) -> dict[str, str]:
    """Le quota d'un cgroup v1, sur une période de 100 ms."""
    return {"cpu/cpu.cfs_quota_us": f"{quota}\n", "cpu/cpu.cfs_period_us": "100000\n"}


class TestProcesses:
    @pytest.mark.parametrize(
        ("cpus", "files", "usable"),
        [
            (8, {}, 8),
            (8, {"cpu.max": "max 100000\n"}, 8),
            (8, {"cpu.max": "28000 100000\n"}, 1),
            (8, {"cpu.max": "150000 100000\n"}, 1),
            (8, {"cpu.max": "400000 100000\n"}, 4),
            (2, {"cpu.max": "400000 100000\n"}, 2),
            (8, v1("28000"), 1),
            (8, v1("300000"), 3),
            (8, v1("-1"), 8),
            (8, {"cpu.max": "\n"}, 8),
            (8, {"cpu.max": "28000 0\n"}, 8),
        ],
        ids=[
            "sans cgroup",
            "v2 sans quota",
            "v2 0,28 CPU",
            "v2 1,5 CPU",
            "v2 4 CPU",
            "v2 au-delà de la machine",
            "v1 0,28 CPU",
            "v1 3 CPU",
            "v1 sans quota",
            "v2 illisible",
            "v2 période nulle",
        ],
    )
    def test_the_usable_cpus_are_the_whole_cpus_of_the_quota_and_at_least_one(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cpus: int, files: dict[str, str], usable: int
    ) -> None:
        machine(monkeypatch, tmp_path, cpus, files)

        assert usable_cpus() == usable

    async def test_under_a_fraction_of_a_cpu_one_plan_is_computed_at_a_time(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """L'essai : 0,28 CPU sur une machine qui en montre 8. Deux calculs se partageraient 0,28 CPU et
        passeraient chacun la garde de JOB_MAX_S ; un seul à la fois, l'autre attend sa place."""
        machine(monkeypatch, tmp_path, cpus=8, files={"cpu.max": "28000 100000\n"})
        monkeypatch.setattr(plan_worker, "RESUME_WAIT_S", 0.2)
        worker = PlanWorker(cast(Base, None))
        queue = drains(worker, monkeypatch, Queue(jobs=5))
        try:
            assert await bounded(worker.resume()) == 0
        finally:
            await bounded(worker.close())

        assert (queue.left, queue.most_running) == (0, 1)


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
    build_routes(app)  # bâtir les routes au démarrage dépasse la borne, qui ne vise que la reprise et l'arrêt

    async def starts_then_stops() -> None:
        async with app.router.lifespan_context(app):
            assert await app.state.plan_worker.resume() == 2

    await bounded(starts_then_stops())

    assert (queue.cancelled, queue.running) == (2, 0)
