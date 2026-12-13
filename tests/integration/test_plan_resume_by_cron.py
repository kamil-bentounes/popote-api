"""La reprise des travaux du plan : `pg_cron` réveille l'API quand un travail est dû, la route interne vide la
file, une purge retire les travaux finis.

Le réveil regarde toute la base : chaque test du réveil tourne dans une transaction annulée, en lecture
répétable (les passes que le vrai `pg_cron` de la pile écrit pendant ce temps n'y paraissent pas), vidée
des travaux dus et des passes. La requête de `pg_net` reste dans sa file, annulée avec la transaction :
rien ne part.
"""

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from secrets import token_hex
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import job_state, one, ready_session, running_job
from test_plan_worker import expected_plan, kitchen, posed_plan

from popote_api.config import Settings
from popote_api.infra.db import Base
from popote_api.infra.plan_worker import PlanWorker
from popote_api.main import create_app
from popote_api.security import signature

pytestmark = [pytest.mark.integration, pytest.mark.serie("vide et relit les passes du réveil des travaux")]

ROUTE = "/internal/cooking/jobs/resume"
SECRET = token_hex(32)
URL = "http://127.0.0.1:9"

Connection = psycopg.Connection[tuple[object, ...]]


@pytest.fixture
def quiet(fabrique: Fabrique) -> Iterator[Connection]:
    """L'administrateur en transaction annulée, sans travail dû ni passe, avec l'adresse et le secret."""
    admin = fabrique.admin
    with admin.transaction(force_rollback=True):
        admin.execute("set transaction isolation level repeatable read")
        admin.execute("set local lock_timeout = '2s'")
        admin.execute("delete from public.cook_job where state in ('queued', 'running')")
        admin.execute("delete from private.cook_job_wakeup")
        admin.execute("delete from vault.secrets where name in ('popote_api_url', 'popote_internal_secret')")
        admin.execute("select vault.create_secret(%s, 'popote_api_url')", (URL + "/",))
        admin.execute("select vault.create_secret(%s, 'popote_internal_secret')", (SECRET,))
        yield admin


def wake_up(admin: Connection) -> None:
    admin.execute("select private.cuisiner_reveille_les_travaux()")


def calls(admin: Connection) -> list[tuple[Any, ...]]:
    """Les requêtes que `pg_net` a en file pour la route de la reprise."""
    return admin.execute(
        "select method::text, url, headers, body from net.http_request_queue where url = %s order by id",
        (URL + ROUTE,),
    ).fetchall()


def passes(admin: Connection) -> list[tuple[Any, ...]]:
    return admin.execute(
        "select outcome, request_id is not null, error_code from private.cook_job_wakeup order by id"
    ).fetchall()


def job(fabrique: Fabrique, session: UUID, **columns: object) -> UUID:
    """Un travail de la session, `queued` par défaut ; les colonnes données remplacent les défauts."""
    values: dict[str, object] = {"id": uuid4(), "kind": "plan", "inputs_epoch": 0} | columns
    fabrique.admin.execute(
        f"insert into public.cook_job (session_id, household_id, {', '.join(values)})"  # noqa: S608 : des noms de colonnes fixes
        f" select s.id, s.household_id, {', '.join(['%s'] * len(values))}"
        " from public.cook_session s where s.id = %s",
        (*values.values(), session),
    )
    return UUID(str(values["id"]))


def session(fabrique: Fabrique) -> UUID:
    return ready_session(fabrique, fabrique.foyer())


def answered(admin: Connection, status: int, minutes_ago: int) -> None:
    """Une passe d'il y a `minutes_ago` minutes, dont `pg_net` a reçu la réponse `status`."""
    response = admin.execute(
        "insert into net._http_response (id, status_code, timed_out, created)"
        " values ((select coalesce(max(id), 0) + 1000000 from net._http_response), %s, false, now())"
        " returning id",
        (status,),
    ).fetchone()
    assert response is not None
    called(admin, minutes_ago, response[0])


def called(admin: Connection, minutes_ago: int, request: object = 987654321) -> None:
    """Une passe d'il y a `minutes_ago` minutes ; sans réponse de `pg_net` par défaut."""
    admin.execute(
        "insert into private.cook_job_wakeup (called_at, outcome, request_id)"
        " values (now() - make_interval(mins => %s), 'appelee', %s)",
        (minutes_ago, request),
    )


class TestTheWakeUp:
    def test_nothing_due_calls_nothing_and_leaves_no_pass(self, quiet: Connection) -> None:
        wake_up(quiet)

        assert calls(quiet) == []
        assert passes(quiet) == []

    def test_a_queued_job_calls_the_signed_route_once(self, fabrique: Fabrique, quiet: Connection) -> None:
        job(fabrique, session(fabrique))

        wake_up(quiet)

        ((method, url, headers, body),) = calls(quiet)
        assert (method, url, body) == ("POST", URL + ROUTE, b"{}")
        assert headers["Content-Type"] == "application/json"
        read = signature.lit_l_en_tete(headers[signature.EN_TETE], datetime.now(UTC).timestamp())
        signature.verifie([SECRET.encode()], read, "POST", ROUTE.encode(), body)
        assert passes(quiet) == [("appelee", True, None)]

    def test_a_running_job_within_its_lease_is_not_due(self, fabrique: Fabrique, quiet: Connection) -> None:
        running_job(fabrique, session(fabrique))

        wake_up(quiet)

        assert calls(quiet) == []

    def test_a_running_job_whose_lease_has_expired_is_due(
        self, fabrique: Fabrique, quiet: Connection
    ) -> None:
        running = running_job(fabrique, session(fabrique))
        quiet.execute("update public.cook_job set locked_until = now() where id = %s", (running,))

        wake_up(quiet)

        assert len(calls(quiet)) == 1

    def test_a_queued_job_waiting_behind_its_household_running_job_is_not_due(
        self, fabrique: Fabrique, quiet: Connection
    ) -> None:
        """Comme la prise : un foyer n'a qu'un travail en cours, le suivant attend qu'il finisse."""
        cooking = session(fabrique)
        running_job(fabrique, cooking)
        job(fabrique, cooking, kind="replan")

        wake_up(quiet)

        assert calls(quiet) == []

    def test_a_second_wake_up_within_55_seconds_calls_nothing(
        self, fabrique: Fabrique, quiet: Connection
    ) -> None:
        job(fabrique, session(fabrique))
        answered(quiet, 200, minutes_ago=0)

        wake_up(quiet)

        assert calls(quiet) == []

    @pytest.mark.parametrize(
        ("status", "minutes_ago", "expected_calls"),
        [
            pytest.param(503, 2, 0, id="refusee-il-y-a-2-min"),
            pytest.param(None, 2, 0, id="sans-reponse-il-y-a-2-min"),
            pytest.param(503, 4, 0, id="refusee-il-y-a-4-min"),
            pytest.param(503, 5, 1, id="refusee-il-y-a-5-min"),
            pytest.param(None, 6, 1, id="sans-reponse-il-y-a-6-min"),
            pytest.param(200, 1, 1, id="acceptee-il-y-a-1-min"),
        ],
    )
    def test_after_a_call_that_did_not_get_200_it_waits_five_minutes(
        self, fabrique: Fabrique, quiet: Connection, status: int | None, minutes_ago: int, expected_calls: int
    ) -> None:
        job(fabrique, session(fabrique))
        if status is None:
            called(quiet, minutes_ago)
        else:
            answered(quiet, status, minutes_ago)

        wake_up(quiet)

        assert len(calls(quiet)) == expected_calls

    def test_without_its_secrets_nothing_is_called_and_the_pass_says_so(
        self, fabrique: Fabrique, quiet: Connection
    ) -> None:
        job(fabrique, session(fabrique))
        quiet.execute("delete from vault.secrets where name = 'popote_internal_secret'")

        wake_up(quiet)

        assert calls(quiet) == []
        assert passes(quiet) == [("sans_secret", False, None)]

    def test_a_failed_call_keeps_its_code_without_raising(
        self, fabrique: Fabrique, quiet: Connection
    ) -> None:
        job(fabrique, session(fabrique))
        quiet.execute("delete from vault.secrets where name = 'popote_api_url'")
        quiet.execute("select vault.create_secret('pas une adresse', 'popote_api_url')")

        wake_up(quiet)

        assert passes(quiet) == [("erreur", False, "XX000")]

    def test_the_wake_up_runs_every_minute(self, fabrique: Fabrique) -> None:
        row = fabrique.admin.execute(
            "select schedule, command from cron.job where jobname = 'cuisiner-travaux-reveil'"
        ).fetchone()
        assert row == ("* * * * *", "select private.cuisiner_reveille_les_travaux()")


class TestThePurge:
    def test_finished_jobs_leave_after_seven_days(self, fabrique: Fabrique, quiet: Connection) -> None:
        cooking = session(fabrique)
        old = [
            job(fabrique, cooking, state="failed", error_code="trop_gros", finished_at=days_ago(quiet, 8)),
            job(fabrique, cooking, state="superseded", finished_at=days_ago(quiet, 7.01)),
        ]
        recent = job(
            fabrique, cooking, state="failed", error_code="trop_gros", finished_at=days_ago(quiet, 6.99)
        )
        waiting = job(fabrique, cooking, created_at=days_ago(quiet, 30))

        purge(quiet)

        assert remaining(quiet, [*old, recent, waiting]) == {recent, waiting}

    def test_wake_up_passes_leave_after_thirty_days(self, quiet: Connection) -> None:
        for minutes_ago in (30 * 24 * 60 + 1, 30 * 24 * 60 - 1):
            called(quiet, minutes_ago)

        purge(quiet)

        kept = quiet.execute("select now() - called_at from private.cook_job_wakeup").fetchall()
        assert kept == [(timedelta(days=30, minutes=-1),)]

    def test_a_job_locked_elsewhere_is_skipped_not_waited_for(self, fabrique: Fabrique) -> None:
        finished = job(
            fabrique, session(fabrique), state="superseded", finished_at=datetime(2026, 1, 1, tzinfo=UTC)
        )
        with connecte(DSN_ADMIN) as other:
            other.execute("select 1 from public.cook_job where id = %s for update", (finished,))
            with fabrique.admin.transaction(force_rollback=True):
                fabrique.admin.execute("set local lock_timeout = '1s'")
                purge(fabrique.admin)
                assert remaining(fabrique.admin, [finished]) == {finished}

    def test_the_purge_runs_every_night(self, fabrique: Fabrique) -> None:
        row = fabrique.admin.execute(
            "select schedule, command from cron.job where jobname = 'cuisiner-travaux-purge'"
        ).fetchone()
        assert row == ("31 3 * * *", "select private.cuisiner_purge_les_travaux()")


def days_ago(admin: Connection, days: float) -> object:
    row = admin.execute("select now() - make_interval(secs => %s * 86400)", (days,)).fetchone()
    assert row is not None
    return row[0]


def purge(admin: Connection) -> None:
    admin.execute("select private.cuisiner_purge_les_travaux()")


def remaining(admin: Connection, jobs: list[UUID]) -> set[UUID]:
    rows = admin.execute("select id from public.cook_job where id = any(%s)", (jobs,)).fetchall()
    return {UUID(str(row[0])) for row in rows}


class TestTheRoute:
    async def test_the_signed_route_resumes_a_job_whose_lease_has_expired(
        self, fabrique: Fabrique, base: Base
    ) -> None:
        """De bout en bout, comme `pg_net` l'appelle : le travail échu est repris et son plan posé.

        La route vide toute la file de la pile : un travail dû d'un autre test serait calculé aussi."""
        cooking = kitchen(fabrique, recipes=2)
        expected = expected_plan(fabrique, cooking)
        expired = running_job(fabrique, cooking)
        fabrique.admin.execute("update public.cook_job set locked_until = now() where id = %s", (expired,))
        app = create_app(
            Settings.model_validate({"env": "local", "json_logs": False, "internal_secret": SECRET})
        )
        app.state.base = base
        app.state.plan_worker = worker = PlanWorker(base)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(ROUTE, content=b"{}", headers=signed(b"{}"))
        finally:
            await worker.close()

        assert (response.status_code, response.json()) == (200, {"draining": 0})
        assert job_state(fabrique, expired)["state"] == "done"
        assert one(fabrique, "select attempts from public.cook_job where id = %s", expired) == {"attempts": 2}
        assert posed_plan(fabrique, cooking) == expected


def signed(body: bytes) -> dict[str, str]:
    value = signature.signe(SECRET.encode(), "POST", ROUTE.encode(), body, int(time.time()))
    return {signature.EN_TETE: value, "Content-Type": "application/json"}
