"""`POST /api/v1/cooking-sessions/{id}/starts` de bout en bout (spec § 10.4, K10, A12).

« C'est parti ! » lance la session une fois, à l'heure du serveur, et copie le plan pour la cuisine : corriger
une recette ensuite ne change pas une cuisine commencée. Données inventées ; chaque cas a son foyer neuf.
"""

import asyncio
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import add_step, add_to_menu, one, ready_session, wait_until_blocked
from test_plan_current_http import household_of, pose
from test_plan_jobs_http import WRITE, member_of
from test_plan_worker import kitchen, two_pots

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

COPIED: dict[str, Any] = {
    "state": "todo",
    "done_at": None,
    "done_by": None,
    "timer_started_by_gesture": None,
    "ingredients": [],
}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def start(
    application: httpx.AsyncClient, headers: dict[str, str], session: UUID, plan_version: str
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/starts",
        json={"plan_version": plan_version},
        headers=headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )


def session_row(fabrique: Fabrique, session: UUID) -> dict[str, Any]:
    return one(fabrique, "select state, version, started_at from public.cook_session where id = %s", session)


def kitchen_steps(fabrique: Fabrique, session: UUID) -> list[dict[str, Any]]:
    cursor = fabrique.admin.execute(
        "select * from public.cook_step_state where session_id = %s order by rank", (session,)
    )
    names = [column.name for column in cursor.description or []]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def menu_recipe(fabrique: Fabrique, session: UUID) -> UUID:
    recipe: UUID = one(
        fabrique, "select recipe_id from public.cook_session_recipe where session_id = %s limit 1", session
    )["recipe_id"]
    return recipe


def started(session: UUID, row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(session),
        "version": row["version"],
        "state": row["state"],
        "started_at": row["started_at"].isoformat().replace("+00:00", "Z"),
    }


def onion_soup(fabrique: Fabrique, household: UUID, food: UUID, name: str) -> tuple[UUID, dict[str, str]]:
    """Des oignons émincés, puis le four : une étape à fusionner (le mélange sépare l'émincé du four, qu'il
    lancerait sans délai), un four à chauffer puis à éteindre."""
    recipe = fabrique.recette(household)
    fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (recipe,))
    texts = {1: f"{name} : émince les oignons", 2: f"{name} : mélange", 3: f"{name} : passe au four"}
    add_step(fabrique, recipe, 1, text=texts[1], load_type="actif", duration_min=10,
             food_id=food, verb="emincer", cut="lamelles")  # fmt: skip
    add_step(fabrique, recipe, 2, text=texts[2], load_type="actif", duration_min=3)
    add_step(fabrique, recipe, 3, text=texts[3], load_type="passif", duration_min=3,
             appliance_type="four", temperature_c=180)  # fmt: skip
    return recipe, {f"{recipe}:{rank}": text for rank, text in texts.items()}


class TestStart:
    async def test_a_ready_session_starts_at_the_server_time(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=2)
        plan = pose(fabrique, session)

        before = datetime.now().astimezone()
        response = await start(application, member_of(fabrique, session), session, plan["version"])
        after = datetime.now().astimezone()

        assert response.status_code == 200, response.text
        row = session_row(fabrique, session)
        assert row["state"] == "cooking"
        assert before <= row["started_at"] <= after
        assert response.json() == started(session, row)
        assert response.headers["ETag"] == f'"v{row["version"]}"'

    async def test_the_plan_is_copied_for_the_kitchen_with_the_text_of_its_recipes(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        household = household_of(fabrique, session)
        food = one(fabrique, "select id from public.food order by id limit 1")["id"]
        texts: dict[str, str] = {}
        for position, name in enumerate(("Soupe", "Gratinée")):
            recipe, written = onion_soup(fabrique, household, food, name)
            add_to_menu(fabrique, session, recipe, servings=2, position=position)
            texts |= written
        plan = pose(fabrique, session)

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 200, response.text
        assert kitchen_steps(fabrique, session) == [
            {
                "session_id": session,
                "step_id": step["id"],
                "recipe_ids": [UUID(recipe) for recipe in step["recipe_ids"]],
                "origin_step_ids": step["origin_step_ids"],
                "rank": rank,
                "label_code": step["label_code"],
                "text": None if step["label_code"] else texts[step["origin_step_ids"][0]],
                "nature": step["nature"],
                "duration_min": step["duration"],
                "appliance": step["appliance"],
                "temperature": step["temperature"],
                "depends_on": step["depends_on"],
                "cook_index": step["cook"],
                "places": step["places"],
                "link_before": (step["link"] or {}).get("before"),
                "link_kind": (step["link"] or {}).get("kind"),
                "link_max_gap": (step["link"] or {}).get("max_gap"),
            }
            | COPIED
            for rank, step in enumerate(plan["steps"], start=1)
        ]
        merged = [step for step in plan["steps"] if len(step["origin_step_ids"]) > 1]
        assert len(merged) == 1, "le plan d'un seul cuisinier fusionne les deux émincés"
        assert {"light_oven", "preheat", "exit_take_out"} <= {step["label_code"] for step in plan["steps"]}
        assert any(step["depends_on"] for step in plan["steps"])
        assert any(step["link"] for step in plan["steps"])
        assert {step["places"] for step in plan["steps"]} > {1}

    async def test_the_plan_started_counts_its_minutes_from_the_start(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        plan = pose(fabrique, session)

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 200, response.text
        assert one(
            fabrique,
            "select p.origin_at = s.started_at as anchored from public.cook_session s"
            " join public.cook_plan p on p.id = s.current_plan_id where s.id = %s",
            session,
        ) == {"anchored": True}

    async def test_a_recipe_corrected_once_cooking_has_started_changes_nothing(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        plan = pose(fabrique, session)
        assert (
            await start(application, member_of(fabrique, session), session, plan["version"])
        ).status_code == 200
        copied = kitchen_steps(fabrique, session)

        fabrique.admin.execute(
            "update public.recipe_step set text = 'corrigée', duration_min = 30 where recipe_id = %s",
            (menu_recipe(fabrique, session),),
        )

        assert kitchen_steps(fabrique, session) == copied

    async def test_a_text_corrected_after_the_plan_is_copied_as_corrected(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """Le texte n'entre pas dans le plan : la cuisine part du texte lu à « C'est parti »."""
        session = kitchen(fabrique, steps=1)
        plan = pose(fabrique, session)
        fabrique.admin.execute(
            "update public.recipe_step set text = 'Émince finement' where recipe_id = %s",
            (menu_recipe(fabrique, session),),
        )

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 200, response.text
        assert [step["text"] for step in kitchen_steps(fabrique, session)] == ["Émince finement"]


class TestOnce:
    async def test_two_phones_at_once_start_the_session_once(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        plan = pose(fabrique, session)
        headers = member_of(fabrique, session)

        responses = await asyncio.gather(
            *(start(application, headers, session, plan["version"]) for _ in range(2))
        )

        row = session_row(fabrique, session)
        assert [response.status_code for response in responses] == [200, 200]
        assert [response.json() for response in responses] == [started(session, row)] * 2
        assert len(kitchen_steps(fabrique, session)) == len(plan["steps"])

    async def test_a_late_start_answers_the_state_the_session_has_reached(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        plan = pose(fabrique, session)
        headers = member_of(fabrique, session)
        assert (await start(application, headers, session, plan["version"])).status_code == 200
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))
        fabrique.admin.execute(
            "update public.cook_session set plan_version = null, current_plan_id = null where id = %s",
            (session,),
        )

        response = await start(application, headers, session, plan["version"])

        assert response.status_code == 200, response.text
        row = session_row(fabrique, session)
        assert response.json() == started(session, row) | {"state": "paused"}
        assert len(kitchen_steps(fabrique, session)) == len(plan["steps"])

    @pytest.mark.parametrize("state", ["cooking", "paused", "to_store"])
    async def test_another_session_in_the_kitchen_of_the_household_is_named(
        self, application: httpx.AsyncClient, fabrique: Fabrique, state: str
    ) -> None:
        session = kitchen(fabrique)
        cooking = ready_session(fabrique, household_of(fabrique, session))
        fabrique.admin.execute(
            "update public.cook_session set state = 'cooking', started_at = now() where id = %s", (cooking,)
        )
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, cooking))
        plan = pose(fabrique, session)

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["id"]) == ("autre_session_en_cuisine", str(cooking))
        assert session_row(fabrique, session)["state"] == "ready"
        assert kitchen_steps(fabrique, session) == []

    async def test_two_sessions_of_a_household_started_at_once_leave_one_in_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """Le verrou du foyer range les deux lancements l'un après l'autre : le second voit le premier."""
        first = kitchen(fabrique)
        household = household_of(fabrique, first)
        second = ready_session(fabrique, household)
        add_to_menu(fabrique, second, menu_recipe(fabrique, first), servings=2, position=0)
        fabrique.admin.execute(
            "insert into public.cook_session_cook (session_id, person_id, display_name, rank, present)"
            " values (%s, null, 'Invité', 1, true)",
            (second,),
        )
        plans = {session: pose(fabrique, session)["version"] for session in (first, second)}
        headers = member_of(fabrique, first)

        with connecte(DSN_ADMIN) as holder:
            holder.execute("select public.verrou_du_foyer(%s)", (household,))
            requests = [asyncio.create_task(start(application, headers, s, v)) for s, v in plans.items()]
            await asyncio.to_thread(wait_until_blocked, fabrique, "cuisiner_lance_la_session", 2)
        responses = await asyncio.gather(*requests)

        codes = sorted((response.status_code, response.json().get("code")) for response in responses)
        assert codes == [(200, None), (409, "autre_session_en_cuisine")]
        states = {session_row(fabrique, session)["state"] for session in plans}
        assert states == {"cooking", "ready"}


class TestRefusals:
    async def test_a_plan_other_than_the_current_one_is_stale(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        pose(fabrique, session)

        response = await start(application, member_of(fabrique, session), session, "0" * 32)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "plan_perime"
        assert session_row(fabrique, session)["state"] == "ready"

    async def test_a_plan_read_before_a_newer_one_was_posed_is_stale(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """Une recette corrigée puis remise comme avant redonne le plan lu ; la session en suit un autre."""
        session = kitchen(fabrique)
        read = pose(fabrique, session)
        recipe = menu_recipe(fabrique, session)
        duration = one(
            fabrique,
            "select duration_min from public.recipe_step where recipe_id = %s and ordinal = 1",
            recipe,
        )["duration_min"]
        correct = "update public.recipe_step set duration_min = %s where recipe_id = %s and ordinal = 1"
        fabrique.admin.execute(correct, (duration + 10, recipe))
        assert pose(fabrique, session)["version"] != read["version"]
        fabrique.admin.execute(correct, (duration, recipe))

        response = await start(application, member_of(fabrique, session), session, read["version"])

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "plan_perime"
        assert kitchen_steps(fabrique, session) == []

    async def test_a_session_whose_plan_was_forgotten_is_stale(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        plan = pose(fabrique, session)
        fabrique.admin.execute(
            "update public.cook_session set plan_version = null, current_plan_id = null where id = %s",
            (session,),
        )

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "plan_perime"

    async def test_a_recipe_corrected_since_the_plan_makes_it_stale(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        plan = pose(fabrique, session)
        fabrique.admin.execute(
            "update public.recipe_step set duration_min = 30 where recipe_id = %s and ordinal = 1",
            (menu_recipe(fabrique, session),),
        )

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "plan_perime"
        assert session_row(fabrique, session)["state"] == "ready"
        assert kitchen_steps(fabrique, session) == []

    async def test_a_step_removed_while_the_start_waits_makes_the_plan_stale(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """L'empreinte est lue avant le verrou : une étape effacée entre-temps n'a plus de texte à copier."""
        session = kitchen(fabrique)
        plan = pose(fabrique, session)
        headers = member_of(fabrique, session)

        with connecte(DSN_ADMIN) as writer:
            writer.execute("select from public.cook_session where id = %s for update", (session,))
            request = asyncio.create_task(start(application, headers, session, plan["version"]))
            await asyncio.to_thread(wait_until_blocked, fabrique, "cuisiner_lance_la_session")
            writer.execute(
                "delete from public.recipe_step where recipe_id = %s and ordinal = 3",
                (menu_recipe(fabrique, session),),
            )
        response = await request

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "plan_perime"
        assert session_row(fabrique, session)["state"] == "ready"
        assert kitchen_steps(fabrique, session) == []

    async def test_a_recipe_gone_from_the_base_is_named(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=2)
        plan = pose(fabrique, session)
        gone = menu_recipe(fabrique, session)
        fabrique.admin.execute("delete from public.recipe where id = %s", (gone,))

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["recipe_ids"]) == (
            "recette_introuvable",
            [str(gone)],
        )

    async def test_a_menu_without_a_plan_cannot_start(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        add_to_menu(
            fabrique, session, two_pots(fabrique, household_of(fabrique, session)), servings=2, position=0
        )
        plan = pose(fabrique, session)
        assert plan["no_plan_reason"] is not None

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "aucun_plan"
        assert session_row(fabrique, session)["state"] == "ready"

    @pytest.mark.parametrize("state", ["shopping", "cancelled"])
    async def test_a_session_not_ready_is_refused_with_its_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique, state: str
    ) -> None:
        session = kitchen(fabrique)
        plan = pose(fabrique, session)
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))

        response = await start(application, member_of(fabrique, session), session, plan["version"])

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", state)

    async def test_a_session_out_of_reach_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique)
        plan = pose(fabrique, session)
        stranger = member_of(fabrique, kitchen(fabrique))

        response = await start(application, stranger, session, plan["version"])

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "session_introuvable"
        assert session_row(fabrique, session)["state"] == "ready"
