"""Le dressage dans la base (plan Cuisiner C6a ; A22) : posé à la fin de la cuisine, les objectifs, et où
ranger (spec § 12.3, critère 38)."""

import json
from typing import Any
from uuid import UUID, uuid4

import pytest
from _dressage import Eater, Table, containers_of
from _fabrique import Fabrique
from _plan import one
from _retenu import comme
from test_cooking_end import END, last_card
from test_step_done import done

pytestmark = pytest.mark.integration

ONLY_POPOTE_API = (
    "select has_function_privilege(%s, 'public.cuisiner_cibles_du_dressage(uuid, uuid)', 'execute')"
)

PLACE = "select public.cuisiner_place_les_barquettes(%s, %s, %s)"


def place(eater: Eater, session: UUID, places: Any, version: int = 1) -> dict[str, Any]:
    ((result,),) = comme(eater.person, PLACE, session, version, json.dumps(places))
    return result  # type: ignore[no-any-return]


def freezer_of(table: Table, session: UUID, recipe: UUID) -> dict[str, int] | None:
    freezer: dict[str, int] | None = one(
        table.fabrique,
        "select freezer from public.cook_dressing_recipe where session_id = %s and recipe_id = %s",
        session,
        recipe,
    )["freezer"]
    return freezer


def version_of(table: Table, session: UUID) -> int:
    version: int = one(
        table.fabrique, "select dressing_version from public.cook_session where id = %s", session
    )["dressing_version"]
    return version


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


class TestThePlaces:
    def test_the_places_advance_the_version_once(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        places = [{"recipe_id": str(recipe), "person_id": str(sam.person), "freezer": 1}]

        first, again = place(sam, session, places), place(sam, session, places, version=2)

        assert (first, again) == ({"status": "ok", "version": 2}, {"status": "ok", "version": 2})
        assert freezer_of(table, session, recipe) == {str(sam.person): 1}

    @pytest.mark.parametrize(
        "places",
        [
            pytest.param(
                lambda recipe, person: {"recipe_id": recipe, "person_id": person, "freezer": 1}, id="objet"
            ),
            pytest.param(lambda recipe, person: [], id="vide"),
            pytest.param(
                lambda recipe, person: [{"recipe_id": recipe, "person_id": person}], id="sans compte"
            ),
            pytest.param(
                lambda recipe, person: [
                    {"recipe_id": recipe, "person_id": person, "freezer": 1, "fridge": 3}
                ],
                id="clé de trop",
            ),
            pytest.param(
                lambda recipe, person: [{"recipe_id": recipe, "person_id": person, "freezer": -1}],
                id="négatif",
            ),
            pytest.param(
                lambda recipe, person: [{"recipe_id": recipe, "person_id": person, "freezer": 41}], id="trop"
            ),
            pytest.param(
                lambda recipe, person: [{"recipe_id": recipe, "person_id": person, "freezer": 1.5}],
                id="décimal",
            ),
            pytest.param(
                lambda recipe, person: [{"recipe_id": recipe, "person_id": person, "freezer": "1"}],
                id="texte",
            ),
            pytest.param(
                lambda recipe, person: [{"recipe_id": recipe, "person_id": "sam", "freezer": 1}], id="nom"
            ),
            pytest.param(
                lambda recipe, person: [{"recipe_id": recipe, "person_id": person, "freezer": 1}] * 2,
                id="deux fois",
            ),
        ],
    )
    def test_malformed_places_write_nothing(self, table: Table, places: Any) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        result = place(sam, session, places(str(recipe), str(sam.person)))

        assert result == {"status": "parametre_invalide"}
        assert (freezer_of(table, session, recipe), version_of(table, session)) == (None, 1)

    def test_a_stale_version_writes_nothing(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        places = [{"recipe_id": str(recipe), "person_id": str(sam.person), "freezer": 1}]

        assert place(sam, session, places, version=2) == {"status": "version_perimee", "version": 1}
        assert freezer_of(table, session, recipe) is None

    def test_a_recipe_not_cooked_takes_no_place(self, table: Table) -> None:
        sam = table.eater()
        kept, dropped = table.rice_and_chicken(), table.rice_and_chicken("Riz au poulet, bis")
        session = table.to_store(kept, dropped=[dropped])
        places = [{"recipe_id": str(dropped), "person_id": str(sam.person), "freezer": 1}]

        assert place(sam, session, places) == {"status": "recette_non_dressee"}

    def test_another_household_finds_no_session(self, table: Table) -> None:
        table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        stranger = Table(table.fabrique, table.kitchen).eater()
        places = [{"recipe_id": str(recipe), "person_id": str(stranger.person), "freezer": 1}]

        assert place(stranger, session, places) == {"status": "session_introuvable"}
        assert place(stranger, uuid4(), places) == {"status": "session_introuvable"}

    def test_a_stored_session_takes_no_place(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        table.fabrique.admin.execute(
            "update public.cook_session set state = 'stored' where id = %s", (session,)
        )
        places = [{"recipe_id": str(recipe), "person_id": str(sam.person), "freezer": 1}]

        assert place(sam, session, places) == {"status": "session_etat_incompatible", "state": "stored"}

    def test_a_new_count_or_split_forgets_the_places_and_a_weighing_keeps_them(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        places = [{"recipe_id": str(recipe), "person_id": str(sam.person), "freezer": 1}]
        admin = table.fabrique.admin

        place(sam, session, places)
        admin.execute(
            "update public.cook_dressing_recipe set weighed_g = 1400 where session_id = %s", (session,)
        )
        assert freezer_of(table, session, recipe) == {str(sam.person): 1}
        admin.execute(
            "update public.cook_dressing_recipe set containers = 5 where session_id = %s", (session,)
        )
        assert freezer_of(table, session, recipe) is None

        place(sam, session, places, version=2)
        admin.execute(
            "update public.cook_dressing_recipe set split = %s where session_id = %s",
            (json.dumps({str(sam.person): 5}), session),
        )
        assert freezer_of(table, session, recipe) is None
