"""`GET /api/v1/cooking-sessions/{id}/plans/current` de bout en bout (spec § 10.2, A12, D10).

Le plan se lit tel que le calcul l'a posé : un instantané, que les recettes corrigées depuis ne changent pas.
Données inventées ; chaque cas a son foyer neuf.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _fabrique import Fabrique
from _plan import add_to_menu, as_worker, one, ready_session, running_job
from psycopg.types.json import Jsonb
from test_plan_jobs_http import member_of
from test_plan_worker import kitchen, recipe, two_pots

from popote_api.domain.plan.bounds import Bounds
from popote_api.domain.plan.computation import compute
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

NO_PLAN: dict[str, Any] = {
    "chain_gap": 2,
    "leave_min": None,
    "finish_min": None,
    "sequential_min": None,
    "steps": [],
    "phrases": [],
    "bottleneck": None,
    "bounds": None,
    "no_plan_reason": "not_found",
}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def read_plan(application: httpx.AsyncClient, headers: dict[str, str], session: UUID) -> httpx.Response:
    return await application.get(f"/api/v1/cooking-sessions/{session}/plans/current", headers=headers)


def pose(fabrique: Fabrique, session: UUID, plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pose `plan`, ou celui que le calcul tire des entrées de la session, par le chemin du travailleur."""
    job = running_job(fabrique, session)
    if plan is None:
        read = as_worker("select public.cuisiner_lit_les_entrees(%s, 1)", job)
        assert read["status"] == "ok"
        plan = compute(read["inputs"])
    posed = as_worker("select public.cuisiner_pose_le_plan(%s, 1, %s)", job, Jsonb(plan))
    assert posed["status"] == "ok", posed
    return plan


def add_cook(fabrique: Fabrique, session: UUID, rank: int, **columns: object) -> None:
    values = {"display_name": f"Invité {rank}", "present": True} | columns
    fabrique.admin.execute(
        "insert into public.cook_session_cook"
        " (session_id, rank, person_id, display_name, present, departed_at)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            session,
            rank,
            values.get("person_id"),
            values["display_name"],
            values["present"],
            values.get("departed_at"),
        ),
    )


def household_of(fabrique: Fabrique, session: UUID) -> UUID:
    household: UUID = one(fabrique, "select household_id from public.cook_session where id = %s", session)[
        "household_id"
    ]
    return household


class TestComputedPlan:
    async def test_the_plan_is_read_as_the_computation_posed_it(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=2, cooks=2)
        plan = pose(fabrique, session)

        before = datetime.now().astimezone()
        response = await read_plan(application, member_of(fabrique, session), session)
        after = datetime.now().astimezone()

        assert response.status_code == 200, response.text
        assert response.headers["ETag"] == f'"{plan["version"]}"'
        body = response.json()
        assert (body["version"], body["no_plan_reason"], body["exits"]) == (plan["version"], None, [])
        read = body["plan"]
        assert (read["leave_min"], read["finish_min"], read["sequential_min"]) == (
            plan["leave_min"],
            plan["finish_min"],
            plan["sequential_min"],
        )
        finish = timedelta(minutes=plan["finish_min"])
        assert before + finish <= datetime.fromisoformat(read["finish_at"]) <= after + finish
        assert read["steps"] == [
            {
                "step_id": step["id"],
                "recipe_ids": step["recipe_ids"],
                "label_code": step["label_code"],
                "cook_ref": step["cook"],
                "start_min": step["start"],
                "duration_min": step["duration"],
                "nature": step["nature"],
                "appliance": step["appliance"],
                "temperature": step["temperature"],
                "text": f"étape {step['id'].split(':')[1]}",
            }
            for step in plan["steps"]
        ]
        assert read["bounds"] == {"gap": plan["leave_min"] - Bounds(**plan["bounds"]).leave}
        assert read["cooks"] == [
            {"ref": 1, "person_id": None, "name": "Invité 1"},
            {"ref": 2, "person_id": None, "name": "Invité 2"},
        ]

    async def test_the_cooks_are_those_the_plan_was_computed_for_by_rank(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, cooks=0)
        household = household_of(fabrique, session)
        member, leaver = fabrique.personne(household).id, fabrique.personne(household).id
        add_cook(fabrique, session, 1, person_id=member, display_name=None)
        add_cook(fabrique, session, 2, present=False)
        add_cook(fabrique, session, 3, person_id=leaver, display_name=None)
        add_cook(fabrique, session, 4, departed_at=datetime.now().astimezone())
        pose(fabrique, session)
        fabrique.admin.execute(
            "update public.user_profile set household_id = %s where id = %s", (fabrique.foyer(), leaver)
        )

        response = await read_plan(application, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        assert response.json()["plan"]["cooks"] == [
            {"ref": 1, "person_id": str(member), "name": None},
            {"ref": 3, "person_id": None, "name": None},
        ]

    async def test_the_finish_time_counts_until_the_last_cooking_ends(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        bounds = {"critical_path": 70, "held_path": 50, "hands_per_cook": 50, "appliance_load": {}}
        pose(
            fabrique,
            session,
            NO_PLAN
            | {
                "version": "d" * 32,
                "leave_min": 50,
                "finish_min": 70,
                "no_plan_reason": None,
                "bounds": bounds,
            },
        )

        before = datetime.now().astimezone()
        response = await read_plan(application, member_of(fabrique, session), session)
        after = datetime.now().astimezone()

        assert response.status_code == 200, response.text
        finish = timedelta(minutes=70)
        assert (
            before + finish <= datetime.fromisoformat(response.json()["plan"]["finish_at"]) <= after + finish
        )

    async def test_a_cook_who_left_after_the_pose_keeps_the_steps_given_to_them(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, cooks=0)
        household = household_of(fabrique, session)
        stayer, leaver = fabrique.personne(household).id, fabrique.personne(household).id
        add_cook(fabrique, session, 1, person_id=stayer, display_name=None)
        add_cook(fabrique, session, 2, person_id=leaver, display_name=None)
        recipe = str(uuid4())
        step = {
            "id": f"{recipe}:1",
            "recipe_ids": [recipe],
            "label_code": None,
            "nature": "hands",
            "appliance": None,
            "temperature": None,
            "food": None,
            "gesture": None,
            "cut": None,
            "cook": 2,
            "start": 0,
            "duration": 10,
        }
        pose(
            fabrique,
            session,
            NO_PLAN
            | {
                "version": "c" * 32,
                "leave_min": 10,
                "finish_min": 10,
                "no_plan_reason": None,
                "steps": [step],
                "bounds": {"critical_path": 10, "held_path": 10, "hands_per_cook": 5, "appliance_load": {}},
            },
        )
        fabrique.admin.execute(
            "update public.cook_session_cook set person_id = null where session_id = %s and rank = 2",
            (session,),
        )

        response = await read_plan(application, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        plan = response.json()["plan"]
        assert [step["cook_ref"] for step in plan["steps"]] == [2]
        assert plan["cooks"] == [
            {"ref": 1, "person_id": str(stayer), "name": None},
            {"ref": 2, "person_id": None, "name": None},
        ]

    async def test_a_step_says_the_text_its_kitchen_card_will_show(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        # Trois briques « Riz aux lentilles corail » sur les plaques ne se distinguaient que par leur geste.
        session = kitchen(fabrique, recipes=0, cooks=1)
        household = household_of(fabrique, session)
        rice, soup = recipe(fabrique, household, 2), recipe(fabrique, household, 1)
        fabrique.admin.execute(
            "update public.recipe_step set text = 'Émincer l''oignon.' where recipe_id = %s and ordinal = 2",
            (rice,),
        )

        def step(step_id: str, origins: list[str], label_code: str | None = None) -> dict[str, Any]:
            return {
                "id": step_id,
                "recipe_ids": [origin.split(":")[0] for origin in origins],
                "label_code": label_code,
                "nature": "hands",
                "appliance": None,
                "temperature": None,
                "food": None,
                "gesture": None,
                "cut": None,
                "cook": 1,
                "start": 0,
                "duration": 5,
                "origin_step_ids": origins,
            }

        merged, vanished = [f"{rice}:2", f"{soup}:1"], [f"{uuid4()}:1"]
        pose(
            fabrique,
            session,
            NO_PLAN
            | {
                "version": "e" * 32,
                "leave_min": 5,
                "finish_min": 5,
                "no_plan_reason": None,
                "steps": [step("preheat", [], "preheat"), step("merged", merged), step("vanished", vanished)],
                "bounds": {"critical_path": 5, "held_path": 5, "hands_per_cook": 5, "appliance_load": {}},
            },
        )

        response = await read_plan(application, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        # Une étape fusionnée se lit par sa première étape d'origine, comme sa carte en cuisine.
        assert [(step["step_id"], step["text"]) for step in response.json()["plan"]["steps"]] == [
            ("preheat", None),
            ("merged", "Émincer l'oignon."),
            ("vanished", None),
        ]

    async def test_recipes_corrected_since_do_not_change_the_plan_read(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        headers = member_of(fabrique, session)
        pose(fabrique, session)
        first = (await read_plan(application, headers, session)).json()
        fabrique.admin.execute(
            "update public.recipe_step set duration_min = duration_min + 7, appliance_type = 'four'"
            " where recipe_id in (select recipe_id from public.cook_session_recipe where session_id = %s)",
            (session,),
        )

        second = await read_plan(application, headers, session)

        assert second.status_code == 200, second.text
        assert {**second.json(), "plan": {**second.json()["plan"], "finish_at": None}} == {
            **first,
            "plan": {**first["plan"], "finish_at": None},
        }

    async def test_an_oven_at_a_temperature_reads_with_its_lighting_and_preheat(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        fabrique.admin.execute(
            "update public.recipe_step set appliance_type = 'four', temperature_c = 180"
            " where ordinal = 2"
            " and recipe_id in (select recipe_id from public.cook_session_recipe where session_id = %s)",
            (session,),
        )
        pose(fabrique, session)

        response = await read_plan(application, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        label_codes = {step["label_code"] for step in response.json()["plan"]["steps"]}
        assert {"light_oven", "preheat"} <= label_codes

    async def test_phrases_and_bottleneck_are_codes_and_numbers(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        curry, lasagna = str(uuid4()), str(uuid4())
        pose(
            fabrique,
            session,
            NO_PLAN
            | {
                "version": "a" * 32,
                "leave_min": 50,
                "finish_min": 70,
                "sequential_min": 95,
                "no_plan_reason": None,
                "bounds": {"critical_path": 60, "held_path": 30, "hands_per_cook": 42, "appliance_load": {}},
                "bottleneck": {"appliance": "four", "places": 1, "places_plus_one": 2, "gain_minutes": 12},
                "phrases": [
                    {"code": "merged", "recipes": [curry, lasagna], "gesture": "emincer", "food": "oignon"},
                    {"code": "oven_chain", "recipes": [lasagna, curry]},
                    {"code": "during_cooking", "cooking_recipe": lasagna, "working_recipe": curry},
                    {"code": "shared_work", "cooks": [1, 2], "minutes": [25, 23]},
                    {"code": "longest_first", "recipe": lasagna},
                ],
            },
        )

        response = await read_plan(application, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        plan = response.json()["plan"]
        assert plan["phrases"] == [
            {"code": "merged", "recipe_ids": [curry, lasagna], "gesture": "emincer", "food": "oignon"},
            {"code": "oven_chain", "recipe_ids": [lasagna, curry]},
            {"code": "during_cooking", "cooking_recipe_id": lasagna, "working_recipe_id": curry},
            {"code": "shared_work", "cook_refs": [1, 2], "minutes": [25, 23]},
            {"code": "longest_first", "recipe_id": lasagna},
        ]
        assert plan["bottleneck"] == {
            "appliance": "four",
            "places": 1,
            "places_plus_one": 2,
            "gain_minutes": 12,
        }
        assert plan["bounds"] == {"gap": 50 - 42}
        assert plan["steps"] == []


class TestNoPlan:
    async def test_a_menu_no_plan_holds_names_its_reason_and_both_exits(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        add_to_menu(
            fabrique, session, two_pots(fabrique, household_of(fabrique, session)), servings=2, position=0
        )
        plan = pose(fabrique, session)
        assert plan["no_plan_reason"] is not None

        response = await read_plan(application, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        assert response.headers["ETag"] == f'"{plan["version"]}"'
        assert response.json() == {
            "version": plan["version"],
            "plan": None,
            "no_plan_reason": plan["no_plan_reason"],
            "exits": ["add_cook", "gap_5"],
        }

    @pytest.mark.parametrize(
        ("absent", "chain_gap", "exits"),
        [
            pytest.param(None, 2, ["gap_5"], id="quatre cuisiniers"),
            pytest.param({"present": False}, 5, ["add_cook"], id="un absent, écart déjà large"),
            pytest.param(
                {"departed_at": datetime(2026, 12, 1).astimezone()}, 2, ["add_cook", "gap_5"], id="un parti"
            ),
            pytest.param(None, 5, [], id="aucune issue"),
        ],
    )
    async def test_an_exit_the_session_cannot_take_is_not_offered(
        self,
        application: httpx.AsyncClient,
        fabrique: Fabrique,
        absent: dict[str, object] | None,
        chain_gap: int,
        exits: list[str],
    ) -> None:
        session = kitchen(fabrique, cooks=3)
        add_cook(fabrique, session, 4, **(absent or {}))
        pose(fabrique, session, NO_PLAN | {"version": "b" * 32, "chain_gap": chain_gap})

        response = await read_plan(application, member_of(fabrique, session), session)

        assert response.status_code == 200, response.text
        assert response.json()["exits"] == exits


class TestNotFound:
    async def test_a_session_without_a_current_plan_has_none_to_read(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        headers = member_of(fabrique, session)
        assert (await read_plan(application, headers, session)).json()["code"] == "plan_introuvable"
        pose(fabrique, session)
        fabrique.admin.execute(
            "update public.cook_session set plan_version = null, current_plan_id = null where id = %s",
            (session,),
        )

        response = await read_plan(application, headers, session)

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "plan_introuvable"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        pose(fabrique, session)
        neighbour = member_of(fabrique, ready_session(fabrique, fabrique.foyer()))

        for target in (session, uuid4()):
            response = await read_plan(application, neighbour, target)
            assert response.status_code == 404, response.text
            assert response.json()["code"] == "session_introuvable"
