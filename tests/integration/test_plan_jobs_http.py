"""`POST /api/v1/cooking-sessions/{id}/plans` et `GET …/plan-jobs/{job_id}` de bout en bout (spec § 10.1).

La demande met un travail en file et le lance après la validation ; la lecture qui le suit relance un travail
en file ou dont le bail est échu. Données inventées ; chaque cas a son foyer neuf.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import job_state, one, plans_of, ready_session, running_job, session_plan, wait_until_blocked
from test_plan_worker import kitchen, until

from popote_api.infra.db import Base
from popote_api.infra.plan_worker import PlanWorker
from popote_api.security import debit
from popote_api.security.debit import Politique

pytestmark = pytest.mark.integration

WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


class StartedJobs:
    """Le travailleur de l'application réduit à ce qu'on lui demande de lancer, et à ce qu'il en verrait."""

    def __init__(self, fabrique: Fabrique) -> None:
        self.fabrique = fabrique
        self.jobs: list[UUID] = []
        self.visible: list[bool] = []

    async def start(self, job: UUID) -> None:
        self.jobs.append(job)
        seen = self.fabrique.admin.execute("select from public.cook_job where id = %s", (job,)).fetchone()
        self.visible.append(seen is not None)


@pytest.fixture
def started(fabrique: Fabrique) -> StartedJobs:
    return StartedJobs(fabrique)


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch, started: StartedJobs) -> httpx.AsyncClient:
    app = application_de_test(base, monkeypatch)
    app.state.plan_worker = started
    return client_de(app)


@pytest.fixture
async def working_application(
    base: Base, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    app = application_de_test(base, monkeypatch)
    app.state.plan_worker = worker = PlanWorker(base)
    try:
        yield client_de(app)
    finally:
        await worker.close()


def member_of(fabrique: Fabrique, session: UUID) -> dict[str, str]:
    household = one(fabrique, "select household_id from public.cook_session where id = %s", session)
    return cookie(fabrique.session(fabrique.personne(household["household_id"]).id))


async def request_plan(
    application: httpx.AsyncClient,
    headers: dict[str, str],
    session: UUID,
    job: UUID,
    *,
    key: str | None = None,
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/plans",
        json={"job_id": str(job)},
        headers=headers | WRITE | {"Idempotency-Key": f'"{key or uuid4()}"'},
    )


async def read_job(
    application: httpx.AsyncClient, headers: dict[str, str], session: UUID, job: UUID
) -> httpx.Response:
    return await application.get(f"/api/v1/cooking-sessions/{session}/plan-jobs/{job}", headers=headers)


def location(session: UUID, job: UUID) -> str:
    return f"/api/v1/cooking-sessions/{session}/plan-jobs/{job}"


def jobs_of(fabrique: Fabrique, session: UUID) -> list[UUID]:
    rows = fabrique.admin.execute(
        "select id from public.cook_job where session_id = %s", (session,)
    ).fetchall()
    return [row[0] for row in rows]  # type: ignore[misc]


def queued(job: UUID) -> dict[str, Any]:
    return {"id": str(job), "state": "queued", "error_code": None, "plan_version": None}


class TestRequest:
    async def test_a_ready_session_gets_a_queued_job_at_its_location_started_after_the_answer(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        fabrique.admin.execute("update public.cook_session set inputs_epoch = 3 where id = %s", (session,))
        job = uuid4()

        response = await request_plan(application, member_of(fabrique, session), session, job)

        assert response.status_code == 202, response.text
        assert response.headers["Location"] == location(session, job)
        assert response.json() == queued(job)
        assert one(fabrique, "select inputs_epoch, kind from public.cook_job where id = %s", job) == {
            "inputs_epoch": 3,
            "kind": "plan",
        }
        assert started.jobs == [job]
        assert started.visible == [True]

    async def test_a_session_out_of_shopping_and_ready_is_refused_with_its_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        fabrique.admin.execute("update public.cook_session set state = 'cooking' where id = %s", (session,))

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "session_etat_incompatible"
        assert response.json()["state"] == "cooking"
        assert jobs_of(fabrique, session) == []
        assert started.jobs == []

    async def test_a_second_request_for_the_same_inputs_answers_with_the_job_in_progress(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        headers = member_of(fabrique, session)
        first = uuid4()
        await request_plan(application, headers, session, first)

        response = await request_plan(application, headers, session, uuid4())

        assert response.status_code == 202, response.text
        assert response.headers["Location"] == location(session, first)
        assert response.json() == queued(first)
        assert jobs_of(fabrique, session) == [first]
        assert started.jobs == [first, first]

    async def test_a_request_for_a_job_already_running_does_not_start_it_again(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 202, response.text
        assert response.json() == {
            "id": str(job),
            "state": "running",
            "error_code": None,
            "plan_version": None,
        }
        assert started.jobs == []

    async def test_a_request_for_a_job_past_its_lease_starts_it_again(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)
        fabrique.admin.execute("update public.cook_job set locked_until = now() where id = %s", (job,))

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 202, response.text
        assert started.jobs == [job]

    async def test_two_requests_at_once_make_one_job(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        headers = member_of(fabrique, session)

        responses = await asyncio.gather(
            *(request_plan(application, headers, session, uuid4()) for _ in range(2))
        )

        assert [response.status_code for response in responses] == [202, 202]
        [job] = jobs_of(fabrique, session)
        assert {response.headers["Location"] for response in responses} == {location(session, job)}

    async def test_the_same_key_replays_the_answer_without_starting_anything(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        headers = member_of(fabrique, session)
        job = uuid4()
        first = await request_plan(application, headers, session, job, key="plan-1")

        again = await request_plan(application, headers, session, job, key="plan-1")

        assert again.status_code == 202, again.text
        assert again.headers["Location"] == first.headers["Location"]
        assert again.json() == first.json()
        assert started.jobs == [job]

    async def test_the_same_job_sent_again_with_another_key_answers_with_it(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        headers = member_of(fabrique, session)
        job = uuid4()
        await request_plan(application, headers, session, job)

        again = await request_plan(application, headers, session, job)

        assert again.status_code == 202, again.text
        assert again.headers["Location"] == location(session, job)
        assert again.json() == queued(job)
        assert started.jobs == [job, job]

    async def test_without_a_key_nothing_is_queued(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())

        response = await application.post(
            f"/api/v1/cooking-sessions/{session}/plans",
            json={"job_id": str(uuid4())},
            headers=member_of(fabrique, session) | WRITE,
        )

        assert response.status_code == 400, response.text
        assert response.json()["code"] == "cle_idempotence_manquante"
        assert jobs_of(fabrique, session) == []

    async def test_a_job_id_taken_by_another_session_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        household = fabrique.foyer()
        first = ready_session(fabrique, household)
        second = ready_session(fabrique, household)
        headers = member_of(fabrique, first)
        job = uuid4()
        await request_plan(application, headers, first, job)

        response = await request_plan(application, headers, second, job)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "identifiant_pris"
        assert jobs_of(fabrique, second) == []
        assert started.jobs == [job]

    async def test_inputs_changed_while_the_request_waits_are_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        headers = member_of(fabrique, session)

        with connecte(DSN_ADMIN) as writer:
            writer.execute("select 1 from public.cook_session where id = %s for update", (session,))
            request = asyncio.create_task(request_plan(application, headers, session, uuid4()))
            await asyncio.to_thread(wait_until_blocked, fabrique, "cuisiner_demande_un_plan")
            writer.execute(
                "update public.cook_session set inputs_epoch = inputs_epoch + 1 where id = %s", (session,)
            )
        response = await request

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "entrees_perimees"
        assert jobs_of(fabrique, session) == []
        assert started.jobs == []

    async def test_a_session_deleted_while_the_request_waits_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        headers = member_of(fabrique, session)

        with connecte(DSN_ADMIN) as writer:
            writer.execute("select 1 from public.cook_session where id = %s for update", (session,))
            request = asyncio.create_task(request_plan(application, headers, session, uuid4()))
            await asyncio.to_thread(wait_until_blocked, fabrique, "cuisiner_demande_un_plan")
            writer.execute("delete from public.cook_session where id = %s", (session,))
        response = await request

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "session_introuvable"
        assert started.jobs == []

    @pytest.mark.parametrize("whose", ["another household", "nobody"])
    async def test_a_session_out_of_reach_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique, whose: str
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        target = session if whose == "another household" else uuid4()
        stranger = member_of(fabrique, ready_session(fabrique, fabrique.foyer()))

        response = await request_plan(application, stranger, target, uuid4())

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "session_introuvable"
        assert jobs_of(fabrique, session) == []


class TestRead:
    async def test_a_queued_job_is_read_and_started(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        headers = member_of(fabrique, session)
        job = uuid4()
        await request_plan(application, headers, session, job)

        response = await read_job(application, headers, session, job)

        assert response.status_code == 200, response.text
        assert response.json() == queued(job)
        assert started.jobs == [job, job]

    async def test_a_running_job_within_its_lease_is_read_without_starting_it(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)

        response = await read_job(application, member_of(fabrique, session), session, job)

        assert response.status_code == 200, response.text
        assert response.json()["state"] == "running"
        assert started.jobs == []

    async def test_a_running_job_past_its_lease_is_started_again(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)
        fabrique.admin.execute("update public.cook_job set locked_until = now() where id = %s", (job,))

        response = await read_job(application, member_of(fabrique, session), session, job)

        assert response.status_code == 200, response.text
        assert started.jobs == [job]

    async def test_a_failed_job_gives_its_reason_and_is_not_started(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)
        fabrique.admin.execute(
            "update public.cook_job set state = 'failed', error_code = 'trop_gros', locked_until = null,"
            " finished_at = now() where id = %s",
            (job,),
        )

        response = await read_job(application, member_of(fabrique, session), session, job)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "id": str(job),
            "state": "failed",
            "error_code": "trop_gros",
            "plan_version": None,
        }
        assert started.jobs == []

    @pytest.mark.parametrize("whose", ["another session", "another household", "nobody"])
    async def test_a_job_out_of_reach_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs, whose: str
    ) -> None:
        household = fabrique.foyer()
        session = ready_session(fabrique, household)
        job = running_job(fabrique, session)
        fabrique.admin.execute("update public.cook_job set locked_until = now() where id = %s", (job,))
        reader, target = {
            "another session": (ready_session(fabrique, household), job),
            "another household": (ready_session(fabrique, fabrique.foyer()), job),
            "nobody": (session, uuid4()),
        }[whose]
        path_session = session if whose == "another household" else reader

        response = await read_job(application, member_of(fabrique, reader), path_session, target)

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "travail_introuvable"
        assert started.jobs == []


class TestComputation:
    async def test_the_request_alone_gets_the_plan_computed_and_the_read_gives_its_version(
        self, working_application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        headers = member_of(fabrique, session)
        job = uuid4()

        await request_plan(working_application, headers, session, job)
        await until(lambda: job_state(fabrique, job)["state"] == "done")
        response = await read_job(working_application, headers, session, job)

        version = session_plan(fabrique, session)["plan_version"]
        assert response.json() == {
            "id": str(job),
            "state": "done",
            "error_code": None,
            "plan_version": version,
        }

    async def test_a_request_once_the_plan_is_current_answers_its_version_without_a_job(
        self, working_application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        headers = member_of(fabrique, session)
        job = uuid4()
        await request_plan(working_application, headers, session, job)
        await until(lambda: job_state(fabrique, job)["state"] == "done")

        response = await request_plan(working_application, headers, session, uuid4())

        assert response.status_code == 200, response.text
        assert "Location" not in response.headers
        assert response.json() == {"plan_version": session_plan(fabrique, session)["plan_version"]}
        assert jobs_of(fabrique, session) == [job]

    async def test_a_read_finishes_a_job_whose_lease_expired(
        self, working_application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        job = running_job(fabrique, session)
        fabrique.admin.execute("update public.cook_job set locked_until = now() where id = %s", (job,))

        await read_job(working_application, member_of(fabrique, session), session, job)

        await until(lambda: job_state(fabrique, job)["state"] == "done")

    async def test_a_hundred_and_fifty_requests_of_a_session_make_one_job_and_one_plan(
        self, working_application: httpx.AsyncClient, fabrique: Fabrique, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Cent cinquante écritures en une minute : au-delà des limites de débit, testées à part.
        monkeypatch.setattr(debit, "ECRITURE", Politique("write", 150, 60))
        monkeypatch.setattr(debit, "ECRITURE_PAR_ADRESSE", Politique("write", 150, 60))
        session = kitchen(fabrique)
        headers = member_of(fabrique, session)
        statuses: set[int] = set()

        for _ in range(15):
            batch = await asyncio.gather(
                *(request_plan(working_application, headers, session, uuid4()) for _ in range(10))
            )
            statuses |= {response.status_code for response in batch}
        [job] = jobs_of(fabrique, session)
        await until(lambda: job_state(fabrique, job)["state"] == "done")

        assert statuses <= {200, 202}
        assert len(plans_of(fabrique, session)) == 1
