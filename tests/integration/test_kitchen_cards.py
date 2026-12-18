"""La cuisine d'un cuisinier, lue par `private.cuisiner_cuisine` (spec § 11.1, § 11.2, K11).

La carte en cours se dérive des étapes copiées à « C'est parti ! », jamais stockée. Chaque cas pose ses
étapes à la main sur une session lancée, et lit à l'heure qu'il choisit. Données inventées ; un foyer neuf
par cas.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique
from _plan import one, start_cooking
from test_plan_current_http import pose
from test_plan_worker import kitchen

pytestmark = pytest.mark.integration

STARTED_AT = datetime.fromisoformat("2026-11-12T18:00:00+00:00")
NOW = STARTED_AT + timedelta(minutes=40)
RECIPE = uuid4()


def launched(fabrique: Fabrique, cooks: int = 2) -> UUID:
    """Une session en cuisine depuis `STARTED_AT`, sur un plan posé, sans aucune étape copiée."""
    session = kitchen(fabrique, recipes=1, cooks=cooks)
    pose(fabrique, session)
    start_cooking(fabrique, session, STARTED_AT)
    return session


def step(
    fabrique: Fabrique,
    session: UUID,
    step_id: str,
    rank: int,
    cook: int | None,
    *,
    nature: str = "hands",
    depends_on: tuple[str, ...] = (),
    state: str = "todo",
    done_at: datetime | None = None,
    text: str | None = None,
    label_code: str | None = None,
    appliance: str | None = None,
    duration_min: int = 10,
) -> None:
    fabrique.admin.execute(
        "insert into public.cook_step_state (session_id, step_id, recipe_ids, origin_step_ids, rank,"
        " label_code, text, nature, duration_min, appliance, temperature, depends_on, cook_index, state,"
        " done_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, null, %s, %s, %s, %s)",
        (
            session,
            step_id,
            [RECIPE],
            [step_id],
            rank,
            label_code,
            text if text or label_code else f"Étape {step_id}",
            nature,
            duration_min,
            appliance,
            list(depends_on),
            cook,
            state,
            done_at or (STARTED_AT + timedelta(minutes=rank) if state == "done" else None),
        ),
    )


def timer(
    fabrique: Fabrique, session: UUID, step_id: str | None, ends_at: datetime, state: str = "running"
) -> UUID:
    timer_id = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_timer (id, session_id, step_id, kind, label_code, minutes, started_at,"
        " ends_at, state, done_at, recipe_ids)"
        " values (%s, %s, %s, %s, %s, 10, %s, %s, %s, %s, %s)",
        (
            timer_id,
            session,
            step_id,
            "custom" if step_id is None else "step",
            "custom_timer" if step_id is None else None,
            ends_at - timedelta(minutes=10),
            ends_at,
            state,
            ends_at if state == "done" else None,
            [RECIPE],
        ),
    )
    return timer_id


def read(
    fabrique: Fabrique, session: UUID, cook: int | None, now: datetime = NOW, viewer: UUID | None = None
) -> dict[str, Any]:
    kitchen_state: dict[str, Any] = one(
        fabrique, "select private.cuisiner_cuisine(%s, %s, %s, %s) as kitchen", session, cook, viewer, now
    )["kitchen"]
    return kitchen_state


def iso(instant: datetime) -> str:
    return instant.isoformat()


def card(step_id: str, **overrides: object) -> dict[str, Any]:
    return {
        "step_id": step_id,
        "nature": "hands",
        "label_code": None,
        "text": f"Étape {step_id}",
        "duration_min": 10,
        "appliance": None,
        "temperature": None,
        "recipe_ids": [str(RECIPE)],
        "ingredients": [],
        "passable": True,
    } | overrides


def cook_ids(fabrique: Fabrique, session: UUID) -> dict[int, str]:
    rows = fabrique.admin.execute(
        "select rank, id from public.cook_session_cook where session_id = %s order by rank", (session,)
    ).fetchall()
    return {rank: str(cook_id) for rank, cook_id in rows}


class TestTheCurrentCard:
    def test_the_current_card_is_the_first_ready_step_of_the_cook_in_plan_order(
        self, fabrique: Fabrique
    ) -> None:
        session = launched(fabrique)
        step(fabrique, session, "a", 1, None, nature="alone")
        step(fabrique, session, "b", 2, 1, depends_on=("a",))
        step(fabrique, session, "c", 3, 1)
        step(fabrique, session, "d", 4, 1)
        step(fabrique, session, "e", 5, 2)

        kitchen_state = read(fabrique, session, 1)

        assert kitchen_state["current"] == card("c") | {"given_at": iso(STARTED_AT)}
        assert kitchen_state["waiting_for"] == []

    def test_a_done_skipped_or_dropped_step_is_never_the_current_card(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "a", 1, 1, state="done")
        step(fabrique, session, "b", 2, 1, state="skipped")
        step(fabrique, session, "c", 3, 1, state="dropped")
        step(fabrique, session, "d", 4, 1)

        assert read(fabrique, session, 1)["current"]["step_id"] == "d"

    def test_a_card_is_given_when_its_cook_and_its_dependencies_are_both_free(
        self, fabrique: Fabrique
    ) -> None:
        # La durée réelle d'une étape se mesure de là (S12).
        session = launched(fabrique)
        step(fabrique, session, "own", 1, 1, state="done", done_at=STARTED_AT + timedelta(minutes=12))
        step(fabrique, session, "other", 2, 2, state="done", done_at=STARTED_AT + timedelta(minutes=20))
        step(fabrique, session, "next", 3, 1, depends_on=("other",))
        step(fabrique, session, "later", 4, 1, depends_on=("own",))

        current = read(fabrique, session, 1)["current"]

        assert (current["step_id"], current["given_at"]) == ("next", iso(STARTED_AT + timedelta(minutes=20)))
        fabrique.admin.execute(
            "update public.cook_step_state set done_at = %s where session_id = %s and step_id = 'own'",
            (STARTED_AT + timedelta(minutes=30), session),
        )
        assert read(fabrique, session, 1)["current"]["given_at"] == iso(STARTED_AT + timedelta(minutes=30))

    def test_a_step_without_you_is_nobody_s_card(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "a", 1, None, nature="alone")

        kitchen_state = read(fabrique, session, 1)

        assert (kitchen_state["current"], kitchen_state["waiting_for"], kitchen_state["ahead"]) == (
            None,
            [],
            [],
        )


class TestAStepWithoutExit:
    """Une cuisson attend « Sorti » ; un repos, un préchauffage, que nul ne sort, finit à son minuteur."""

    @pytest.mark.parametrize(
        ("appliance", "label_code"), [(None, None), ("four", "preheat")], ids=["rest", "preheat"]
    )
    def test_it_is_finished_when_its_timer_ends(
        self, fabrique: Fabrique, appliance: str | None, label_code: str | None
    ) -> None:
        session = launched(fabrique)
        step(fabrique, session, "wait", 1, None, nature="alone", appliance=appliance, label_code=label_code)
        step(fabrique, session, "next", 2, 1, depends_on=("wait",))
        ends_at = NOW - timedelta(minutes=2)
        timer(fabrique, session, "wait", ends_at)

        assert read(fabrique, session, 1)["current"]["given_at"] == iso(ends_at)
        assert read(fabrique, session, 1, now=ends_at)["current"]["given_at"] == iso(ends_at)
        before = read(fabrique, session, 1, now=ends_at - timedelta(seconds=1))
        assert (before["current"], before["waiting_for"]) == (None, [{"step_id": "wait", "ready_in_min": 1}])

    def test_a_cooking_waits_for_its_exit_even_once_its_timer_rang(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "bake", 1, None, nature="alone", appliance="four")
        step(fabrique, session, "next", 2, 1, depends_on=("bake",))
        timer(fabrique, session, "bake", NOW - timedelta(minutes=2))

        assert read(fabrique, session, 1)["current"] is None

    def test_a_cancelled_timer_finishes_nothing(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "rest", 1, None, nature="alone")
        step(fabrique, session, "next", 2, 1, depends_on=("rest",))
        timer(fabrique, session, "rest", NOW - timedelta(minutes=2), state="cancelled")

        assert read(fabrique, session, 1)["current"] is None


class TestNothingReady:
    def test_the_cook_waits_for_what_his_next_step_needs(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "peel", 1, 2, state="done")
        step(fabrique, session, "simmer", 2, None, nature="alone", appliance="plaques")
        step(fabrique, session, "chop", 3, 2)
        step(fabrique, session, "bake", 4, None, nature="alone", appliance="four")
        step(fabrique, session, "serve", 5, 1, depends_on=("peel", "simmer", "chop", "bake"))
        step(fabrique, session, "plate", 6, 1, depends_on=("serve",))
        timer(fabrique, session, "simmer", NOW - timedelta(minutes=20), state="cancelled")
        timer(fabrique, session, "simmer", NOW + timedelta(minutes=5, seconds=1))
        timer(fabrique, session, "bake", NOW - timedelta(minutes=1))

        kitchen_state = read(fabrique, session, 1)

        assert kitchen_state["current"] is None
        assert kitchen_state["waiting_for"] == [
            {"step_id": "simmer", "ready_in_min": 6},
            {"step_id": "chop", "ready_in_min": None},
            {"step_id": "bake", "ready_in_min": 0},
        ]

    def test_a_cook_with_nothing_left_waits_for_nothing(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "a", 1, 1, state="done")
        step(fabrique, session, "b", 2, 2)

        kitchen_state = read(fabrique, session, 1)

        assert (kitchen_state["current"], kitchen_state["waiting_for"], kitchen_state["ahead"]) == (
            None,
            [],
            [],
        )


class TestTheCardsAhead:
    def test_six_cards_of_the_cook_follow_the_current_one_in_plan_order(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "current", 1, 1)
        for rank in range(2, 10):
            step(fabrique, session, f"s{rank}", rank, 1 if rank != 3 else 2)

        ahead = read(fabrique, session, 1)["ahead"]

        assert [card["step_id"] for card in ahead] == ["s2", "s4", "s5", "s6", "s7", "s8"]

    def test_a_card_ahead_says_when_its_timer_frees_it_and_whether_it_can_be_put_off(
        self, fabrique: Fabrique
    ) -> None:
        session = launched(fabrique)
        step(fabrique, session, "bake", 1, None, nature="alone")
        step(fabrique, session, "mix", 2, 1)
        step(fabrique, session, "take_out", 3, 1, depends_on=("bake",))
        step(fabrique, session, "slice", 4, 1, depends_on=("take_out",))
        step(fabrique, session, "done_already", 5, 2, depends_on=("slice",), state="done")
        ends_at = NOW + timedelta(minutes=7)
        timer(fabrique, session, "bake", ends_at)
        timer(fabrique, session, "bake", NOW + timedelta(minutes=30), state="cancelled")

        kitchen_state = read(fabrique, session, 1)

        assert kitchen_state["current"] == card("mix") | {"given_at": iso(STARTED_AT)}
        assert kitchen_state["ahead"] == [
            card("take_out", passable=False) | {"not_before": iso(ends_at), "after_done_min": None},
            card("slice") | {"not_before": None, "after_done_min": None},
        ]

    def test_a_card_ahead_behind_a_step_not_yet_started_on_its_own_waits_for_its_whole_duration(
        self, fabrique: Fabrique
    ) -> None:
        # Sans réseau, l'écran montrait « Sortir » dès le « Fait » d'avant, le gâteau pas encore au four : la
        # cuisson ne part qu'à la fin du préchauffage, ou au « Fait » qui la libère, et dure ses 10 minutes.
        session = launched(fabrique)
        step(fabrique, session, "preheat", 1, None, nature="alone")
        step(fabrique, session, "mix", 2, 1)
        step(fabrique, session, "bake", 3, None, nature="alone", depends_on=("preheat",))
        step(fabrique, session, "take_out", 4, 1, depends_on=("bake",))
        step(fabrique, session, "simmer", 5, None, nature="alone", depends_on=("mix",))
        step(fabrique, session, "serve", 6, 1, depends_on=("simmer",))
        preheated_at = NOW + timedelta(minutes=7)
        timer(fabrique, session, "preheat", preheated_at)

        kitchen_state = read(fabrique, session, 1)

        assert kitchen_state["current"]["step_id"] == "mix"
        assert [(card["step_id"], card["not_before"]) for card in kitchen_state["ahead"]] == [
            ("take_out", iso(preheated_at + timedelta(minutes=10))),
            ("serve", None),
        ], "au plus tôt : la fin du préchauffage plus la cuisson ; sans heure derrière une carte du cuisinier"

    def test_a_card_ahead_behind_a_step_the_current_card_starts_says_how_long_after_its_done(
        self, fabrique: Fabrique
    ) -> None:
        # Sans réseau, « Couper le feu » venait dès le « Fait » de « Faire revenir », sans « Pas avant » : le
        # chili mijote seul 20 minutes à partir de ce « Fait », qu'aucune lecture ne peut dater d'avance.
        session = launched(fabrique)
        step(fabrique, session, "fry_onions", 1, 1)
        step(
            fabrique, session, "simmer", 2, None, nature="alone", depends_on=("fry_onions",), duration_min=20
        )
        step(fabrique, session, "rest", 3, None, nature="alone", duration_min=5, depends_on=("simmer",))
        step(fabrique, session, "bake", 4, None, nature="alone")
        step(fabrique, session, "turn_off", 5, 1, depends_on=("simmer",))
        step(fabrique, session, "serve", 6, 1, depends_on=("rest",))
        step(fabrique, session, "plate", 7, 1, depends_on=("bake", "simmer"))
        step(fabrique, session, "grate", 8, 1)
        step(fabrique, session, "garnish", 9, None, nature="alone", depends_on=("grate",))
        step(fabrique, session, "taste", 10, 1, depends_on=("garnish",))
        step(fabrique, session, "stir", 11, 1, depends_on=("fry_onions",))
        baked_at = NOW + timedelta(minutes=30)
        timer(fabrique, session, "bake", baked_at)

        kitchen_state = read(fabrique, session, 1)

        assert kitchen_state["current"]["step_id"] == "fry_onions"
        when = [
            (card["step_id"], card["not_before"], card["after_done_min"]) for card in kitchen_state["ahead"]
        ]
        assert when == [
            ("turn_off", None, 20),
            ("serve", None, 25),
            ("plate", iso(baked_at), 20),
            ("grate", None, None),
            ("taste", None, None),
            ("stir", None, None),
        ], "les minutes après le « Fait » de la carte en cours ; rien derrière une autre carte du cuisinier"

    def test_a_card_ahead_waiting_for_another_cook_s_step_is_not_given(self, fabrique: Fabrique) -> None:
        # Sans réseau, l'écran prend la première carte d'avance : celle qui attend l'étape de Léa, pas faite,
        # ne viendrait pas en ligne non plus. La carte suivante faisable vient avant.
        session = launched(fabrique)
        step(fabrique, session, "peel_vegetables", 1, 1)
        step(fabrique, session, "peel_potatoes", 2, 2)
        step(fabrique, session, "rub_chicken", 3, 1, depends_on=("peel_potatoes",))
        step(fabrique, session, "sweat_onion", 4, 1, depends_on=("peel_vegetables",))
        step(fabrique, session, "season_chicken", 5, 1, depends_on=("rub_chicken",))
        step(fabrique, session, "stir", 6, 1, depends_on=("sweat_onion",))

        ahead = read(fabrique, session, 1)["ahead"]

        assert [card["step_id"] for card in ahead] == ["sweat_onion", "stir"]


class TestTheWholeSession:
    def test_progress_counts_done_steps_out_of_those_not_dropped(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "a", 1, 1, state="done")
        step(fabrique, session, "b", 2, 1, state="skipped")
        step(fabrique, session, "c", 3, 1, state="dropped")
        step(fabrique, session, "d", 4, 2)
        step(fabrique, session, "e", 5, None, nature="alone")

        assert read(fabrique, session, 1)["progress"] == {"done": 1, "total": 4}, (
            "une étape passée reste à finir, comme « Terminer quand même » la nomme"
        )

    def test_the_finish_is_the_current_plan_s_moved_by_the_pauses(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        finish_min = one(
            fabrique,
            "select p.finish_min from public.cook_plan p"
            " join public.cook_session s on s.current_plan_id = p.id where s.id = %s",
            session,
        )["finish_min"]
        planned = STARTED_AT + timedelta(minutes=finish_min)
        fabrique.admin.execute(
            "insert into public.cook_plan (session_id, household_id, version, inputs_epoch, chain_gap,"
            " leave_min, finish_min, sequential_min, steps, phrases, bottleneck, bounds, created_at)"
            " select session_id, household_id, md5('replaced'), inputs_epoch, chain_gap, leave_min,"
            " finish_min + 60, sequential_min, steps, phrases, bottleneck, bounds,"
            " created_at - interval '1 hour'"
            " from public.cook_plan where session_id = %s",
            (session,),
        )
        assert read(fabrique, session, 1)["finish_at"] == iso(planned)

        fabrique.admin.execute(
            "insert into public.cook_pause (session_id, from_at, to_at) values (%s, %s, %s), (%s, %s, null)",
            (
                session,
                STARTED_AT + timedelta(minutes=5),
                STARTED_AT + timedelta(minutes=8),
                session,
                NOW - timedelta(minutes=4),
            ),
        )

        assert read(fabrique, session, 1)["finish_at"] == iso(planned + timedelta(minutes=7))

    def test_the_others_show_their_card_and_every_guest_by_name(self, fabrique: Fabrique) -> None:
        """`name` nomme tout invité du foyer, comme l'équipage et le plan ; `display_name` reste réservé à qui
        l'a ajouté, le web y reconnaît ses propres invités."""
        session = launched(fabrique, cooks=4)
        household = one(fabrique, "select household_id from public.cook_session where id = %s", session)
        reader = fabrique.personne(household["household_id"]).id
        member = fabrique.personne(household["household_id"]).id
        for rank, columns in (
            (1, "added_by = %(reader)s"),
            (2, "person_id = %(member)s, display_name = null"),
            (3, "added_by = %(member)s"),
            (4, "present = false, departed_at = %(now)s"),
        ):
            fabrique.admin.execute(
                f"update public.cook_session_cook set {columns}"  # noqa: S608 : des colonnes fixes
                " where session_id = %(session)s and rank = %(rank)s",
                {"reader": reader, "member": member, "now": NOW, "session": session, "rank": rank},
            )
        step(fabrique, session, "mine", 1, 1)
        step(fabrique, session, "guest", 2, 3, text="<b>Râpe</b> le fromage")
        step(fabrique, session, "salt", 3, 2, label_code="preheat", text=None)
        ids = cook_ids(fabrique, session)

        assert read(fabrique, session, 2, viewer=member)["others"] == [
            {"cook_id": ids[1], "person_id": None, "display_name": None, "name": "Invité 1",
             "current": {"step_id": "mine", "label_code": None, "text": "Étape mine"}},
            {"cook_id": ids[3], "person_id": None, "display_name": "Invité 3", "name": "Invité 3",
             "current": {"step_id": "guest", "label_code": None, "text": "<b>Râpe</b> le fromage"}},
        ]  # fmt: skip
        assert read(fabrique, session, 1, viewer=reader)["others"] == [
            {"cook_id": ids[2], "person_id": str(member), "display_name": None, "name": None,
             "current": {"step_id": "salt", "label_code": "preheat", "text": None}},
            {"cook_id": ids[3], "person_id": None, "display_name": None, "name": "Invité 3",
             "current": {"step_id": "guest", "label_code": None, "text": "<b>Râpe</b> le fromage"}},
        ]  # fmt: skip

    def test_running_timers_ring_from_their_end_soonest_first(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "bake", 1, None, nature="alone")
        later = timer(fabrique, session, None, NOW + timedelta(minutes=3))
        ringing = timer(fabrique, session, "bake", NOW)
        timer(fabrique, session, None, NOW - timedelta(minutes=1), state="done")
        timer(fabrique, session, None, NOW - timedelta(minutes=2), state="cancelled")

        timers = read(fabrique, session, 1)["timers"]

        assert timers == [
            {
                "id": str(ringing),
                "step_id": "bake",
                "ends_at": iso(NOW),
                "label_code": None,
                "appliance": None,
                "recipe_ids": [str(RECIPE)],
                "state": "ringing",
            },
            {
                "id": str(later),
                "step_id": None,
                "ends_at": iso(NOW + timedelta(minutes=3)),
                "label_code": "custom_timer",
                "appliance": None,
                "recipe_ids": [str(RECIPE)],
                "state": "running",
            },
        ]

    def test_a_member_outside_the_crew_reads_the_session_without_a_card(self, fabrique: Fabrique) -> None:
        session = launched(fabrique)
        step(fabrique, session, "a", 1, 1)

        kitchen_state = read(fabrique, session, None)

        assert kitchen_state["session_state"] == "cooking"
        assert (kitchen_state["current"], kitchen_state["waiting_for"], kitchen_state["ahead"]) == (
            None,
            [],
            [],
        )
        assert [other["cook_id"] for other in kitchen_state["others"]] == list(
            cook_ids(fabrique, session).values()
        )

    def test_a_session_not_yet_started_has_no_card_and_no_finish(self, fabrique: Fabrique) -> None:
        session = kitchen(fabrique, recipes=1, cooks=1)

        kitchen_state = read(fabrique, session, 1)

        assert kitchen_state == {
            "session_state": "ready",
            "current": None,
            "waiting_for": [],
            "ahead": [],
            "progress": {"done": 0, "total": 0},
            "finish_at": None,
            "others": [],
            "others_todo": [],
            "timers": [],
        }
