"""La prise et le bail des travaux du plan (0337), comme le travailleur, `popote_api`, les appelle."""

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_API, connecte
from _fabrique import Fabrique
from psycopg import errors

pytestmark = pytest.mark.integration

LEASE_S = 90
LIVE = timedelta(seconds=LEASE_S)
SHORT = timedelta(seconds=5)
EXPIRED = timedelta(seconds=-1)


def ready_session(fabrique: Fabrique, household: UUID) -> UUID:
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 4, current_date)",
        (session, household),
    )
    fabrique.admin.execute("update public.cook_session set state = 'ready' where id = %s", (session,))
    return session


def add_job(
    fabrique: Fabrique,
    household: UUID,
    *,
    created_at: datetime | None = None,
    lease_left: timedelta | None = None,
    attempts: int = 0,
) -> UUID:
    """Un travail en attente, ou en cours quand il lui reste `lease_left` de bail (négatif : échu)."""
    job = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch, state, attempts,"
        " locked_until, created_at) values (%s, %s, %s, 'plan', 0, %s, %s, now() + %s, coalesce(%s, now()))",
        (
            job,
            ready_session(fabrique, household),
            household,
            "queued" if lease_left is None else "running",
            attempts,
            lease_left,
            created_at,
        ),
    )
    return job


def as_worker(sql: str, *parameters: object) -> Any:
    """Un appel du travailleur, qui n'attend pas un verrou plus de 2 s : une attente imprévue échoue."""
    with connecte(DSN_API) as connection:
        connection.execute("set local lock_timeout = '2s'")
        row = connection.execute(sql, parameters).fetchone()
        connection.commit()
    assert row is not None
    return row[0]


def take(job: UUID | None = None, lease_s: int = LEASE_S) -> dict[str, Any] | None:
    taken: dict[str, Any] | None = as_worker("select public.cuisiner_prend_un_travail(%s, %s)", job, lease_s)
    return taken


def renew(job: UUID, attempt: int) -> bool:
    return bool(as_worker("select public.cuisiner_renouvelle_le_bail(%s, %s, %s)", job, attempt, LEASE_S))


def abandon(job: UUID, attempt: int, code: str) -> bool:
    return bool(as_worker("select public.cuisiner_abandonne_le_travail(%s, %s, %s)", job, attempt, code))


def job_row(fabrique: Fabrique, job: UUID) -> dict[str, Any]:
    cursor = fabrique.admin.execute(
        "select state, attempts, error_code, finished_at is not null as finished,"
        " extract(epoch from locked_until - now())::int as lease_left_s from public.cook_job where id = %s",
        (job,),
    )
    names = [column.name for column in cursor.description or []]
    row = cursor.fetchone()
    assert row is not None
    return dict(zip(names, row, strict=True))


def failed(attempts: int, code: str) -> dict[str, Any]:
    return {
        "state": "failed",
        "attempts": attempts,
        "error_code": code,
        "finished": True,
        "lease_left_s": None,
    }


class TestTake:
    def test_it_takes_a_queued_job_for_one_attempt_and_one_lease(self, fabrique: Fabrique) -> None:
        household = fabrique.foyer()
        job = add_job(fabrique, household)
        session = fabrique.admin.execute("select session_id from public.cook_job where id = %s", (job,))
        session_id = session.fetchone()
        assert session_id is not None

        assert take(job) == {
            "id": str(job), "session_id": str(session_id[0]), "kind": "plan", "inputs_epoch": 0, "attempt": 1,
        }  # fmt: skip
        row = job_row(fabrique, job)
        assert LEASE_S - 5 <= row.pop("lease_left_s") <= LEASE_S
        assert row == {"state": "running", "attempts": 1, "error_code": None, "finished": False}

    def test_a_job_under_a_live_lease_is_not_taken_again(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer())
        take(job)

        assert take(job) is None
        assert job_row(fabrique, job)["attempts"] == 1

    def test_an_expired_lease_is_taken_again_for_one_more_attempt(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer(), lease_left=EXPIRED, attempts=1)

        taken = take(job)

        assert taken is not None
        assert taken["attempt"] == 2
        assert job_row(fabrique, job)["lease_left_s"] >= LEASE_S - 5

    def test_a_job_that_expired_on_its_third_attempt_is_abandoned_not_taken(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer(), lease_left=EXPIRED, attempts=3)

        assert take(job) is None
        assert job_row(fabrique, job) == failed(3, "calcul_abandonne")

    @pytest.mark.parametrize("lease_left", [None, EXPIRED])
    def test_a_job_whose_session_inputs_changed_is_superseded_not_taken(
        self, fabrique: Fabrique, lease_left: timedelta | None
    ) -> None:
        job = add_job(
            fabrique, fabrique.foyer(), lease_left=lease_left, attempts=0 if lease_left is None else 1
        )
        fabrique.admin.execute(
            "update public.cook_session s set inputs_epoch = 1 from public.cook_job j"
            " where j.id = %s and s.id = j.session_id",
            (job,),
        )

        assert take(job) is None
        row = job_row(fabrique, job)
        assert (row["state"], row["finished"], row["lease_left_s"]) == ("superseded", True, None)

    def test_a_household_runs_one_job_at_a_time(self, fabrique: Fabrique) -> None:
        household = fabrique.foyer()
        add_job(fabrique, household, lease_left=LIVE, attempts=1)
        waiting = add_job(fabrique, household)

        assert take(waiting) is None
        assert job_row(fabrique, waiting)["state"] == "queued"

    def test_the_oldest_job_of_a_household_with_nothing_running_goes_first(self, fabrique: Fabrique) -> None:
        busy = fabrique.foyer()
        add_job(fabrique, busy, lease_left=LIVE, attempts=1)
        add_job(fabrique, busy, created_at=datetime(2000, 1, 1, tzinfo=UTC))
        fair = add_job(fabrique, fabrique.foyer(), created_at=datetime(2000, 1, 2, tzinfo=UTC))
        add_job(fabrique, fabrique.foyer(), created_at=datetime(2000, 1, 3, tzinfo=UTC))

        taken = take()

        assert taken is not None
        assert taken["id"] == str(fair)

    def test_two_workers_never_take_the_same_job(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer())
        with connecte(DSN_API) as first:
            held = first.execute("select public.cuisiner_prend_un_travail(%s, %s)", (job, LEASE_S)).fetchone()
            assert held is not None
            assert isinstance(held[0], dict)
            assert held[0]["id"] == str(job)

            assert take(job) is None
            first.commit()
        assert job_row(fabrique, job)["attempts"] == 1

    def test_two_workers_never_run_two_jobs_of_one_household(self, fabrique: Fabrique) -> None:
        household = fabrique.foyer()
        first_job = add_job(fabrique, household)
        second_job = add_job(fabrique, household)
        second_taken: list[dict[str, Any] | None] = []

        with connecte(DSN_API) as first:
            first.execute("select public.cuisiner_prend_un_travail(%s, %s)", (first_job, LEASE_S))
            second = threading.Thread(target=lambda: second_taken.append(take(second_job)))
            second.start()
            wait_until_blocked(fabrique, "cuisiner_prend_un_travail")
            first.commit()
        second.join(timeout=10)

        assert second_taken == [None]
        assert job_row(fabrique, second_job)["state"] == "queued"

    @pytest.mark.parametrize("lease_s", [9, 301, None])
    def test_the_lease_lasts_10_to_300_seconds(self, lease_s: int | None) -> None:
        with pytest.raises(errors.InvalidParameterValue):
            take(None, lease_s)  # type: ignore[arg-type]


class TestLease:
    def test_the_worker_of_the_current_attempt_renews_its_lease(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer(), lease_left=SHORT, attempts=2)

        assert renew(job, 2) is True
        assert job_row(fabrique, job)["lease_left_s"] >= LEASE_S - 5

    def test_a_worker_whose_attempt_was_taken_over_cannot_renew(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer(), lease_left=SHORT, attempts=2)

        assert renew(job, 1) is False
        assert job_row(fabrique, job)["lease_left_s"] <= 5

    def test_a_superseded_job_is_not_renewed(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer(), lease_left=SHORT, attempts=1)
        fabrique.admin.execute(
            "update public.cook_job set state = 'superseded', locked_until = null, finished_at = now()"
            " where id = %s",
            (job,),
        )

        assert renew(job, 1) is False
        assert job_row(fabrique, job)["state"] == "superseded"


class TestAbandon:
    def test_the_worker_reports_a_failure_with_its_code(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer(), lease_left=LIVE, attempts=1)

        assert abandon(job, 1, "calcul_trop_long") is True
        assert job_row(fabrique, job) == failed(1, "calcul_trop_long")

    def test_a_worker_whose_attempt_was_taken_over_reports_nothing(self, fabrique: Fabrique) -> None:
        job = add_job(fabrique, fabrique.foyer(), lease_left=LIVE, attempts=2)

        assert abandon(job, 1, "calcul_trop_long") is False
        assert job_row(fabrique, job)["state"] == "running"

    @pytest.mark.parametrize("code", ["calcul_abandonne", "boom", None])
    def test_only_the_worker_codes_are_accepted(self, fabrique: Fabrique, code: str | None) -> None:
        job = add_job(fabrique, fabrique.foyer(), lease_left=LIVE, attempts=1)

        with pytest.raises(errors.InvalidParameterValue):
            abandon(job, 1, code)  # type: ignore[arg-type]


def wait_until_blocked(fabrique: Fabrique, function: str) -> None:
    """Attend qu'une autre connexion attende un verrou dans `function` : l'ordre du test en dépend."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        waiting = fabrique.admin.execute(
            "select count(*) from pg_stat_activity where wait_event_type = 'Lock' and query like %s",
            (f"%{function}%",),
        ).fetchone()
        if waiting and waiting[0]:
            return
        time.sleep(0.05)
    raise AssertionError(f"aucune connexion n'attend dans {function}")
