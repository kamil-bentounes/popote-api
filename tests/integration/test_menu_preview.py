"""Le temps du menu proposé (spec Cuisiner § 6.2, « Le résumé ») : un calcul `preview` du vrai plan, sur le
menu affiché et les cuisiniers et appareils de la session, sinon de la dernière, que `GET …/plan-jobs/{id}`
rend.

Données inventées ; chaque cas a son foyer neuf, qui a dit « Plus jamais » à tout le catalogue. Une session
de trois parts reçoit un menu d'un plat : le classement en veut deux au moins à partir de quatre.
"""

import json
import threading
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import add_step, as_worker, one, take, wait_until_blocked
from test_menu_route import Kitchen, Member
from test_plan_jobs_http import StartedJobs

from popote_api.domain.plan.computation import compute
from popote_api.infra.db import Base
from popote_api.infra.plan_worker import PlanWorker

pytestmark = pytest.mark.integration

ANY_HASH = "0" * 64


@pytest.fixture
def kitchen(fabrique: Fabrique) -> Iterator[Kitchen]:
    built = Kitchen(fabrique)
    yield built
    built.clean()


@pytest.fixture
def started(fabrique: Fabrique) -> StartedJobs:
    return StartedJobs(fabrique)


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch, started: StartedJobs) -> httpx.AsyncClient:
    app = application_de_test(base, monkeypatch)
    app.state.plan_worker = started
    return client_de(app)


@pytest.fixture
async def worker(base: Base) -> AsyncIterator[PlanWorker]:
    worker = PlanWorker(base)
    try:
        yield worker
    finally:
        await worker.close()


def gratin(kitchen: Kitchen, fabrique: Fabrique, household: UUID, title: str = "Gratin") -> UUID:
    """Pour quatre : un geste de 10 minutes, puis 30 minutes au four."""
    recipe = kitchen.recipe(household, title, servings=4)
    add_step(fabrique, recipe, 1, load_type="actif", duration_min=10)
    add_step(fabrique, recipe, 2, load_type="passif", duration_min=30, appliance_type="four")
    return recipe


def crew(fabrique: Fabrique, session: UUID, cooks: int, appliances: dict[str, int]) -> None:
    for rank in range(1, cooks + 1):
        fabrique.admin.execute(
            "insert into public.cook_session_cook (session_id, display_name, rank, present)"
            " values (%s, %s, %s, true)",
            (session, f"Invité {rank}", rank),
        )
    fabrique.admin.execute(
        "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
        " select %s, a.code, coalesce((%s::jsonb ->> a.code)::int, a.default_capacity), %s::jsonb ? a.code"
        " from public.appliance_catalog a",
        (session, json.dumps(appliances), json.dumps(appliances)),
    )


def as_member(connection: psycopg.Connection[Any], person: UUID, sql: str, *parameters: object) -> Any:
    """Un appel comme la personne, sous `authenticated`, dans une transaction que l'appelant valide."""
    connection.execute(
        "select set_config('request.jwt.claims', %s, true)",
        (json.dumps({"sub": str(person), "role": "authenticated"}),),
    )
    connection.execute("set local role authenticated")
    row = connection.execute(sql, parameters).fetchone()
    assert row is not None
    return row[0]


def propose_as(member: Member, session: UUID, lines: list[tuple[UUID, int]], epoch: int = 0) -> Any:
    menu = json.dumps([{"recipe_id": str(recipe), "servings": servings} for recipe, servings in lines])
    with connecte(DSN_ADMIN) as connection:
        result = as_member(
            connection,
            member.person,
            "select public.cuisiner_propose_un_menu(%s, %s, %s)",
            session,
            epoch,
            menu,
        )
        connection.commit()
    return result


def preview_inputs(job: UUID) -> dict[str, Any]:
    """Les entrées que lirait le travailleur, qui prend le travail pour les lire, puis le laisse en échec."""
    taken = take(job)
    assert taken is not None
    read: dict[str, Any] = as_worker("select public.cuisiner_lit_les_entrees(%s, %s)", job, taken["attempt"])
    as_worker("select public.cuisiner_abandonne_le_travail(%s, %s, 'entree_invalide')", job, taken["attempt"])
    assert read["status"] == "ok", read
    return read["inputs"]  # type: ignore[no-any-return]


def preview(fabrique: Fabrique, job: UUID) -> dict[str, Any]:
    return one(
        fabrique,
        "select kind, state, menu_hash, preview_minutes, error_code from public.cook_job where id = %s",
        job,
    )


def previews(fabrique: Fabrique, session: UUID) -> dict[UUID, str]:
    rows = fabrique.admin.execute(
        "select id, state from public.cook_job where session_id = %s and kind = 'preview'", (session,)
    ).fetchall()
    return dict(rows)  # type: ignore[arg-type]


async def propose(
    application: httpx.AsyncClient, member: Member, session: UUID, **body: Any
) -> dict[str, Any]:
    response = await application.post(
        f"/api/v1/cooking-sessions/{session}/menu-proposals",
        json={"mode": "propose"} | body,
        headers=member.headers | {"Idempotency-Key": f'"{uuid4()}"'},
    )
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


async def test_a_proposed_menu_queues_the_computation_of_its_time_and_starts_it(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen, started: StartedJobs
) -> None:
    member = kitchen.member()
    gratin(kitchen, fabrique, member.household)
    session = kitchen.session(member.household, servings=3)

    menu = await propose(application, member, session)

    job = UUID(menu["summary"]["minutes_job_id"])
    assert menu["summary"]["minutes_two"] is None
    assert preview(fabrique, job) == {
        "kind": "preview", "state": "queued", "menu_hash": menu["menu_hash"], "preview_minutes": None,
        "error_code": None,
    }  # fmt: skip
    assert started.jobs == [job]
    assert started.visible == [True]


async def test_the_time_of_the_menu_is_the_time_of_the_plan_it_will_have(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen, worker: PlanWorker
) -> None:
    member = kitchen.member()
    gratin(kitchen, fabrique, member.household)
    gratin(kitchen, fabrique, member.household, "Lasagnes")
    session = kitchen.session(member.household, servings=8)
    crew(fabrique, session, 2, {"four": 1, "plaques": 2})
    menu = await propose(application, member, session)
    job = UUID(menu["summary"]["minutes_job_id"])

    assert await worker.run(job) is True
    read = await application.get(
        f"/api/v1/cooking-sessions/{session}/plan-jobs/{job}", headers=member.headers
    )
    confirmed = await application.post(
        f"/api/v1/cooking-sessions/{session}/menu-confirmations",
        json={"key": str(uuid4()), "menu_hash": menu["menu_hash"]},
        headers=member.headers | {"Idempotency-Key": f'"{uuid4()}"'},
    )
    assert confirmed.status_code == 200, confirmed.text
    inputs = one(fabrique, "select public.cuisiner_entrees_de_la_session(%s) as inputs", session)["inputs"]

    assert read.status_code == 200, read.text
    assert read.json() == {
        "id": str(job), "state": "done", "error_code": None, "plan_version": None,
        "minutes_two": compute(inputs)["finish_min"],
    }  # fmt: skip
    assert read.json()["minutes_two"] > 30


async def test_the_same_menu_shares_its_computation_and_gives_its_time_once_known(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    kitchen: Kitchen,
    started: StartedJobs,
    worker: PlanWorker,
) -> None:
    member = kitchen.member()
    gratin(kitchen, fabrique, member.household)
    session = kitchen.session(member.household, servings=3)
    first = await propose(application, member, session)
    job = UUID(first["summary"]["minutes_job_id"])
    await worker.run(job)

    again = await propose(application, member, session)

    assert again["summary"]["minutes_job_id"] == str(job)
    assert again["summary"]["minutes_two"] == preview(fabrique, job)["preview_minutes"] > 0
    assert started.jobs == [job]


async def test_another_menu_replaces_the_computation_still_waiting(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    for index in range(4):
        gratin(kitchen, fabrique, member.household, f"Plat {index}")
    session = kitchen.session(member.household, servings=10)
    first = await propose(application, member, session)

    other = await propose(application, member, session, mode="another", rank=first["rank"])

    replaced, waiting = UUID(first["summary"]["minutes_job_id"]), UUID(other["summary"]["minutes_job_id"])
    assert previews(fabrique, session) == {replaced: "superseded", waiting: "queued"}


async def test_the_time_is_computed_for_the_crew_of_the_session_else_the_last_one_else_the_household(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    fabrique.personne(member.household)
    recipe = gratin(kitchen, fabrique, member.household)
    session = kitchen.session(member.household, servings=3)
    catalog = dict(
        fabrique.admin.execute("select code, default_capacity from public.appliance_catalog").fetchall()  # type: ignore[arg-type]
    )

    alone = preview_inputs(UUID((await propose(application, member, session))["summary"]["minutes_job_id"]))
    last = kitchen.session(member.household, path=("ready", "cooking", "to_store", "stored"))
    crew(fabrique, last, 3, {"four": 2})
    fabrique.admin.execute(
        "update public.cook_session_cook set present = false, departed_at = now()"
        " where session_id = %s and rank = 3",
        (last,),
    )
    after_last = preview_inputs(
        UUID((await propose(application, member, session))["summary"]["minutes_job_id"])
    )
    crew(fabrique, session, 1, {"plaques": 2})
    own = preview_inputs(UUID((await propose(application, member, session))["summary"]["minutes_job_id"]))

    assert [(item["recipe_id"], item["servings"]) for item in own["menu"]] == [(str(recipe), 3)]
    assert [step["minutes"] for step in own["menu"][0]["recipe"]["steps"]] == [10, 30]
    assert (alone["cooks"], alone["appliances"]) == ([1, 2], catalog)
    assert (after_last["cooks"], after_last["appliances"]) == ([1, 2, 3], {"four": 2})
    assert (own["cooks"], own["appliances"]) == ([1], {"plaques": 2})


async def test_a_computation_whose_session_changed_before_it_ran_is_superseded(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen, worker: PlanWorker
) -> None:
    member = kitchen.member()
    gratin(kitchen, fabrique, member.household)
    session = kitchen.session(member.household, servings=3)
    job = UUID((await propose(application, member, session))["summary"]["minutes_job_id"])
    fabrique.admin.execute(
        "update public.cook_session set inputs_epoch = inputs_epoch + 1 where id = %s", (session,)
    )

    await worker.run(job)

    assert preview(fabrique, job)["state"] == "superseded"


async def test_a_menu_with_the_recipe_of_another_household_is_never_computed_from_it(
    fabrique: Fabrique, kitchen: Kitchen, worker: PlanWorker
) -> None:
    member, neighbour = kitchen.member(), kitchen.member()
    foreign = gratin(kitchen, fabrique, neighbour.household)
    session = kitchen.session(member.household, servings=4)

    result = propose_as(member, session, [(foreign, 4)])
    job = UUID(result["preview"]["id"])
    await worker.run(job)

    failed = preview(fabrique, job)
    assert (failed["state"], failed["error_code"], failed["preview_minutes"]) == (
        "failed",
        "entree_invalide",
        None,
    )


def test_a_menu_proposed_on_inputs_the_session_has_left_queues_nothing(
    fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    recipe = gratin(kitchen, fabrique, member.household)
    session = kitchen.session(member.household, servings=4)
    fabrique.admin.execute("update public.cook_session set inputs_epoch = 3 where id = %s", (session,))

    result = propose_as(member, session, [(recipe, 4)], epoch=2)

    assert result["status"] == "ok"
    assert result["preview"] is None
    assert previews(fabrique, session) == {}


def test_a_menu_that_no_plan_holds_is_done_without_a_time(fabrique: Fabrique, kitchen: Kitchen) -> None:
    member = kitchen.member()
    recipe = gratin(kitchen, fabrique, member.household)
    session = kitchen.session(member.household, servings=4)
    job = UUID(propose_as(member, session, [(recipe, 4)])["preview"]["id"])
    taken = take(job)
    assert taken is not None
    no_plan = {
        "version": "v", "chain_gap": 0, "leave_min": None, "finish_min": None, "sequential_min": None,
        "steps": [], "phrases": [], "bottleneck": None, "bounds": None, "no_plan_reason": "trop_serre",
    }  # fmt: skip

    posed = as_worker(
        "select public.cuisiner_pose_le_plan(%s, %s, %s)", job, taken["attempt"], json.dumps(no_plan)
    )

    assert posed["status"] == "ok"
    assert preview(fabrique, job)["state"] == "done"
    assert preview(fabrique, job)["preview_minutes"] is None


def test_finished_computations_of_more_than_an_hour_are_cleared_by_the_next_proposal(
    fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    recipe = gratin(kitchen, fabrique, member.household)
    session = kitchen.session(member.household, servings=4)
    old, recent = uuid4(), uuid4()
    for job, age in ((old, "2 hours"), (recent, "10 minutes")):
        fabrique.admin.execute(
            "insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch, menu_hash, state,"
            " created_at, finished_at)"
            " select %s, s.id, s.household_id, 'preview', 0, %s, 'superseded', now() - %s::interval,"
            " now() - %s::interval from public.cook_session s where s.id = %s",
            (job, ANY_HASH, age, age, session),
        )

    proposed = UUID(propose_as(member, session, [(recipe, 4)])["preview"]["id"])

    assert previews(fabrique, session) == {recent: "superseded", proposed: "queued"}


def test_two_menus_proposed_at_once_leave_a_single_computation_waiting(
    fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    first, second = gratin(kitchen, fabrique, member.household), gratin(kitchen, fabrique, member.household)
    session = kitchen.session(member.household, servings=4)
    results: list[Any] = []
    with connecte(DSN_ADMIN) as holding:
        results.append(
            as_member(
                holding, member.person, "select public.cuisiner_propose_un_menu(%s, 0, %s)", session,
                json.dumps([{"recipe_id": str(first), "servings": 4}]),
            )
        )  # fmt: skip
        racing = threading.Thread(target=lambda: results.append(propose_as(member, session, [(second, 4)])))
        racing.start()
        wait_until_blocked(fabrique, "cuisiner_propose_un_menu")
        holding.commit()
        racing.join(timeout=10)

    assert [result["status"] for result in results] == ["ok", "ok"]
    assert previews(fabrique, session) == {
        UUID(results[0]["preview"]["id"]): "superseded", UUID(results[1]["preview"]["id"]): "queued",
    }  # fmt: skip
