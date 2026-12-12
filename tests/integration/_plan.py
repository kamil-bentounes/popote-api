"""Les appels du travailleur des plans et leurs préparations, communs aux tests des travaux et de la pose."""

import time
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
