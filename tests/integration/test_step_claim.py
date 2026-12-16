"""Prendre une étape de l'autre, « Aider Léa » (spec § 11.2, K11 ; critère 17), par
`public.cuisiner_prend_une_etape`.

Seule une étape à venir et déjà faisable de l'autre se prend, jamais sa carte en cours ; elle passe au
cuisinier de la personne. Chaque cas appelle la fonction comme la personne, à l'heure qu'il règle. Données
inventées ; un foyer neuf par cas.
"""

import threading
from collections import Counter
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import ready_session, wait_until_blocked
from test_kitchen_cards import NOW, STARTED_AT, cook_ids, launched, read, step
from test_plan_current_http import household_of
from test_step_done import call, written

pytestmark = pytest.mark.integration

CLAIM = "select public.cuisiner_prend_une_etape(%s, %s, %s, %s)"
DRAWS = 1000


class Kitchen:
    """Trois cuisiniers : 1, un membre ; 2, un cuisinier sans compte qu'il a ajouté ; 3, l'autre membre.

    L'autre a « dresser » en cours, « couper » et « servir » faisables après, « napper » qui attend la carte
    du membre. « Couper » pris passe avant la carte des deux premiers ; « servir », jamais.
    """

    def __init__(self, fabrique: Fabrique) -> None:
        self.fabrique = fabrique
        self.session = launched(fabrique, cooks=3)
        household = household_of(fabrique, self.session)
        self.member = fabrique.personne(household).id
        self.other = fabrique.personne(household).id
        for rank, person in ((1, self.member), (3, self.other)):
            fabrique.admin.execute(
                "update public.cook_session_cook set person_id = %s, display_name = null"
                " where session_id = %s and rank = %s",
                (person, self.session, rank),
            )
        fabrique.admin.execute(
            "update public.cook_session_cook set added_by = %s where session_id = %s and rank = 2",
            (self.member, self.session),
        )
        self.cooks = {rank: UUID(cook_id) for rank, cook_id in cook_ids(fabrique, self.session).items()}
        step(fabrique, self.session, "plate", 1, 3)
        step(fabrique, self.session, "slice", 2, 3)
        step(fabrique, self.session, "glaze", 3, 3, depends_on=("chop",))
        step(fabrique, self.session, "chop", 4, 1)
        step(fabrique, self.session, "whisk", 5, 2)
        step(fabrique, self.session, "serve", 6, 3)

    def claim(
        self, step_id: str, *, helped: int | None = 3, cook: int | None = None, person: UUID | None = None
    ) -> dict[str, Any]:
        result: dict[str, Any] = call(
            self.fabrique.admin,
            person or self.member,
            CLAIM,
            self.session,
            step_id,
            None if cook is None else self.cooks[cook],
            None if helped is None else self.cooks[helped],
        )
        return result

    def owners(self) -> dict[str, int | None]:
        rows = self.fabrique.admin.execute(
            "select step_id, cook_index from public.cook_step_state where session_id = %s", (self.session,)
        ).fetchall()
        return dict(rows)

    def written(self) -> dict[str, Any]:
        return written(self.fabrique, self.session) | {"owners": self.owners()}

    def set_step(self, step_id: str, **columns: object) -> None:
        assignments = ", ".join(f"{column} = %s" for column in columns)
        self.fabrique.admin.execute(
            f"update public.cook_step_state set {assignments} where session_id = %s and step_id = %s",  # noqa: S608
            (*columns.values(), self.session, step_id),
        )


def others_todo(kitchen: Kitchen, cook: int) -> list[dict[str, Any]]:
    kitchen_state = read(kitchen.fabrique, kitchen.session, cook, viewer=kitchen.member)
    todo: list[dict[str, Any]] = kitchen_state["others_todo"]
    return todo


class TestClaim:
    def test_the_step_passes_to_the_cook_of_the_person(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)

        assert kitchen.claim("slice") == {"status": "ok", "step_id": "slice"}
        assert kitchen.owners()["slice"] == 1
        helper = read(fabrique, kitchen.session, 1)
        assert (helper["current"]["step_id"], [card["step_id"] for card in helper["ahead"]]) == (
            "slice",
            ["chop"],
        )
        # « Napper » attend « couper », qui est au membre : elle ne vient pas en carte d'avance (0922).
        assert [card["step_id"] for card in read(fabrique, kitchen.session, 3)["ahead"]] == ["serve"]

    def test_the_shared_screen_takes_it_for_the_guest(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)

        assert kitchen.claim("slice", cook=2)["status"] == "ok"
        assert kitchen.owners()["slice"] == 2

    def test_the_shared_screen_takes_it_for_the_other_member(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)

        assert kitchen.claim("slice", cook=1, person=kitchen.other) == {"status": "ok", "step_id": "slice"}
        assert kitchen.owners()["slice"] == 1

    @pytest.mark.parametrize(
        ("last_activity", "expected"),
        [(STARTED_AT, NOW), (NOW - timedelta(minutes=1), NOW - timedelta(minutes=1))],
    )
    def test_it_moves_the_inputs_of_the_plan_and_an_old_activity(
        self, fabrique: Fabrique, last_activity: datetime, expected: datetime
    ) -> None:
        kitchen = Kitchen(fabrique)
        fabrique.admin.execute(
            "update public.cook_session set last_activity_at = %s where id = %s",
            (last_activity, kitchen.session),
        )
        before = kitchen.written()["session"]

        kitchen.claim("slice")

        after = kitchen.written()["session"]
        assert after["inputs_epoch"] == before["inputs_epoch"] + 1
        assert after["last_activity_at"] == expected
        assert after["last_gesture_at"] == before["last_gesture_at"]

    def test_taking_it_again_writes_nothing(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        kitchen.claim("slice")
        before = kitchen.written()

        assert kitchen.claim("slice") == {"status": "ok", "step_id": "slice"}
        assert kitchen.written() == before


class TestKitchen:
    def test_it_lists_the_ready_steps_of_the_others_in_plan_order(self, fabrique: Fabrique) -> None:
        # Ni leur carte en cours, ni une étape qui attend encore, ni une étape finie, ni une des siennes.
        kitchen = Kitchen(fabrique)
        step(fabrique, kitchen.session, "heat", 7, 3, label_code="preheat", text=None)
        step(fabrique, kitchen.session, "wipe", 8, 3, state="done", done_at=NOW)
        step(fabrique, kitchen.session, "skim", 9, 3, state="skipped")
        step(fabrique, kitchen.session, "rinse", 10, 1)

        assert others_todo(kitchen, 1) == [
            {"cook_id": str(kitchen.cooks[3]), "step_id": "slice", "label_code": None, "text": "Étape slice"},
            {"cook_id": str(kitchen.cooks[3]), "step_id": "serve", "label_code": None, "text": "Étape serve"},
            {"cook_id": str(kitchen.cooks[3]), "step_id": "heat", "label_code": "preheat", "text": None},
        ]
        assert [todo["step_id"] for todo in others_todo(kitchen, 2)] == ["slice", "serve", "heat", "rinse"]

    def test_a_cook_who_left_is_not_helped(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        fabrique.admin.execute(
            "update public.cook_session_cook set present = false, departed_at = %s"
            " where session_id = %s and rank = 3",
            (NOW, kitchen.session),
        )

        assert others_todo(kitchen, 1) == []


class TestTaken:
    def test_the_card_of_the_other_is_refused(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        before = kitchen.written()

        assert kitchen.claim("plate") == {"status": "etape_deja_prise"}
        assert kitchen.written() == before

    def test_a_step_taken_by_someone_else_is_refused(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        kitchen.claim("serve", cook=2)
        before = kitchen.written()

        assert kitchen.claim("serve") == {"status": "etape_deja_prise"}
        assert kitchen.written() == before

    @pytest.mark.parametrize("state", ["done", "skipped"])
    def test_a_finished_step_is_refused(self, fabrique: Fabrique, state: str) -> None:
        kitchen = Kitchen(fabrique)
        kitchen.set_step("slice", state=state, done_at=NOW if state == "done" else None)
        before = kitchen.written()

        assert kitchen.claim("slice") == {"status": "etape_deja_prise"}
        assert kitchen.written() == before


class TestStale:
    @pytest.mark.parametrize("step_id", ["glaze", "unknown", "rest", "dropped"])
    def test_a_step_that_is_not_to_take_is_refused(self, fabrique: Fabrique, step_id: str) -> None:
        # « napper » attend encore ; « repos » se fait seul ; « retirée » vient d'une recette retirée.
        kitchen = Kitchen(fabrique)
        step(fabrique, kitchen.session, "rest", 6, None, nature="alone")
        step(fabrique, kitchen.session, "dropped", 7, 3, state="dropped")
        before = kitchen.written()

        assert kitchen.claim(step_id) == {"status": "plan_perime"}
        assert kitchen.written() == before


class TestRefusals:
    def test_a_guest_another_person_added_does_not_act(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)

        refused = kitchen.claim("chop", cook=2, helped=1, person=kitchen.other)

        assert refused == {"status": "geste_d_un_autre_compte"}
        assert kitchen.owners()["chop"] == 1

    def test_a_person_out_of_the_crew_does_not_act(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        outsider = fabrique.personne(household_of(fabrique, kitchen.session)).id

        assert kitchen.claim("slice", person=outsider) == {"status": "geste_d_un_autre_compte"}

    def test_a_cook_of_another_session_is_not_helped(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        other_session = ready_session(fabrique, household_of(fabrique, kitchen.session))
        stranger = uuid4()
        fabrique.admin.execute(
            "insert into public.cook_session_cook (id, session_id, display_name, added_by, rank, present)"
            " values (%s, %s, 'Invité', %s, 3, true)",
            (stranger, other_session, kitchen.member),
        )

        result = call(fabrique.admin, kitchen.member, CLAIM, kitchen.session, "slice", None, stranger)

        assert result == {"status": "plan_perime"}
        assert kitchen.owners()["slice"] == 3

    def test_a_paused_session_is_refused_with_its_state(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        fabrique.admin.execute(
            "update public.cook_session set state = 'paused' where id = %s", (kitchen.session,)
        )

        assert kitchen.claim("slice") == {"status": "session_etat_incompatible", "state": "paused"}
        assert kitchen.owners()["slice"] == 3

    def test_another_household_does_not_find_the_session(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert kitchen.claim("slice", person=stranger) == {"status": "session_introuvable"}

    def test_an_account_without_household_is_refused(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)

        assert kitchen.claim("slice", person=fabrique.compte()) == {"status": "aucun_foyer"}

    @pytest.mark.parametrize("missing", [0, 1, 3])
    def test_a_missing_parameter_is_refused(self, fabrique: Fabrique, missing: int) -> None:
        kitchen = Kitchen(fabrique)
        parameters: list[object] = [kitchen.session, "slice", None, kitchen.cooks[3]]
        parameters[missing] = None

        assert call(fabrique.admin, kitchen.member, CLAIM, *parameters) == {"status": "parametre_invalide"}


def claim_elsewhere(results: dict[str, Any], kitchen: Kitchen, step_id: str) -> threading.Thread:
    def run() -> None:
        with connecte(DSN_ADMIN) as connection:
            results["claim"] = call(
                connection, kitchen.member, CLAIM, kitchen.session, step_id, None, kitchen.cooks[3]
            )

    phone = threading.Thread(target=run)
    phone.start()
    return phone


class TestLocks:
    def test_a_claim_waits_for_the_session_and_sees_the_card_given(self, fabrique: Fabrique) -> None:
        # « Fait » sur « dresser » donne « couper » à l'autre : la prise qui attendait la session le voit.
        kitchen = Kitchen(fabrique)
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (kitchen.session,))
            phone = claim_elsewhere(results, kitchen, "slice")
            wait_until_blocked(fabrique, "cuisiner_prend_une_etape")
            holder.execute(
                "update public.cook_step_state set state = 'done', done_at = %s"
                " where session_id = %s and step_id = 'plate'",
                (NOW, kitchen.session),
            )
        phone.join(10)

        assert results["claim"] == {"status": "etape_deja_prise"}

    def test_every_step_is_locked_before_the_step_is_read(self, fabrique: Fabrique) -> None:
        kitchen = Kitchen(fabrique)
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute(
                "select 1 from public.cook_step_state where session_id = %s and step_id = 'whisk' for update",
                (kitchen.session,),
            )
            phone = claim_elsewhere(results, kitchen, "slice")
            wait_until_blocked(fabrique, "cuisiner_prend_une_etape")
        phone.join(10)

        assert results["claim"]["status"] == "ok"

    def test_two_phones_taking_the_same_step_one_gets_it(self, fabrique: Fabrique) -> None:
        # Critère 17 : le membre et l'écran du cuisinier sans compte prennent « servir » au même instant.
        kitchen = Kitchen(fabrique)
        start = threading.Barrier(2)
        outcomes: dict[int, list[str]] = {1: [], 2: []}
        errors: list[BaseException] = []

        def phone(cook: int) -> None:
            try:
                with connecte(DSN_ADMIN) as connection:
                    for _ in range(DRAWS):
                        start.wait(10)
                        result = call(
                            connection,
                            kitchen.member,
                            CLAIM,
                            kitchen.session,
                            "serve",
                            kitchen.cooks[cook],
                            kitchen.cooks[3],
                        )
                        outcomes[cook].append(result["status"])
                        start.wait(10)
                        if cook == 1:
                            kitchen.set_step("serve", cook_index=3)
                        start.wait(10)
            except BaseException as error:
                errors.append(error)
                start.abort()

        phones = [threading.Thread(target=phone, args=(cook,)) for cook in (1, 2)]
        for each in phones:
            each.start()
        for each in phones:
            each.join(300)

        assert errors == []
        draws = Counter(zip(outcomes[1], outcomes[2], strict=True))
        assert set(draws) <= {("ok", "etape_deja_prise"), ("etape_deja_prise", "ok")}
        assert sum(draws.values()) == DRAWS
        assert len(draws) == 2, draws
