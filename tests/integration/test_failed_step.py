"""« Raté » (spec § 11.2 « Un souci » ; S11b) : refaire l'étape, ou laisser tomber sa recette.

« Refaire » rend à faire l'étape ratée et celles qui en dépendent, même de loin, déjà finies ou en cours, et
les nomme une à une ; leurs minuteurs s'arrêtent, celui de l'étape ratée repart s'il ne lui manque rien.
« Laisser tomber » retire du menu les recettes de l'étape et leurs étapes restantes : elles ne seront pas
dressées ; la cuisine finit si rien d'autre ne reste. En SQL, puis de bout en bout par `POST
/api/v1/cooking-sessions/{id}/problems`. Données inventées ; un foyer neuf par cas.
"""

import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import wait_until_blocked
from test_cooking_end import session_row
from test_kitchen_cards import NOW, STARTED_AT, launched, timer
from test_plan_current_http import household_of, pose
from test_plan_worker import kitchen
from test_skip_and_pause import LATER, epoch, paused, post, written
from test_step_done import call, crew

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

FAILED = "select public.cuisiner_signale_un_rate(%s, %s, %s, %s)"


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def failed(
    fabrique: Fabrique, person: UUID, session: UUID, step_id: str, choice: str, *, key: UUID | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, FAILED, session, key or uuid4(), step_id, choice)
    return result


def set_step(fabrique: Fabrique, session: UUID, step_id: str, state: str, done_at: datetime | None) -> None:
    fabrique.admin.execute(
        "update public.cook_step_state set state = %s, done_at = %s where session_id = %s and step_id = %s",
        (state, done_at, session, step_id),
    )


def states(fabrique: Fabrique, session: UUID) -> dict[str, str]:
    rows = fabrique.admin.execute(
        "select step_id, state from public.cook_step_state where session_id = %s", (session,)
    ).fetchall()
    return {str(step_id): str(state) for step_id, state in rows}


def timers(fabrique: Fabrique, session: UUID) -> list[tuple[str, str, datetime, datetime]]:
    rows = fabrique.admin.execute(
        "select step_id, state, started_at, ends_at from public.cook_timer where session_id = %s"
        " order by started_at, state",
        (session,),
    ).fetchall()
    return [(str(step_id), str(state), started_at, ends_at) for step_id, state, started_at, ends_at in rows]


def menu(fabrique: Fabrique, session: UUID) -> list[tuple[UUID, datetime | None]]:
    rows = fabrique.admin.execute(
        "select recipe_id, dropped_at from public.cook_session_recipe where session_id = %s"
        " order by position",
        (session,),
    ).fetchall()
    return [(recipe_id, dropped_at) for recipe_id, dropped_at in rows]


def named(result: dict[str, Any]) -> list[str]:
    return [step["step_id"] for step in result["redo"]]


def cooking(fabrique: Fabrique) -> tuple[UUID, UUID]:
    """La session de `crew`, ses étapes rendues au plat du menu."""
    session, member, _ = crew(fabrique)
    fabrique.admin.execute(
        "update public.cook_step_state set recipe_ids = array(select r.recipe_id"
        " from public.cook_session_recipe r where r.session_id = %s) where session_id = %s",
        (session, session),
    )
    return session, member


def in_the_oven(fabrique: Fabrique) -> tuple[UUID, UUID]:
    """La session de `cooking`, hachage fait : la cuisson et le repos tournent ; le dressage les attend."""
    session, member = cooking(fabrique)
    set_step(fabrique, session, "chop", "done", STARTED_AT + timedelta(minutes=10))
    timer(fabrique, session, "bake", ends_at=LATER)
    timer(fabrique, session, "rest", ends_at=LATER)
    return session, member


def dish_step(
    fabrique: Fabrique,
    session: UUID,
    step_id: str,
    rank: int,
    cook: int | None,
    recipes: list[UUID],
    *,
    depends_on: tuple[str, ...] = (),
    done: bool = False,
) -> None:
    fabrique.admin.execute(
        "insert into public.cook_step_state (session_id, step_id, recipe_ids, origin_step_ids, rank, text,"
        " nature, duration_min, appliance, depends_on, cook_index, state, done_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, 10, %s, %s, %s, %s, %s)",
        (
            session,
            step_id,
            recipes,
            [step_id],
            rank,
            f"Étape {step_id}",
            "hands" if cook else "alone",
            None if cook else "four",
            list(depends_on),
            cook,
            "done" if done else "todo",
            STARTED_AT + timedelta(minutes=rank) if done else None,
        ),
    )


def two_dishes(fabrique: Fabrique) -> tuple[UUID, UUID, UUID, UUID]:
    """Un gratin et une salade en cuisine, le membre au rang 1. Le gratin : râpé (fait), au four (son minuteur
    tourne), servi ; la salade : lavée (faite), assaisonnée (la carte en cours du cuisinier 2)."""
    session = kitchen(fabrique, recipes=2)
    pose(fabrique, session)
    fabrique.admin.execute(
        "update public.cook_session set state = 'cooking', started_at = %s where id = %s",
        (STARTED_AT, session),
    )
    member = fabrique.personne(household_of(fabrique, session)).id
    fabrique.admin.execute(
        "update public.cook_session_cook set person_id = %s, display_name = null where session_id = %s"
        " and rank = 1",
        (member, session),
    )
    (gratin, _), (salad, _) = menu(fabrique, session)
    dish_step(fabrique, session, "grate", 1, 1, [gratin], done=True)
    dish_step(fabrique, session, "bake", 2, None, [gratin], depends_on=("grate",))
    timer(fabrique, session, "bake", ends_at=LATER)
    dish_step(fabrique, session, "serve", 3, 1, [gratin], depends_on=("bake",))
    dish_step(fabrique, session, "wash", 4, 2, [salad], done=True)
    dish_step(fabrique, session, "toss", 5, 2, [salad], depends_on=("wash",))
    return session, member, gratin, salad


class TestRedo:
    def test_a_redone_step_takes_back_what_depends_on_it_and_names_it(self, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)
        [(dish, _)] = menu(fabrique, session)
        before, _ = epoch(fabrique, session)

        result = failed(fabrique, member, session, "chop", "redo")

        assert result == {
            "status": "ok",
            "step_id": "chop",
            "choice": "redo",
            "redo": [
                {
                    "step_id": step_id,
                    "label_code": None,
                    "text": f"Étape {step_id}",
                    "recipe_ids": [str(dish)],
                }
                for step_id in ("chop", "bake", "rest")
            ],
            "dropped_recipe_ids": [],
            "state": "cooking",
            "finished": None,
        }
        assert states(fabrique, session)["chop"] == "todo"
        assert [state for _, state, _, _ in timers(fabrique, session)] == ["cancelled", "cancelled"]
        assert epoch(fabrique, session) == (before + 1, NOW)

    def test_finished_dependents_are_done_again(self, fabrique: Fabrique) -> None:
        session, member = cooking(fabrique)
        for step_id, minutes in (("chop", 10), ("bake", 30), ("plate", 35)):
            set_step(fabrique, session, step_id, "done", STARTED_AT + timedelta(minutes=minutes))

        result = failed(fabrique, member, session, "chop", "redo")

        assert named(result) == ["chop", "bake", "plate"]
        assert {step_id: states(fabrique, session)[step_id] for step_id in named(result)} == {
            "chop": "todo",
            "bake": "todo",
            "plate": "todo",
        }

    def test_a_dependent_card_in_hand_is_named(self, fabrique: Fabrique) -> None:
        # Le dressage, en main du cuisinier 1, attend de nouveau la cuisson : il le pose.
        session, member = cooking(fabrique)
        for step_id, minutes in (("chop", 10), ("bake", 30), ("sauce", 32)):
            set_step(fabrique, session, step_id, "done", STARTED_AT + timedelta(minutes=minutes))

        result = failed(fabrique, member, session, "bake", "redo")

        assert named(result) == ["bake", "plate"]
        assert states(fabrique, session)["plate"] == "todo"

    def test_a_skipped_dependent_stays_skipped(self, fabrique: Fabrique) -> None:
        session, member = cooking(fabrique)
        set_step(fabrique, session, "chop", "done", STARTED_AT + timedelta(minutes=10))
        set_step(fabrique, session, "plate", "skipped", None)

        result = failed(fabrique, member, session, "chop", "redo")

        assert named(result) == ["chop"]
        assert states(fabrique, session)["plate"] == "skipped"

    def test_a_dish_burnt_in_the_oven_goes_back_in(self, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)

        result = failed(fabrique, member, session, "bake", "redo")

        assert named(result) == ["bake"]
        assert timers(fabrique, session) == [
            ("bake", "running", NOW, NOW + timedelta(minutes=10)),
            ("bake", "cancelled", LATER - timedelta(minutes=10), LATER),
            ("rest", "running", LATER - timedelta(minutes=10), LATER),
        ]

    def test_the_card_in_hand_is_started_over(self, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)
        before = states(fabrique, session)

        result = failed(fabrique, member, session, "mix", "redo")

        assert named(result) == ["mix"]
        assert states(fabrique, session) == before


class TestDrop:
    def test_the_recipe_leaves_the_menu_with_its_steps_left(self, fabrique: Fabrique) -> None:
        session, member, gratin, salad = two_dishes(fabrique)
        before, _ = epoch(fabrique, session)

        result = failed(fabrique, member, session, "bake", "drop")

        assert result == {
            "status": "ok",
            "step_id": "bake",
            "choice": "drop",
            "redo": [],
            "dropped_recipe_ids": [str(gratin)],
            "state": "cooking",
            "finished": None,
        }
        assert states(fabrique, session) == {
            "grate": "done", "bake": "dropped", "serve": "dropped", "wash": "done", "toss": "todo"
        }  # fmt: skip
        assert [state for _, state, _, _ in timers(fabrique, session)] == ["cancelled"]
        assert menu(fabrique, session) == [(gratin, NOW), (salad, None)]
        assert epoch(fabrique, session) == (before + 1, NOW)

    def test_the_other_dish_done_ends_the_cooking_and_only_it_is_served(self, fabrique: Fabrique) -> None:
        session, member, gratin, salad = two_dishes(fabrique)
        set_step(fabrique, session, "toss", "done", STARTED_AT + timedelta(minutes=20))

        result = failed(fabrique, member, session, "bake", "drop")

        assert (result["state"], result["finished"]["real_min"]) == ("to_store", 20)
        assert session_row(fabrique, session) == ("to_store", STARTED_AT + timedelta(minutes=20))
        assert fabrique.admin.execute(
            "select recipe_id, cooked from public.cook_session_recipe where session_id = %s"
            " order by position",
            (session,),
        ).fetchall() == [(gratin, False), (salad, True)]

    def test_every_dish_dropped_stops_the_cooking_now(self, fabrique: Fabrique) -> None:
        # Rien n'est cuit : la cuisine s'arrête au geste, sans bilan, comme « Terminer quand même ».
        session, member, _, _ = two_dishes(fabrique)
        failed(fabrique, member, session, "toss", "drop")

        result = failed(fabrique, member, session, "bake", "drop")

        assert (result["state"], result["finished"]) == ("stopped", None)
        assert session_row(fabrique, session) == ("stopped", NOW)
        assert set(states(fabrique, session).values()) == {"done", "dropped"}

    def test_a_merged_step_drops_all_its_dishes(self, fabrique: Fabrique) -> None:
        session, member, gratin, salad = two_dishes(fabrique)
        dish_step(fabrique, session, "onions", 6, 1, [gratin, salad], done=True)

        result = failed(fabrique, member, session, "onions", "drop")

        assert result["dropped_recipe_ids"] == [str(gratin), str(salad)]
        assert result["state"] == "stopped"

    def test_a_step_kept_for_another_dish_stops_waiting_for_a_dropped_one(self, fabrique: Fabrique) -> None:
        session, member, gratin, salad = two_dishes(fabrique)
        dish_step(fabrique, session, "plate_all", 6, 1, [gratin, salad], depends_on=("serve", "toss"))

        failed(fabrique, member, session, "bake", "drop")

        row = fabrique.admin.execute(
            "select state, depends_on from public.cook_step_state"
            " where session_id = %s and step_id = 'plate_all'",
            (session,),
        ).fetchone()
        assert row == ("todo", ["toss"])

    def test_an_alone_step_freed_by_the_drop_starts_its_timer(self, fabrique: Fabrique) -> None:
        session, member, gratin, salad = two_dishes(fabrique)
        set_step(fabrique, session, "toss", "done", STARTED_AT + timedelta(minutes=20))
        dish_step(fabrique, session, "chill", 6, None, [gratin, salad], depends_on=("serve", "toss"))

        result = failed(fabrique, member, session, "bake", "drop")

        assert result["state"] == "cooking"
        assert ("chill", "running", NOW, NOW + timedelta(minutes=10)) in timers(fabrique, session)


class TestReplay:
    def test_the_same_key_answers_the_same_without_writing(self, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)
        key = uuid4()
        first = failed(fabrique, member, session, "chop", "redo", key=key)
        before = written(fabrique, session)

        assert failed(fabrique, member, session, "chop", "redo", key=key) == first
        assert written(fabrique, session) == before

    def test_the_same_key_for_another_choice_is_taken(self, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)
        key = uuid4()
        failed(fabrique, member, session, "chop", "redo", key=key)

        assert failed(fabrique, member, session, "chop", "drop", key=key) == {"status": "identifiant_pris"}

    def test_the_key_of_another_account_is_refused(self, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        key = uuid4()
        failed(fabrique, member, session, "chop", "redo", key=key)

        assert failed(fabrique, other, session, "chop", "redo", key=key) == {
            "status": "geste_d_un_autre_compte"
        }

    def test_any_member_of_the_household_may_say_it(self, fabrique: Fabrique) -> None:
        session, _ = in_the_oven(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id

        assert failed(fabrique, other, session, "bake", "redo")["status"] == "ok"


class TestRefusals:
    @pytest.mark.parametrize(
        ("step_id", "state", "status"),
        [
            ("plate", "todo", "etape_pas_commencee"),
            ("sauce", "skipped", "etape_pas_commencee"),
            ("sauce", "dropped", "plan_perime"),
            ("nowhere", "todo", "plan_perime"),
        ],
    )
    def test_a_step_not_under_way_cannot_fail(
        self, fabrique: Fabrique, step_id: str, state: str, status: str
    ) -> None:
        session, member = in_the_oven(fabrique)
        if step_id == "sauce":
            set_step(fabrique, session, "sauce", state, None)
        before = written(fabrique, session)

        for choice in ("redo", "drop"):
            assert failed(fabrique, member, session, step_id, choice) == {"status": status}
        assert written(fabrique, session) == before

    def test_a_step_of_a_dropped_dish_is_out_of_date(self, fabrique: Fabrique) -> None:
        session, member, _, _ = two_dishes(fabrique)
        failed(fabrique, member, session, "bake", "drop")

        assert failed(fabrique, member, session, "grate", "redo") == {"status": "plan_perime"}

    def test_out_of_the_cooking_nothing_changes(self, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)
        paused(fabrique, session)
        before = written(fabrique, session)

        assert failed(fabrique, member, session, "chop", "redo") == {
            "status": "session_etat_incompatible",
            "state": "paused",
        }
        assert written(fabrique, session) == before

    def test_another_household_finds_no_session(self, fabrique: Fabrique) -> None:
        session, _ = in_the_oven(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert failed(fabrique, stranger, session, "chop", "redo") == {"status": "session_introuvable"}

    def test_a_choice_out_of_the_list_is_invalid(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        member = fabrique.personne(household_of(fabrique, session)).id

        assert failed(fabrique, member, session, "chop", "burn") == {"status": "parametre_invalide"}


class TestTwoPhones:
    def test_two_drops_at_once_drop_the_dish_once(self, fabrique: Fabrique) -> None:
        session, member, gratin, salad = two_dishes(fabrique)
        results: list[dict[str, Any]] = []

        def drop() -> None:
            with connecte(DSN_ADMIN) as connection:
                results.append(call(connection, member, FAILED, session, uuid4(), "bake", "drop"))

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [threading.Thread(target=drop) for _ in range(2)]
            for phone in phones:
                phone.start()
            wait_until_blocked(fabrique, "cuisiner_signale_un_rate", connections=2)
        for phone in phones:
            phone.join(10)

        assert sorted(result["status"] for result in results) == ["ok", "plan_perime"]
        assert menu(fabrique, session) == [(gratin, NOW), (salad, None)]

    def test_a_pause_taken_meanwhile_holds_the_failure_back(self, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)
        results: list[dict[str, Any]] = []

        def report() -> None:
            with connecte(DSN_ADMIN) as connection:
                results.append(call(connection, member, FAILED, session, uuid4(), "chop", "redo"))

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("update public.cook_session set state = 'paused' where id = %s", (session,))
            phone = threading.Thread(target=report)
            phone.start()
            wait_until_blocked(fabrique, "cuisiner_signale_un_rate")
        phone.join(10)

        assert results == [{"status": "session_etat_incompatible", "state": "paused"}]
        assert states(fabrique, session)["chop"] == "done"


class TestTheRoute:
    async def test_redo_answers_the_steps_to_do_again(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member = in_the_oven(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {"key": str(uuid4()), "kind": "failed", "step_id": "bake", "choice": "redo"},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["step_id"], body["choice"], [step["step_id"] for step in body["redo"]]) == (
            "bake",
            "redo",
            ["bake"],
        )
        assert (body["dropped_recipe_ids"], body["state"], body["finished"]) == ([], "cooking", None)

    async def test_drop_answers_the_dishes_dropped(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, gratin, _ = two_dishes(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {"key": str(uuid4()), "kind": "failed", "step_id": "bake", "choice": "drop"},
        )

        assert response.status_code == 200, response.text
        assert (response.json()["dropped_recipe_ids"], response.json()["redo"]) == ([str(gratin)], [])

    @pytest.mark.parametrize(
        ("step_id", "code"), [("plate", "etape_pas_commencee"), ("nowhere", "plan_perime")]
    )
    async def test_a_step_not_under_way_is_409(
        self, application: httpx.AsyncClient, fabrique: Fabrique, step_id: str, code: str
    ) -> None:
        session, member = in_the_oven(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {"key": str(uuid4()), "kind": "failed", "step_id": step_id, "choice": "redo"},
        )

        assert (response.status_code, response.json()["code"]) == (409, code)

    async def test_a_key_taken_is_409(self, application: httpx.AsyncClient, fabrique: Fabrique) -> None:
        session, member = in_the_oven(fabrique)
        key = uuid4()
        failed(fabrique, member, session, "chop", "redo", key=key)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {"key": str(key), "kind": "failed", "step_id": "chop", "choice": "drop"},
        )

        assert (response.status_code, response.json()["code"]) == (409, "identifiant_pris")

    async def test_out_of_the_cooking_it_is_409_with_the_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member = in_the_oven(fabrique)
        paused(fabrique, session)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {"key": str(uuid4()), "kind": "failed", "step_id": "chop", "choice": "redo"},
        )

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "paused")

    async def test_another_household_is_404(self, application: httpx.AsyncClient, fabrique: Fabrique) -> None:
        session, _ = in_the_oven(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        response = await post(
            application,
            cookie(fabrique.session(stranger)),
            session,
            "problems",
            {"key": str(uuid4()), "kind": "failed", "step_id": "chop", "choice": "redo"},
        )

        assert (response.status_code, response.json()["code"]) == (404, "session_introuvable")

    @pytest.mark.parametrize(
        "body",
        [
            {"kind": "failed", "step_id": "chop", "choice": "burn"},
            {"kind": "missing_ingredient", "step_id": "chop", "choice": "redo"},
            {"kind": "failed", "step_id": "chop"},
        ],
    )
    async def test_a_problem_out_of_shape_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique, body: dict[str, Any]
    ) -> None:
        session, member = in_the_oven(fabrique)

        response = await post(
            application, cookie(fabrique.session(member)), session, "problems", {"key": str(uuid4())} | body
        )

        assert response.status_code == 422, response.text
