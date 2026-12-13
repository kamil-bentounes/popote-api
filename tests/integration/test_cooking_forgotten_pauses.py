"""La pause automatique des sessions oubliées (plan Cuisiner, voie session, S5b ; migration 0345).

La fonction parcourt toutes les sessions de la base : chaque session de test est datée de 2001, et l'heure
donnée aussi, pour ne jamais mettre en pause une session d'un autre banc de la pile partagée.
"""

import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN
from _fabrique import Fabrique

pytestmark = [pytest.mark.integration, pytest.mark.serie("modifie une tâche pg_cron commune")]

Row = tuple[object, ...]
NOW = datetime(2001, 1, 1, 12, tzinfo=UTC)
TWELVE_HOURS = timedelta(hours=12)
PAUSE = "select private.cuisiner_pause_les_oubliees(%s)"
JOB = "cuisiner-pause-des-oubliees"
PATHS = {
    "menu": [],
    "ready": ["ready"],
    "cooking": ["ready", "cooking"],
    "paused": ["ready", "cooking", "paused"],
    "to_store": ["ready", "cooking", "to_store"],
}


@pytest.fixture(autouse=True)
def scheduled_pass_stopped(fabrique: Fabrique) -> Iterator[None]:
    # La tâche planifiée passe à l'heure réelle : elle mettrait en pause les sessions de 2001 du test.
    row = fabrique.admin.execute("select jobid, active from cron.job where jobname = %s", (JOB,)).fetchone()
    assert row is not None
    job_id, active = row
    fabrique.admin.execute("select cron.alter_job(%s, active => false)", (job_id,))
    try:
        yield
    finally:
        fabrique.admin.execute("select cron.alter_job(%s, active => %s)", (job_id, active))


@pytest.fixture
def other_connection() -> Iterator[psycopg.Connection[Row]]:
    with psycopg.connect(DSN_ADMIN) as connection:
        yield connection


def session(
    fabrique: Fabrique,
    state: str,
    idle: timedelta,
    last_gesture: datetime | None = None,
    session_id: UUID | None = None,
) -> UUID:
    """Une session d'un foyer neuf, menée jusqu'à `state`, sans activité depuis `idle` à `NOW`."""
    session_id = session_id or uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 4, %s)",
        (session_id, fabrique.foyer(), NOW.date()),
    )
    for step in PATHS[state]:
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (step, session_id))
    fabrique.admin.execute(
        "update public.cook_session set last_activity_at = %s, last_gesture_at = %s where id = %s",
        (NOW - idle, last_gesture, session_id),
    )
    return session_id


def timer(fabrique: Fabrique, session_id: UUID, state: str, ends_at: datetime) -> None:
    fabrique.admin.execute(
        "insert into public.cook_timer (session_id, kind, minutes, started_at, ends_at, state, done_at)"
        " values (%s, 'custom', 10, %s, %s, %s, case when %s = 'done' then %s::timestamptz end)",
        (session_id, ends_at - timedelta(minutes=10), ends_at, state, state, ends_at),
    )


def pause(fabrique: Fabrique, now: datetime = NOW) -> int:
    row = fabrique.admin.execute(PAUSE, (now,)).fetchone()
    assert row is not None
    paused = row[0]
    assert isinstance(paused, int)
    return paused


def state_of(fabrique: Fabrique, session_id: UUID) -> object:
    row = fabrique.admin.execute(
        "select state from public.cook_session where id = %s", (session_id,)
    ).fetchone()
    assert row is not None
    return row[0]


def pauses_of(fabrique: Fabrique, session_id: UUID) -> list[Row]:
    return fabrique.admin.execute(
        "select from_at, to_at from public.cook_pause where session_id = %s", (session_id,)
    ).fetchall()


def wait_until_blocked(observer: psycopg.Connection[Row], running_pass: Future[int]) -> None:
    """Attend que la passe attende un verrou ; une passe finie ou trop lente fait échouer le test."""
    for _ in range(100):
        assert not running_pass.done(), running_pass.result()
        waiting = observer.execute(
            "select 1 from pg_stat_activity where wait_event_type = 'Lock' and query like %s",
            ("%cuisiner_pause_les_oubliees%",),
        ).fetchone()
        if waiting:
            return
        time.sleep(0.05)
    pytest.fail("la passe n'attend aucun verrou")


def test_a_session_cooking_without_gesture_for_twelve_hours_is_paused(fabrique: Fabrique) -> None:
    forgotten = session(fabrique, "cooking", TWELVE_HOURS)
    before = fabrique.admin.execute(
        "select version, last_activity_at from public.cook_session where id = %s", (forgotten,)
    ).fetchone()
    assert before is not None
    version, activity = before
    assert isinstance(version, int)

    assert pause(fabrique) == 1

    after = fabrique.admin.execute(
        "select state, version, last_activity_at from public.cook_session where id = %s", (forgotten,)
    ).fetchone()
    assert after == ("paused", version + 1, activity)
    assert pauses_of(fabrique, forgotten) == [(NOW, None)]


def test_a_session_idle_for_less_than_twelve_hours_keeps_cooking(fabrique: Fabrique) -> None:
    recent = session(fabrique, "cooking", TWELVE_HOURS - timedelta(minutes=1))

    assert pause(fabrique) == 0

    assert state_of(fabrique, recent) == "cooking"
    assert pauses_of(fabrique, recent) == []


@pytest.mark.parametrize(
    ("idle", "gesture_idle"),
    [(timedelta(days=1), timedelta(hours=1)), (timedelta(hours=1), timedelta(days=1))],
    ids=["recent_gesture", "recent_activity"],
)
def test_recent_activity_or_gesture_keeps_the_session_cooking(
    fabrique: Fabrique, idle: timedelta, gesture_idle: timedelta
) -> None:
    touched = session(fabrique, "cooking", idle, last_gesture=NOW - gesture_idle)

    assert pause(fabrique) == 0

    assert state_of(fabrique, touched) == "cooking"


@pytest.mark.parametrize("ends_in", [timedelta(hours=3), -timedelta(hours=1)], ids=["counting", "ringing"])
def test_a_running_timer_keeps_the_session_cooking(fabrique: Fabrique, ends_in: timedelta) -> None:
    # Une étape « sans toi » de plusieurs heures n'est pas un oubli.
    waiting = session(fabrique, "cooking", timedelta(hours=13))
    timer(fabrique, waiting, "running", NOW + ends_in)

    assert pause(fabrique) == 0

    assert state_of(fabrique, waiting) == "cooking"


@pytest.mark.parametrize("timer_state", ["done", "cancelled"])
def test_a_finished_timer_does_not_keep_the_session_cooking(fabrique: Fabrique, timer_state: str) -> None:
    forgotten = session(fabrique, "cooking", timedelta(hours=13))
    timer(fabrique, forgotten, timer_state, NOW - timedelta(hours=12, minutes=30))

    assert pause(fabrique) == 1

    assert state_of(fabrique, forgotten) == "paused"


@pytest.mark.parametrize("state", ["menu", "ready", "paused", "to_store"])
def test_only_a_cooking_session_is_paused(fabrique: Fabrique, state: str) -> None:
    other = session(fabrique, state, timedelta(days=3))

    assert pause(fabrique) == 0

    assert state_of(fabrique, other) == state
    assert pauses_of(fabrique, other) == []


def test_a_second_run_changes_nothing(fabrique: Fabrique) -> None:
    forgotten = session(fabrique, "cooking", timedelta(days=1))
    assert pause(fabrique) == 1

    assert pause(fabrique, NOW + timedelta(minutes=10)) == 0

    assert state_of(fabrique, forgotten) == "paused"
    assert pauses_of(fabrique, forgotten) == [(NOW, None)]


def test_a_locked_session_is_skipped_not_awaited(
    fabrique: Fabrique, other_connection: psycopg.Connection[Row]
) -> None:
    locked = session(fabrique, "cooking", timedelta(days=1))
    free = session(fabrique, "cooking", timedelta(days=1))
    other_connection.execute("select 1 from public.cook_session where id = %s for update", (locked,))
    fabrique.admin.execute("set statement_timeout = '2s'")
    try:
        assert pause(fabrique) == 1
    finally:
        fabrique.admin.execute("reset statement_timeout")
        other_connection.rollback()

    assert (state_of(fabrique, locked), state_of(fabrique, free)) == ("cooking", "paused")
    assert pause(fabrique, NOW + timedelta(minutes=10)) == 1
    assert state_of(fabrique, locked) == "paused"


def test_a_timer_committed_after_the_pass_began_keeps_the_session_cooking(
    fabrique: Fabrique, other_connection: psycopg.Connection[Row]
) -> None:
    # La passe lit ses sessions par paquets de dix (PL/pgSQL) : la onzième se verrouille bien après le
    # début de la lecture. La passe est retenue sur la première pause pendant qu'un geste pose un minuteur
    # sur la onzième.
    first_ten = [
        session(
            fabrique, "cooking", timedelta(days=1), session_id=UUID(f"00000000-0345-4000-8000-{rank:012d}")
        )
        for rank in range(10)
    ]
    eleventh = session(
        fabrique, "cooking", timedelta(days=1), session_id=UUID("ffffffff-0345-4000-8000-000000000000")
    )
    other_connection.execute("lock table public.cook_pause in share mode")
    with ThreadPoolExecutor(max_workers=1) as executor:
        running_pass = executor.submit(pause, fabrique)
        try:
            wait_until_blocked(other_connection, running_pass)
            with psycopg.connect(DSN_ADMIN, autocommit=True) as gesture:
                gesture.execute("set lock_timeout = '2s'")
                gesture.execute(
                    "insert into public.cook_timer (session_id, kind, minutes, started_at, ends_at)"
                    " values (%s, 'custom', 60, %s, %s)",
                    (eleventh, NOW, NOW + timedelta(hours=1)),
                )
        finally:
            other_connection.rollback()

        assert running_pass.result(timeout=10) == 10

    assert {state_of(fabrique, paused) for paused in first_ten} == {"paused"}
    assert state_of(fabrique, eleventh) == "cooking"


def test_the_pass_runs_every_ten_minutes_at_the_database_clock(fabrique: Fabrique) -> None:
    row = fabrique.admin.execute(
        "select schedule, command from cron.job where jobname = %s", (JOB,)
    ).fetchone()

    assert row == ("*/10 * * * *", "select private.cuisiner_pause_les_oubliees(public.maintenant())")
