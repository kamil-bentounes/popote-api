"""Les appels du travailleur des plans et leurs préparations, communs aux tests des travaux, de la pose
et du travailleur."""

import time
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from _connexions import DSN_API, connecte
from _fabrique import Fabrique

LEASE_S = 90


def ready_session(fabrique: Fabrique, household: UUID) -> UUID:
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 4, current_date)",
        (session, household),
    )
    fabrique.admin.execute("update public.cook_session set state = 'ready' where id = %s", (session,))
    return session


def start_cooking(fabrique: Fabrique, session: UUID, at: datetime) -> None:
    """« C'est parti ! » sans ses étapes : la session en cuisine depuis `at`, son plan courant ancré à cette
    heure, comme au départ."""
    fabrique.admin.execute(
        "update public.cook_session set state = 'cooking', started_at = %s where id = %s", (at, session)
    )
    fabrique.admin.execute(
        "update public.cook_plan p set origin_at = %s from public.cook_session s"
        " where s.id = %s and p.id = s.current_plan_id",
        (at, session),
    )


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


def wait_until_blocked(fabrique: Fabrique, function: str, connections: int = 1) -> None:
    """Attend que `connections` autres connexions attendent un verrou dans `function` : l'ordre du test en
    dépend."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        waiting = fabrique.admin.execute(
            "select count(*) from pg_stat_activity where wait_event_type = 'Lock' and query like %s",
            (f"%{function}%",),
        ).fetchone()
        if waiting and waiting[0] >= connections:
            return
        time.sleep(0.05)
    raise AssertionError(f"moins de {connections} connexions attendent dans {function}")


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


def add_to_menu(fabrique: Fabrique, session: UUID, recipe: UUID, *, servings: int, position: int) -> None:
    fabrique.admin.execute(
        "insert into public.cook_session_recipe (session_id, recipe_id, servings, position)"
        " values (%s, %s, %s, %s)",
        (session, recipe, servings, position),
    )
