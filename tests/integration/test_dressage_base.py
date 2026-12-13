"""Le dressage dans la base (plan Cuisiner C6a ; A22) : posé à la fin de la cuisine, et les objectifs."""

from typing import Any
from uuid import UUID

import pytest
from _dressage import Table, containers_of
from _fabrique import Fabrique
from _plan import one
from test_cooking_end import END, last_card
from test_step_done import done

pytestmark = pytest.mark.integration

ONLY_POPOTE_API = (
    "select has_function_privilege(%s, 'public.cuisiner_cibles_du_dressage(uuid, uuid)', 'execute')"
)


class TestTheBase:
    def test_the_end_of_cooking_prepares_the_dressing(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)

        done(fabrique, member, session, "plate", now=END)

        row = one(
            fabrique,
            "select d.cooked, d.containers, d.split, d.weighed_g,"
            " d.snapshot ->> 'title' = recipe.title as titled, d.snapshot -> 'lines' as lines"
            "  from public.cook_dressing_recipe d join public.recipe recipe on recipe.id = d.recipe_id"
            " where d.session_id = %s",
            session,
        )
        assert row == {
            "cooked": True,
            "containers": 2,
            "split": None,
            "weighed_g": None,
            "titled": True,
            "lines": [],
        }

    def test_only_the_api_reads_the_targets(self, fabrique: Fabrique) -> None:
        roles = ("popote_api", "authenticated", "anon", "service_role", "popote_internal")

        allowed = [one(fabrique, ONLY_POPOTE_API + " as allowed", role)["allowed"] for role in roles]

        assert allowed == [True, False, False, False, False]

    def test_the_targets_are_given_for_a_member_of_the_session_only(self, table: Table) -> None:
        sam = table.eater((2400, 120))
        session = table.to_store(table.rice_and_chicken())
        stranger = Table(table.fabrique, table.kitchen).eater((2000, 100))

        def targets(person: UUID) -> list[tuple[Any, ...]]:
            return table.fabrique.admin.execute(
                "select person_id, kcal, protein_g from public.cuisiner_cibles_du_dressage(%s, %s)",
                (session, person),
            ).fetchall()

        assert [(row[0], int(row[1]), int(row[2])) for row in targets(sam.person)] == [
            (sam.person, 2400, 120)
        ]
        assert targets(stranger.person) == []

    def test_preparing_twice_keeps_the_first_dressing(self, table: Table) -> None:
        table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        table.fabrique.admin.execute(
            "update public.cook_dressing_recipe set containers = 2 where session_id = %s", (session,)
        )

        table.fabrique.admin.execute("select private.cuisiner_prepare_le_dressage(%s)", (session,))

        assert containers_of(table, session, recipe) == 2
