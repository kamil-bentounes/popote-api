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
from _plan import (
    add_step,
    add_to_menu,
    job_state,
    one,
    plans_of,
    ready_session,
    running_job,
    session_plan,
    wait_until_blocked,
)
from test_plan_worker import kitchen, until

from popote_api.domain.plan.scaling import MAX_PLAN_STEPS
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
    return {"id": str(job), "state": "queued", "error_code": None, "plan_version": None, "minutes_two": None}


def crewed_session(fabrique: Fabrique, household: UUID) -> UUID:
    """Une session prête dont l'équipage est posé : la demande le prend tel quel."""
    session = ready_session(fabrique, household)
    fabrique.admin.execute(
        "insert into public.cook_session_cook (session_id, person_id, display_name, rank, present)"
        " values (%s, null, 'Invité', 1, true)",
        (session,),
    )
    return session


class TestRequest:
    async def test_a_ready_session_gets_a_queued_job_at_its_location_started_after_the_answer(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = crewed_session(fabrique, fabrique.foyer())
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
        session = crewed_session(fabrique, fabrique.foyer())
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
        session = crewed_session(fabrique, fabrique.foyer())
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
        session = crewed_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 202, response.text
        assert response.json() == {
            "id": str(job),
            "state": "running",
            "error_code": None,
            "plan_version": None,
            "minutes_two": None,
        }
        assert started.jobs == []

    async def test_a_request_for_a_job_past_its_lease_starts_it_again(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = crewed_session(fabrique, fabrique.foyer())
        job = running_job(fabrique, session)
        fabrique.admin.execute("update public.cook_job set locked_until = now() where id = %s", (job,))

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 202, response.text
        assert started.jobs == [job]

    async def test_two_requests_at_once_make_one_job(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = crewed_session(fabrique, fabrique.foyer())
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
        session = crewed_session(fabrique, fabrique.foyer())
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
        session = crewed_session(fabrique, fabrique.foyer())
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
        session = crewed_session(fabrique, fabrique.foyer())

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
        first = crewed_session(fabrique, household)
        second = crewed_session(fabrique, household)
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
        session = crewed_session(fabrique, fabrique.foyer())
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
        session = crewed_session(fabrique, fabrique.foyer())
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
        session = crewed_session(fabrique, fabrique.foyer())
        target = session if whose == "another household" else uuid4()
        stranger = member_of(fabrique, ready_session(fabrique, fabrique.foyer()))

        response = await request_plan(application, stranger, target, uuid4())

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "session_introuvable"
        assert jobs_of(fabrique, session) == []


def menu_recipe(fabrique: Fabrique, session: UUID) -> UUID:
    one_recipe = one(
        fabrique, "select recipe_id from public.cook_session_recipe where session_id = %s", session
    )
    recipe: UUID = one_recipe["recipe_id"]
    return recipe


def roast_on_the_menu(fabrique: Fabrique, session: UUID, *, servings: int) -> UUID:
    """Un rôti pour deux au four, ajouté au menu de la session pour `servings`."""
    household = one(fabrique, "select household_id from public.cook_session where id = %s", session)
    recipe = fabrique.recette(household["household_id"])
    fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (recipe,))
    add_step(fabrique, recipe, 1, load_type="passif", duration_min=40, appliance_type="four")
    add_to_menu(fabrique, session, recipe, servings=servings, position=9)
    return recipe


def without_minutes(fabrique: Fabrique, recipe: UUID, *ranks: int) -> None:
    fabrique.admin.execute(
        "update public.recipe_step set duration_min = null where recipe_id = %s and ordinal = any(%s)",
        (recipe, list(ranks)),
    )


class TestRefusal:
    """Un menu qu'aucun calcul ne planifierait est refusé avant la file : aucun travail ne reste."""

    async def test_steps_without_minutes_are_named_for_the_questions(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = kitchen(fabrique, recipes=2)
        first, second = (
            row[0]
            for row in fabrique.admin.execute(
                "select recipe_id from public.cook_session_recipe where session_id = %s order by position",
                (session,),
            ).fetchall()
        )
        without_minutes(fabrique, first, 3)
        without_minutes(fabrique, second, 1, 2)

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 422, response.text
        assert response.json()["code"] == "durees_manquantes"
        assert response.json()["steps"] == [
            {"recipe_id": str(first), "rank": 3},
            {"recipe_id": str(second), "rank": 1},
            {"recipe_id": str(second), "rank": 2},
        ]
        assert jobs_of(fabrique, session) == []
        assert started.jobs == []

    async def test_a_recipe_gone_from_the_base_is_named(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = kitchen(fabrique)
        gone = menu_recipe(fabrique, session)
        roast_on_the_menu(fabrique, session, servings=6)
        fabrique.admin.execute("delete from public.recipe where id = %s", (gone,))

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "recette_introuvable"
        assert response.json()["recipe_ids"] == [str(gone)]
        assert jobs_of(fabrique, session) == []
        assert started.jobs == []

    async def test_a_menu_too_big_is_refused_with_its_limit(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = kitchen(fabrique, recipes=MAX_PLAN_STEPS // 40 + 1, steps=40)
        without_minutes(fabrique, menu_recipe(fabrique, session), 1)

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 422, response.text
        assert response.json()["code"] == "plan_trop_gros"
        assert response.json()["max_steps"] == MAX_PLAN_STEPS
        assert jobs_of(fabrique, session) == []
        assert started.jobs == []

    async def test_a_dish_bigger_than_its_appliance_is_refused_with_the_places(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = kitchen(fabrique)
        roast_on_the_menu(fabrique, session, servings=6)

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 422, response.text
        body = response.json()
        assert (body["code"], body["appliance"], body["needed"], body["places"]) == (
            "appareil_trop_petit",
            "four",
            2,
            1,
        )
        assert jobs_of(fabrique, session) == []
        assert started.jobs == []

    async def test_an_appliance_turned_off_is_refused_with_the_recipes_needing_it(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = kitchen(fabrique)
        roast = roast_on_the_menu(fabrique, session, servings=2)
        fabrique.admin.execute(
            "update public.cook_session_appliance set available = false"
            " where session_id = %s and appliance_code = 'four'",
            (session,),
        )

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 409, response.text
        body = response.json()
        assert (body["code"], body["appliance"], body["recipe_ids"]) == (
            "appareil_manquant",
            "four",
            [str(roast)],
        )
        assert jobs_of(fabrique, session) == []
        assert started.jobs == []

    async def test_steps_waiting_for_each_other_are_refused_with_the_loop(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = kitchen(fabrique, steps=3)
        recipe = menu_recipe(fabrique, session)
        fabrique.admin.execute(
            "insert into public.recipe_step_dependency (before_id, after_id)"
            " select later.id, earlier.id from public.recipe_step later, public.recipe_step earlier"
            " where later.recipe_id = %s and earlier.recipe_id = later.recipe_id"
            " and later.ordinal = 3 and earlier.ordinal = 2",
            (recipe,),
        )

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 422, response.text
        body = response.json()
        assert (body["code"], body["recipe_id"], body["steps"]) == (
            "dependance_en_boucle",
            str(recipe),
            [f"{recipe}:2", f"{recipe}:3"],
        )
        assert jobs_of(fabrique, session) == []
        assert started.jobs == []

    async def test_a_refusal_leaves_the_jobs_of_earlier_inputs_as_they_were(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = kitchen(fabrique)
        earlier = running_job(fabrique, session)
        fabrique.admin.execute("update public.cook_session set inputs_epoch = 1 where id = %s", (session,))
        without_minutes(fabrique, menu_recipe(fabrique, session), 2)

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 422, response.text
        assert jobs_of(fabrique, session) == [earlier]
        assert job_state(fabrique, earlier)["state"] == "running"
        assert started.jobs == []

    async def test_the_inputs_are_read_once_the_session_is_locked(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        """Une durée effacée pendant que la demande attend le verrou de la session est vue manquante."""
        session = kitchen(fabrique)
        headers = member_of(fabrique, session)

        with connecte(DSN_ADMIN) as writer:
            writer.execute("select from public.cook_session where id = %s for update", (session,))
            request = asyncio.create_task(request_plan(application, headers, session, uuid4()))
            await asyncio.to_thread(wait_until_blocked, fabrique, "cuisiner_demande_un_plan")
            writer.execute(
                "update public.recipe_step set duration_min = null where recipe_id = %s and ordinal = 2",
                (menu_recipe(fabrique, session),),
            )
        response = await request

        assert response.status_code == 422, response.text
        assert response.json()["code"] == "durees_manquantes"
        assert started.jobs == []

    async def test_a_job_sent_again_is_answered_whatever_its_inputs_have_become(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """Le travail est en file : le calcul le juge, la demande rejouée le rend comme la première fois."""
        session = kitchen(fabrique)
        headers = member_of(fabrique, session)
        job = uuid4()
        await request_plan(application, headers, session, job)
        without_minutes(fabrique, menu_recipe(fabrique, session), 2)

        response = await request_plan(application, headers, session, job)

        assert response.status_code == 202, response.text
        assert response.json() == queued(job)

    async def test_a_menu_with_its_minutes_answered_is_queued(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = kitchen(fabrique)
        recipe = menu_recipe(fabrique, session)
        without_minutes(fabrique, recipe, 2)
        headers = member_of(fabrique, session)
        assert (await request_plan(application, headers, session, uuid4())).status_code == 422
        fabrique.admin.execute(
            "update public.recipe_step set duration_min = 4 where recipe_id = %s and ordinal = 2", (recipe,)
        )
        job = uuid4()

        response = await request_plan(application, headers, session, job)

        assert response.status_code == 202, response.text
        assert started.jobs == [job]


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
            "minutes_two": None,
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


def crew_of(fabrique: Fabrique, session: UUID) -> dict[str, Any]:
    cooks = fabrique.admin.execute(
        "select person_id, display_name from public.cook_session_cook where session_id = %s order by rank",
        (session,),
    ).fetchall()
    appliances = fabrique.admin.execute(
        "select appliance_code, places from public.cook_session_appliance"
        " where session_id = %s and available order by appliance_code",
        (session,),
    ).fetchall()
    return {"cooks": cooks, "appliances": appliances}


class TestCrewShown:
    """Sans « Qui cuisine » posé, le plan se calcule avec l'équipage que montre `GET …/crew`."""

    async def test_the_crew_of_the_last_session_is_posed_then_planned(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        last = kitchen(fabrique)
        household = one(fabrique, "select household_id from public.cook_session where id = %s", last)
        session = ready_session(fabrique, household["household_id"])
        roast_on_the_menu(fabrique, session, servings=2)
        job = uuid4()

        response = await request_plan(application, member_of(fabrique, session), session, job)

        assert response.status_code == 202, response.text
        assert crew_of(fabrique, session) == crew_of(fabrique, last)
        assert one(
            fabrique,
            "select j.inputs_epoch = s.inputs_epoch as current from public.cook_job j"
            " join public.cook_session s on s.id = j.session_id where j.id = %s",
            job,
        ) == {"current": True}
        assert started.jobs == [job]

    async def test_without_an_earlier_crew_the_member_cooks_alone_with_the_oven_and_the_hobs(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        household = fabrique.foyer()
        session = ready_session(fabrique, household)
        roast_on_the_menu(fabrique, session, servings=2)
        member = fabrique.personne(household)

        response = await request_plan(application, cookie(fabrique.session(member.id)), session, uuid4())

        assert response.status_code == 202, response.text
        assert crew_of(fabrique, session) == {
            "cooks": [(member.id, None)],
            "appliances": [("four", 2), ("plaques", 4)],
        }

    async def test_a_session_already_cooking_gets_no_crew_and_is_refused_with_its_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique, started: StartedJobs
    ) -> None:
        session = ready_session(fabrique, fabrique.foyer())
        fabrique.admin.execute("update public.cook_session set state = 'cooking' where id = %s", (session,))

        response = await request_plan(application, member_of(fabrique, session), session, uuid4())

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "cooking")
        assert crew_of(fabrique, session) == {"cooks": [], "appliances": []}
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
            "minutes_two": None,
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
