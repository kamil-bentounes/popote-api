"""Les départs, les arrivées et les pannes pendant la cuisine (spec § 11.4 ; S11a).

« Je m'en vais » (ou l'autre le dit pour lui) sort un cuisinier de la cuisine, l'arrivée l'y remet, « Je suis
là ! » y fait entrer la personne qui l'appuie, même laissée hors de l'équipage, « Le four est pris » éteint un
appareil. Aucun de ces gestes ne touche une étape ni un minuteur : ils changent les
entrées du plan, que le recalcul (S13) relit. Le dernier cuisinier qui part met la session en pause. En SQL,
puis de bout en bout par `POST /api/v1/cooking-sessions/{id}/cooks/{cook_id}/departures`, `…/arrivals`,
`/api/v1/cooking-sessions/{id}/arrivals` et `…/appliance-outages`. Données inventées ; un foyer neuf par cas.
"""

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import one, wait_until_blocked
from test_failed_step import failed, set_step, timers
from test_kitchen_cards import NOW, cook_ids, launched, read, step, timer
from test_offline_gestures import offline
from test_plan_current_http import household_of
from test_plan_jobs_http import menu_recipe
from test_plan_worker import kitchen
from test_skip_and_pause import LATER, epoch, pause, pauses, post, resume, skip, written
from test_step_done import call, crew, done

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

PRESENCE = "select public.cuisiner_change_de_presence(%s, %s, %s)"
ARRIVE = "select public.cuisiner_arrive(%s)"
OUTAGE = "select public.cuisiner_signale_une_panne(%s, %s)"
RETURN = "select public.cuisiner_rend_un_appareil(%s, %s)"
TAKEN = "select public.cuisiner_appareils_pris(%s)"
INPUTS = "select public.cuisiner_entrees_de_la_session(%s)"
KITCHEN = "select public.cuisiner_cuisine(%s, null)"


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def presence(
    fabrique: Fabrique, person: UUID, session: UUID, cook: UUID | str, present: bool, *, now: datetime = NOW
) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, PRESENCE, session, cook, present, now=now)
    return result


def arrive(fabrique: Fabrique, person: UUID, session: UUID) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, ARRIVE, session)
    return result


def outage(fabrique: Fabrique, person: UUID, session: UUID, appliance: str) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, OUTAGE, session, appliance)
    return result


def given_back(fabrique: Fabrique, person: UUID, session: UUID, appliance: str) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, RETURN, session, appliance, now=LATER)
    return result


def taken(fabrique: Fabrique, person: UUID, session: UUID) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = call(fabrique.admin, person, TAKEN, session)
    return result


def appliance_row(fabrique: Fabrique, session: UUID, appliance: str) -> tuple[Any, ...]:
    row = fabrique.admin.execute(
        "select available, out_since from public.cook_session_appliance"
        " where session_id = %s and appliance_code = %s",
        (session, appliance),
    ).fetchone()
    assert row is not None
    return tuple(row)


def replan_reasons(fabrique: Fabrique, session: UUID) -> list[str]:
    rows = fabrique.admin.execute(
        "select replan_reason from public.cook_job where session_id = %s and kind = 'replan'",
        (session,),
    ).fetchall()
    return [row[0] for row in rows]


def roast_waits(fabrique: Fabrique, session: UUID) -> UUID:
    """Une étape de la recette du menu attend le four ; les étapes de `crew` sont d'une autre recette."""
    recipe = menu_recipe(fabrique, session)
    step(fabrique, session, "roast", 8, 1, appliance="four")
    fabrique.admin.execute(
        "update public.cook_step_state set recipe_ids = %s where session_id = %s and step_id = 'roast'",
        ([recipe], session),
    )
    return recipe


def cook_row(fabrique: Fabrique, cook: UUID | str) -> tuple[Any, ...]:
    row = fabrique.admin.execute(
        "select present, departed_at from public.cook_session_cook where id = %s", (cook,)
    ).fetchone()
    assert row is not None
    return tuple(row)


def crew_row(fabrique: Fabrique, cook: str) -> tuple[Any, ...]:
    row = fabrique.admin.execute(
        "select person_id, display_name, rank, added_by, present, departed_at from public.cook_session_cook"
        " where id = %s",
        (cook,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def inputs(fabrique: Fabrique, session: UUID) -> dict[str, Any]:
    result: dict[str, Any] = one(fabrique, f"{INPUTS} as inputs", session)["inputs"]
    return result


def state_of(fabrique: Fabrique, session: UUID) -> str:
    row = fabrique.admin.execute("select state from public.cook_session where id = %s", (session,)).fetchone()
    assert row is not None
    return str(row[0])


def steps_and_timers(fabrique: Fabrique, session: UUID) -> list[Any]:
    everything = written(fabrique, session)
    return everything[:2]


def unchecked(fabrique: Fabrique, cook: str) -> None:
    """Un cuisinier décoché avant « C'est parti ! »."""
    fabrique.admin.execute("update public.cook_session_cook set present = false where id = %s", (cook,))


def started(fabrique: Fabrique) -> tuple[UUID, UUID, dict[int, str]]:
    """La session de `crew`, avec une cuisson en cours au four : les gestes ne doivent toucher ni l'une ni
    l'autre."""
    session, member, _ = crew(fabrique)
    timer(fabrique, session, "bake", ends_at=LATER)
    return session, member, cook_ids(fabrique, session)


class TestDeparture:
    def test_another_member_says_a_cook_leaves_and_the_plan_inputs_lose_him(self, fabrique: Fabrique) -> None:
        session, _, cooks = started(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        before = steps_and_timers(fabrique, session)

        result = presence(fabrique, other, session, cooks[2], False)

        assert result == {
            "status": "ok",
            "outcome": "applied",
            "cook_id": cooks[2],
            "present": False,
            "state": "cooking",
        }
        assert cook_row(fabrique, cooks[2]) == (False, NOW)
        assert epoch(fabrique, session) == (1, NOW)
        assert inputs(fabrique, session)["cooks"] == [1]
        assert steps_and_timers(fabrique, session) == before

    def test_the_last_cook_who_leaves_pauses_the_session(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)

        result = presence(fabrique, member, session, cooks[1], False)

        assert (result["state"], state_of(fabrique, session)) == ("paused", "paused")
        assert pauses(fabrique, session) == [(NOW, None)]

    def test_leaving_a_paused_session_opens_no_second_pause(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        pause(fabrique, member, session)

        presence(fabrique, member, session, cooks[2], False)
        result = presence(fabrique, member, session, cooks[1], False)

        assert result["state"] == "paused"
        assert pauses(fabrique, session) == [(NOW, None)]

    def test_leaving_twice_changes_nothing_the_second_time(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)
        before = written(fabrique, session)

        result = presence(fabrique, member, session, cooks[2], False)

        assert (result["outcome"], result["present"]) == ("already_done", False)
        assert written(fabrique, session) == before

    def test_a_cook_unchecked_at_the_start_has_already_left(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        unchecked(fabrique, cooks[2])

        result = presence(fabrique, member, session, cooks[2], False)

        assert result["outcome"] == "already_done"
        assert cook_row(fabrique, cooks[2]) == (False, None)


class TestArrival:
    def test_a_cook_who_left_comes_back_into_the_plan_inputs(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)
        before = steps_and_timers(fabrique, session)

        result = presence(fabrique, member, session, cooks[2], True)

        assert (result["outcome"], result["present"], result["state"]) == ("applied", True, "cooking")
        assert cook_row(fabrique, cooks[2]) == (True, None)
        assert epoch(fabrique, session)[0] == 2
        assert inputs(fabrique, session)["cooks"] == [1, 2]
        assert steps_and_timers(fabrique, session) == before

    def test_a_cook_unchecked_at_the_start_arrives(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        unchecked(fabrique, cooks[2])

        assert presence(fabrique, member, session, cooks[2], True)["outcome"] == "applied"
        assert cook_row(fabrique, cooks[2]) == (True, None)

    def test_a_cook_already_there_changes_nothing(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        before = written(fabrique, session)

        assert presence(fabrique, member, session, cooks[2], True)["outcome"] == "already_done"
        assert written(fabrique, session) == before

    def test_an_arrival_does_not_resume_the_pause(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)
        presence(fabrique, member, session, cooks[1], False)

        result = presence(fabrique, member, session, cooks[1], True)

        assert (result["state"], state_of(fabrique, session)) == ("paused", "paused")

    def test_a_member_who_left_the_household_does_not_come_back(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False)
        fabrique.admin.execute(
            "update public.user_profile set household_id = %s where id = %s", (fabrique.foyer(), member)
        )
        other = fabrique.personne(household_of(fabrique, session)).id

        result = presence(fabrique, other, session, cooks[1], True)

        assert result == {"status": "cuisinier_hors_du_foyer"}
        assert cook_row(fabrique, cooks[1]) == (False, NOW)

    def test_a_cook_whose_account_was_deleted_does_not_come_back(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        gone = fabrique.personne(household_of(fabrique, session)).id
        fabrique.admin.execute(
            "update public.cook_session_cook set person_id = %s, display_name = null where id = %s",
            (gone, cooks[2]),
        )
        fabrique.admin.execute("delete from auth.users where id = %s", (gone,))

        assert presence(fabrique, member, session, cooks[2], True) == {"status": "cuisinier_hors_du_foyer"}


class TestTheEmptyKitchen:
    """Plus personne en cuisine : la session est en pause, et rien ne cuisine sans quelqu'un."""

    def test_an_absent_cook_who_resumes_comes_back_into_the_kitchen(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)
        presence(fabrique, member, session, cooks[1], False)

        result = resume(fabrique, member, session)

        assert result == {"status": "ok", "state": "cooking", "finished": None}
        assert cook_row(fabrique, cooks[1]) == (True, None)
        assert cook_row(fabrique, cooks[2]) == (False, NOW)
        assert inputs(fabrique, session)["cooks"] == [1]

    def test_a_member_out_of_the_crew_does_not_resume_an_empty_kitchen(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)
        presence(fabrique, member, session, cooks[1], False)
        other = fabrique.personne(household_of(fabrique, session)).id
        before = written(fabrique, session)

        assert resume(fabrique, other, session) == {"status": "personne_en_cuisine"}
        assert state_of(fabrique, session) == "paused"
        assert written(fabrique, session) == before

    def test_an_absent_cook_who_resumes_a_kitchen_with_someone_stays_away(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False)
        pause(fabrique, member, session)

        assert resume(fabrique, member, session)["state"] == "cooking"
        assert cook_row(fabrique, cooks[1]) == (False, NOW)

    def test_an_absent_cook_is_given_no_card(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False)

        kitchen_state = call(fabrique.admin, member, KITCHEN, session)["kitchen"]

        assert (kitchen_state["my_cook_id"], kitchen_state["my_absent_cook_id"]) == (None, cooks[1])
        assert (kitchen_state["current"], kitchen_state["ahead"]) == (None, [])
        assert [other["cook_id"] for other in kitchen_state["others"]] == [cooks[2]]

    @pytest.mark.parametrize(("press", "step_id"), [(done, "chop"), (skip, "sauce")])
    def test_an_absent_cook_s_card_gesture_is_refused(
        self, fabrique: Fabrique, press: Callable[..., dict[str, Any]], step_id: str
    ) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False)
        before = written(fabrique, session)

        assert press(fabrique, member, session, step_id) == {"status": "cuisinier_absent"}
        assert written(fabrique, session) == before

    def test_a_done_pressed_offline_before_leaving_is_kept(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False, now=LATER)

        result = offline(
            fabrique, member, session, "done", "chop", at=LATER - timedelta(minutes=1), now=LATER
        )

        assert (result["status"], result["step_id"]) == ("ok", "chop")


class TestIAmHere:
    """« Je suis là ! » depuis son propre téléphone : le cuisinier de la personne revient, ou la personne,
    membre du foyer laissé éteint dans « Qui cuisine ? », entre dans l'équipage (spec § 10.1, § 11.4)."""

    def test_a_member_left_out_of_the_crew_joins_the_kitchen(self, fabrique: Fabrique) -> None:
        session, _, _ = started(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        before = steps_and_timers(fabrique, session)

        result = arrive(fabrique, other, session)

        joined = cook_ids(fabrique, session)[3]
        assert result == {
            "status": "ok",
            "outcome": "applied",
            "cook_id": joined,
            "present": True,
            "state": "cooking",
        }
        assert crew_row(fabrique, joined) == (other, None, 3, other, True, None)
        assert inputs(fabrique, session)["cooks"] == [1, 2, 3]
        assert epoch(fabrique, session) == (1, NOW)
        assert replan_reasons(fabrique, session) == ["arrivee"]
        assert steps_and_timers(fabrique, session) == before

    def test_once_in_the_crew_she_reads_her_own_kitchen(self, fabrique: Fabrique) -> None:
        session, _, _ = started(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        away = call(fabrique.admin, other, KITCHEN, session)["kitchen"]

        arrive(fabrique, other, session)

        here = call(fabrique.admin, other, KITCHEN, session)["kitchen"]
        assert (away["my_cook_id"], away["my_absent_cook_id"]) == (None, None)
        assert (here["my_cook_id"], here["my_absent_cook_id"]) == (cook_ids(fabrique, session)[3], None)

    def test_a_cook_who_left_comes_back_as_himself(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False)

        result = arrive(fabrique, member, session)

        assert (result["outcome"], result["cook_id"]) == ("applied", cooks[1])
        assert cook_row(fabrique, cooks[1]) == (True, None)
        assert cook_ids(fabrique, session) == cooks

    def test_joining_twice_changes_nothing_the_second_time(self, fabrique: Fabrique) -> None:
        session, _, _ = started(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        first = arrive(fabrique, other, session)
        before = [written(fabrique, session), cook_ids(fabrique, session)]

        again = arrive(fabrique, other, session)

        assert again == first | {"outcome": "already_done"}
        assert [written(fabrique, session), cook_ids(fabrique, session)] == before

    def test_a_kitchen_of_four_cooks_takes_no_fifth(self, fabrique: Fabrique) -> None:
        session = launched(fabrique, cooks=4)
        other = fabrique.personne(household_of(fabrique, session)).id
        before = [written(fabrique, session), cook_ids(fabrique, session)]

        assert arrive(fabrique, other, session) == {"status": "equipage_complet"}
        assert [written(fabrique, session), cook_ids(fabrique, session)] == before

    def test_joining_a_paused_kitchen_does_not_resume_it(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)
        presence(fabrique, member, session, cooks[1], False)
        other = fabrique.personne(household_of(fabrique, session)).id

        result = arrive(fabrique, other, session)

        assert (result["outcome"], result["state"], state_of(fabrique, session)) == (
            "applied",
            "paused",
            "paused",
        )
        assert resume(fabrique, other, session)["state"] == "cooking"


class TestOutage:
    def test_the_oven_is_taken_and_the_plan_inputs_lose_it(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        before = steps_and_timers(fabrique, session)

        result = outage(fabrique, member, session, "four")

        assert result == {"status": "ok", "outcome": "applied", "appliance": "four"}
        assert inputs(fabrique, session)["appliances"] == {"plaques": 2}
        assert epoch(fabrique, session) == (1, NOW)
        assert steps_and_timers(fabrique, session) == before

    def test_an_appliance_already_off_changes_nothing(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        outage(fabrique, member, session, "four")
        before = written(fabrique, session)

        assert outage(fabrique, member, session, "four")["outcome"] == "already_done"
        assert written(fabrique, session) == before

    def test_an_appliance_of_another_kitchen_is_unknown(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)

        assert outage(fabrique, member, session, "friteuse") == {"status": "appareil_introuvable"}

    def test_the_outage_is_dated_to_tell_it_from_an_appliance_left_off(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)

        outage(fabrique, member, session, "four")

        assert appliance_row(fabrique, session, "four") == (False, NOW)


class TestTheAppliancesTaken:
    def test_the_kitchen_names_the_recipes_waiting_for_the_appliance(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        recipe = roast_waits(fabrique, session)
        outage(fabrique, member, session, "four")

        assert taken(fabrique, member, session) == [
            {
                "appliance": "four",
                "out_since": NOW.isoformat(),
                "waiting_recipes": [{"recipe_id": str(recipe), "removable": True}],
            }
        ]

    def test_a_recipe_already_started_can_no_longer_be_removed(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        recipe = roast_waits(fabrique, session)
        fabrique.admin.execute(
            "update public.cook_step_state set recipe_ids = %s, state = 'done', done_at = %s"
            " where session_id = %s and step_id = 'chop'",
            ([recipe], NOW, session),
        )
        outage(fabrique, member, session, "four")

        assert taken(fabrique, member, session)[0]["waiting_recipes"] == [
            {"recipe_id": str(recipe), "removable": False}
        ]

    def test_a_dish_already_in_the_oven_does_not_wait_for_it(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        recipe = menu_recipe(fabrique, session)
        fabrique.admin.execute(
            "update public.cook_step_state set recipe_ids = %s where session_id = %s and step_id = 'bake'",
            ([recipe], session),
        )
        outage(fabrique, member, session, "four")

        assert taken(fabrique, member, session)[0]["waiting_recipes"] == []

    def test_a_dropped_recipe_no_longer_waits(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        recipe = roast_waits(fabrique, session)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = %s where session_id = %s and recipe_id = %s",
            (NOW, session, recipe),
        )
        outage(fabrique, member, session, "four")

        assert taken(fabrique, member, session)[0]["waiting_recipes"] == []

    def test_an_appliance_left_off_at_the_plan_is_not_taken(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        fabrique.admin.execute(
            "update public.cook_session_appliance set available = false"
            " where session_id = %s and appliance_code = 'plaques'",
            (session,),
        )

        assert taken(fabrique, member, session) == []

    def test_another_household_reads_nothing(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        outage(fabrique, member, session, "four")
        stranger = fabrique.personne(fabrique.foyer()).id

        assert taken(fabrique, stranger, session) == []


def oven_to_light(fabrique: Fabrique) -> tuple[UUID, UUID]:
    """Le cuisinier 1 allume le four, qui chauffe seul, puis épluche ; le 2 gratine au four, puis garnit."""
    session, member, _ = crew(fabrique)
    fabrique.admin.execute("delete from public.cook_step_state where session_id = %s", (session,))
    step(fabrique, session, "oven:200:light", 1, 1, label_code="light_oven")
    step(
        fabrique,
        session,
        "oven:200:heat",
        2,
        None,
        nature="alone",
        label_code="preheat",
        appliance="four",
        depends_on=("oven:200:light",),
    )
    fabrique.admin.execute(
        "update public.cook_step_state set link_before = 'oven:200:light', link_kind = 'launch',"
        " link_max_gap = 0 where session_id = %s and step_id = 'oven:200:heat'",
        (session,),
    )
    step(fabrique, session, "peel", 3, 1)
    step(fabrique, session, "gratinate", 4, 2, nature="watch", appliance="four")
    step(fabrique, session, "garnish", 5, 2)
    return session, member


def cards(fabrique: Fabrique, session: UUID) -> dict[int, str | None]:
    """La carte de chaque cuisinier, et celle que l'autre lui voit."""
    first, second = read(fabrique, session, 1), read(fabrique, session, 2)
    assert [other["current"] for other in second["others"]] == [
        None
        if first["current"] is None
        else {
            "step_id": first["current"]["step_id"],
            "label_code": first["current"]["label_code"],
            "text": first["current"]["text"],
        }
    ]
    return {
        cook: None if state["current"] is None else state["current"]["step_id"]
        for cook, state in ((1, first), (2, second))
    }


def coming(fabrique: Fabrique, session: UUID) -> dict[int, tuple[list[str], list[str]]]:
    """Les cartes d'avance de chaque cuisinier, et ce qu'il voit à faire chez l'autre (« Aider »)."""
    states = {cook: read(fabrique, session, cook) for cook in (1, 2)}
    return {
        cook: (
            [ahead["step_id"] for ahead in state["ahead"]],
            [todo["step_id"] for todo in state["others_todo"]],
        )
        for cook, state in states.items()
    }


class TestTheCardsWithoutTheAppliance:
    """« Sans le four, le gratin attend » : aucune carte ne demande un appareil pris, ni ne le lance."""

    def test_the_oven_taken_is_not_lit_and_each_cook_goes_on_with_the_rest(self, fabrique: Fabrique) -> None:
        session, member = oven_to_light(fabrique)
        assert cards(fabrique, session) == {1: "oven:200:light", 2: "gratinate"}

        outage(fabrique, member, session, "four")

        assert cards(fabrique, session) == {1: "peel", 2: "garnish"}

    def test_nor_comes_ahead_nor_is_offered_to_help(self, fabrique: Fabrique) -> None:
        session, member = oven_to_light(fabrique)
        assert coming(fabrique, session) == {1: (["peel"], ["garnish"]), 2: (["garnish"], ["peel"])}

        outage(fabrique, member, session, "four")

        assert coming(fabrique, session) == {1: ([], []), 2: ([], [])}

    def test_the_oven_withheld_is_not_lit_by_a_done_either(self, fabrique: Fabrique) -> None:
        session, member = oven_to_light(fabrique)
        outage(fabrique, member, session, "four")
        before = written(fabrique, session)

        assert done(fabrique, member, session, "oven:200:light") == {"status": "plan_perime"}
        assert written(fabrique, session) == before

    def test_a_cook_with_nothing_but_the_oven_left_waits(self, fabrique: Fabrique) -> None:
        session, member = oven_to_light(fabrique)
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'done', done_at = %s"
            " where session_id = %s and step_id in ('peel', 'garnish')",
            (NOW, session),
        )

        outage(fabrique, member, session, "four")

        assert cards(fabrique, session) == {1: None, 2: None}

    def test_the_oven_given_back_is_lit_again(self, fabrique: Fabrique) -> None:
        session, member = oven_to_light(fabrique)
        outage(fabrique, member, session, "four")

        given_back(fabrique, member, session, "four")

        assert cards(fabrique, session) == {1: "oven:200:light", 2: "gratinate"}


class TestTheReturn:
    def test_the_oven_is_free_again_and_the_plan_is_redone(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        outage(fabrique, member, session, "four")
        fabrique.admin.execute("delete from public.cook_job where session_id = %s", (session,))  # parti
        before = steps_and_timers(fabrique, session)

        result = given_back(fabrique, member, session, "four")

        assert result == {"status": "ok", "outcome": "applied", "appliance": "four"}
        assert appliance_row(fabrique, session, "four") == (True, None)
        assert inputs(fabrique, session)["appliances"] == {"four": 1, "plaques": 2}
        assert epoch(fabrique, session) == (2, LATER)
        assert replan_reasons(fabrique, session) == ["retour"]
        assert steps_and_timers(fabrique, session) == before
        assert taken(fabrique, member, session) == []

    def test_a_step_that_cooks_alone_redone_while_the_oven_was_taken_starts_on_its_return(
        self, fabrique: Fabrique
    ) -> None:
        """« Raté », « Refaire » pendant la panne n'a pas pu relancer le minuteur : le retour le relance."""
        session, member, _ = crew(fabrique)
        fabrique.admin.execute(
            "update public.cook_step_state set recipe_ids = %s where session_id = %s and step_id = 'bake'",
            ([menu_recipe(fabrique, session)], session),
        )
        set_step(fabrique, session, "chop", "done", NOW)
        set_step(fabrique, session, "rest", "done", NOW)
        timer(fabrique, session, "bake", ends_at=LATER)
        outage(fabrique, member, session, "four")
        assert failed(fabrique, member, session, "bake", "redo")["status"] == "ok"
        assert [entry[:2] for entry in timers(fabrique, session)] == [("bake", "cancelled")]

        given_back(fabrique, member, session, "four")

        assert timers(fabrique, session)[-1] == ("bake", "running", LATER, LATER + timedelta(minutes=10))

    def test_an_appliance_already_there_changes_nothing(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        before = written(fabrique, session)

        assert given_back(fabrique, member, session, "four")["outcome"] == "already_done"
        assert written(fabrique, session) == before

    def test_an_appliance_left_off_at_the_plan_is_not_given_back(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        fabrique.admin.execute(
            "update public.cook_session_appliance set available = false"
            " where session_id = %s and appliance_code = 'plaques'",
            (session,),
        )

        assert given_back(fabrique, member, session, "plaques") == {"status": "appareil_introuvable"}
        assert appliance_row(fabrique, session, "plaques") == (False, None)

    def test_an_appliance_of_another_kitchen_is_unknown(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)

        assert given_back(fabrique, member, session, "friteuse") == {"status": "appareil_introuvable"}


def every_gesture(fabrique: Fabrique, person: UUID, session: UUID, cook: str) -> list[dict[str, Any]]:
    return [
        presence(fabrique, person, session, cook, False),
        presence(fabrique, person, session, cook, True),
        arrive(fabrique, person, session),
        outage(fabrique, person, session, "four"),
        given_back(fabrique, person, session, "four"),
    ]


class TestRefusals:
    @pytest.mark.parametrize("state", ["to_store", "stopped"])
    def test_after_the_cooking_nothing_changes(self, fabrique: Fabrique, state: str) -> None:
        session, member, cooks = started(fabrique)
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))
        before = written(fabrique, session)

        for result in every_gesture(fabrique, member, session, cooks[2]):
            assert result == {"status": "session_etat_incompatible", "state": state}
        assert written(fabrique, session) == before

    def test_before_the_cooking_nothing_changes(self, fabrique: Fabrique) -> None:
        session = kitchen(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'ready' where id = %s", (session,))
        member = fabrique.personne(household_of(fabrique, session)).id
        before = inputs(fabrique, session)

        for result in every_gesture(fabrique, member, session, cook_ids(fabrique, session)[2]):
            assert result == {"status": "session_etat_incompatible", "state": "ready"}
        assert inputs(fabrique, session) == before

    def test_a_cook_of_another_session_is_unknown(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        elsewhere = cook_ids(fabrique, launched(fabrique))[1]

        for cook in (elsewhere, str(uuid4())):
            assert presence(fabrique, member, session, cook, False) == {"status": "cuisinier_introuvable"}

    def test_another_household_finds_no_session(self, fabrique: Fabrique) -> None:
        session, _, cooks = started(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id
        before = written(fabrique, session)

        assert presence(fabrique, stranger, session, cooks[2], False) == {"status": "session_introuvable"}
        assert arrive(fabrique, stranger, session) == {"status": "session_introuvable"}
        assert outage(fabrique, stranger, session, "four") == {"status": "session_introuvable"}
        assert given_back(fabrique, stranger, session, "four") == {"status": "session_introuvable"}
        assert written(fabrique, session) == before


def elsewhere(
    results: dict[str, Any], person: UUID, session: UUID, cook: str, present: bool
) -> threading.Thread:
    """Le départ ou l'arrivée dit depuis un autre téléphone : sa propre connexion, dans un fil."""

    def run() -> None:
        with connecte(DSN_ADMIN) as connection:
            results[cook] = call(connection, person, PRESENCE, session, cook, present)

    phone = threading.Thread(target=run)
    phone.start()
    return phone


class TestTwoPhones:
    def test_the_two_last_cooks_leaving_at_once_open_one_pause(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [elsewhere(results, member, session, cooks[rank], False) for rank in (1, 2)]
            wait_until_blocked(fabrique, "cuisiner_change_de_presence", connections=2)
        for phone in phones:
            phone.join(10)

        assert sorted(result["state"] for result in results.values()) == ["cooking", "paused"]
        assert pauses(fabrique, session) == [(NOW, None)]

    def test_an_arrival_waits_for_the_member_leaving_the_household(self, fabrique: Fabrique) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False)
        household = household_of(fabrique, session)
        other = fabrique.personne(household).id
        another_household = fabrique.foyer()
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select public.verrou_du_foyer(%s)", (household,))
            phone = elsewhere(results, other, session, cooks[1], True)
            wait_until_blocked(fabrique, "cuisiner_change_de_presence")
            holder.execute(
                "update public.user_profile set household_id = %s where id = %s", (another_household, member)
            )
        phone.join(10)

        assert results == {cooks[1]: {"status": "cuisinier_hors_du_foyer"}}
        assert cook_row(fabrique, cooks[1]) == (False, NOW)

    def test_one_member_joining_from_two_phones_at_once_joins_once(self, fabrique: Fabrique) -> None:
        session, _, _ = started(fabrique)
        household = household_of(fabrique, session)
        other = fabrique.personne(household).id
        results: dict[int, Any] = {}

        def join(phone: int) -> None:
            with connecte(DSN_ADMIN) as connection:
                results[phone] = call(connection, other, ARRIVE, session)

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select public.verrou_du_foyer(%s)", (household,))
            phones = [threading.Thread(target=join, args=(phone,)) for phone in (1, 2)]
            for phone in phones:
                phone.start()
            wait_until_blocked(fabrique, "cuisiner_arrive", connections=2)
        for phone in phones:
            phone.join(10)

        assert sorted(result["outcome"] for result in results.values()) == ["already_done", "applied"]
        assert len(cook_ids(fabrique, session)) == 3


class TestTheRoutes:
    async def test_a_departure_answers_the_presence(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, cooks = started(fabrique)

        response = await post(
            application, cookie(fabrique.session(member)), session, f"cooks/{cooks[2]}/departures"
        )

        assert (response.status_code, response.json()) == (
            200,
            {"cook_id": cooks[2], "present": False, "outcome": "applied", "state": "cooking"},
        )

    async def test_an_arrival_answers_the_presence(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)

        response = await post(
            application, cookie(fabrique.session(member)), session, f"cooks/{cooks[2]}/arrivals"
        )

        assert (response.status_code, response.json()) == (
            200,
            {"cook_id": cooks[2], "present": True, "outcome": "applied", "state": "cooking"},
        )

    async def test_i_am_here_answers_the_presence(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, _ = started(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id

        response = await post(application, cookie(fabrique.session(other)), session, "arrivals")

        joined = cook_ids(fabrique, session)[3]
        assert (response.status_code, response.json()) == (
            200,
            {"cook_id": joined, "present": True, "outcome": "applied", "state": "cooking"},
        )

    async def test_i_am_here_in_a_full_kitchen_is_409(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = launched(fabrique, cooks=4)
        other = fabrique.personne(household_of(fabrique, session)).id

        response = await post(application, cookie(fabrique.session(other)), session, "arrivals")

        assert (response.status_code, response.json()["code"]) == (409, "equipage_complet")

    async def test_an_outage_answers_the_appliance(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = started(fabrique)

        response = await post(
            application, cookie(fabrique.session(member)), session, "appliance-outages", {"appliance": "four"}
        )

        assert (response.status_code, response.json()) == (200, {"appliance": "four", "outcome": "applied"})

    async def test_a_return_answers_the_appliance(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = started(fabrique)
        outage(fabrique, member, session, "four")

        response = await post(
            application, cookie(fabrique.session(member)), session, "appliance-returns", {"appliance": "four"}
        )

        assert (response.status_code, response.json()) == (200, {"appliance": "four", "outcome": "applied"})

    async def test_the_kitchen_tells_both_phones_which_appliance_is_taken(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = started(fabrique)
        recipe = roast_waits(fabrique, session)
        outage(fabrique, member, session, "four")
        other = fabrique.personne(household_of(fabrique, session)).id

        response = await application.get(
            f"/api/v1/cooking-sessions/{session}/kitchen", headers=cookie(fabrique.session(other))
        )

        assert response.status_code == 200, response.text
        assert response.json()["appliances_out"] == [
            {
                "appliance": "four",
                "out_since": NOW.isoformat().replace("+00:00", "Z"),
                "waiting_recipes": [{"recipe_id": str(recipe), "removable": True}],
            }
        ]

    @pytest.mark.parametrize(
        ("path", "body", "code"),
        [
            ("cooks/{unknown}/departures", None, "cuisinier_introuvable"),
            ("appliance-outages", {"appliance": "friteuse"}, "appareil_introuvable"),
            ("appliance-returns", {"appliance": "friteuse"}, "appareil_introuvable"),
        ],
    )
    async def test_an_unknown_cook_or_appliance_is_404(
        self,
        application: httpx.AsyncClient,
        fabrique: Fabrique,
        path: str,
        body: dict[str, Any] | None,
        code: str,
    ) -> None:
        session, member, _ = started(fabrique)

        response = await post(
            application, cookie(fabrique.session(member)), session, path.format(unknown=uuid4()), body
        )

        assert (response.status_code, response.json()["code"]) == (404, code)

    async def test_a_member_gone_from_the_household_is_409(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False)
        fabrique.admin.execute(
            "update public.user_profile set household_id = %s where id = %s", (fabrique.foyer(), member)
        )
        other = fabrique.personne(household_of(fabrique, session)).id

        response = await post(
            application, cookie(fabrique.session(other)), session, f"cooks/{cooks[1]}/arrivals"
        )

        assert (response.status_code, response.json()["code"]) == (409, "cuisinier_hors_du_foyer")

    async def test_out_of_the_cooking_it_is_409_with_the_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, cooks = started(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'stopped' where id = %s", (session,))

        response = await post(
            application, cookie(fabrique.session(member)), session, f"cooks/{cooks[2]}/departures"
        )

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "stopped")

    async def test_another_household_is_404(self, application: httpx.AsyncClient, fabrique: Fabrique) -> None:
        session, _, cooks = started(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        response = await post(
            application, cookie(fabrique.session(stranger)), session, f"cooks/{cooks[2]}/departures"
        )

        assert (response.status_code, response.json()["code"]) == (404, "session_introuvable")

    async def test_an_appliance_code_out_of_shape_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = started(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "appliance-outages",
            {"appliance": "x" * 41},
        )

        assert response.status_code == 422, response.text

    async def test_resuming_an_empty_kitchen_out_of_the_crew_is_409(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[2], False)
        presence(fabrique, member, session, cooks[1], False)
        other = fabrique.personne(household_of(fabrique, session)).id

        response = await post(application, cookie(fabrique.session(other)), session, "resumptions")

        assert (response.status_code, response.json()["code"]) == (409, "personne_en_cuisine")

    async def test_an_absent_cook_s_done_is_409_with_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, cooks = started(fabrique)
        presence(fabrique, member, session, cooks[1], False)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "done", "target_id": "chop"},
        )

        assert (response.status_code, response.json()["code"]) == (409, "cuisinier_absent")
        assert response.json()["kitchen"]["my_absent_cook_id"] == cooks[1]
