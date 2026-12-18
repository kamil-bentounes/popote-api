"""Ranger dans la base (plan Cuisiner C7b ; spec § 12.2 à § 12.4 ; A4, T5) : les barquettes, le placard et la
session rangée, toutes ou aucune, une fois."""

import json
import threading
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from _connexions import DSN_API, connecte
from _dressage import Eater, Table
from _plan import one, wait_until_blocked

from popote_api.domain.rangement import Consume, SetTo, fridge_until

pytestmark = pytest.mark.integration

PARIS = ZoneInfo("Europe/Paris")
STORE = "select public.cuisiner_range_la_session(%s, %s, %s, %s, %s, %s, %s)"


def today(table: Table) -> date:
    day: date = one(table.fabrique, "select (public.maintenant() at time zone 'Europe/Paris')::date as day")[
        "day"
    ]
    return day


def lot(recipe: UUID, eater: Eater, location: str = "frigo") -> dict[str, Any]:
    return {
        "recipe_id": str(recipe),
        "for_user_id": str(eater.person),
        "location": location,
        "grams": 362.5,
        "kcal": 530,
        "protein_g": 41.5,
        "fiber_g": 1.4,
        "carb_g": 70,
        "fat_g": 4,
        "kcal_margin": 26,
        "protein_g_margin": 2,
    }


def store(
    table: Table,
    eater: Eater,
    session: UUID,
    lots: list[dict[str, Any]],
    *,
    debits: Sequence[Consume | SetTo | dict[str, Any]] = (),
    cooked_on: date | None = None,
    version: int = 1,
    key: UUID | None = None,
    connection: psycopg.Connection[tuple[object, ...]] | None = None,
) -> dict[str, Any]:
    parameters = (
        eater.person,
        session,
        key or uuid4(),
        version,
        cooked_on or today(table),
        json.dumps(lots),
        json.dumps([debit if isinstance(debit, dict) else debit.as_json() for debit in debits]),
    )
    if connection is not None:
        row = connection.execute(STORE, parameters).fetchone()
        assert row is not None
        return row[0]  # type: ignore[return-value]
    with connecte(DSN_API) as api:
        row = api.execute(STORE, parameters).fetchone()
        api.commit()
    assert row is not None
    return row[0]  # type: ignore[return-value]


def portions_of(table: Table, session: UUID) -> list[dict[str, Any]]:
    cursor = table.fabrique.admin.execute(
        "select p.id, p.label, p.location, p.prepared_at, p.frozen_at, p.expires_at, p.source, p.for_user_id,"
        "       p.recipe_id, p.cycle_id, p.values_unknown, e.by_user_id as dressed_by"
        "  from public.portion p join public.portion_event e on e.portion_id = p.id and e.kind = 'dressee'"
        " where p.cook_session_id = %s order by p.location desc, p.created_at",
        (session,),
    )
    names = [column.name for column in cursor.description or []]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def state_of(table: Table, session: UUID) -> str:
    state: str = one(table.fabrique, "select state from public.cook_session where id = %s", session)["state"]
    return state


def shelf(table: Table, food: UUID, quantity: str, unit: str | None, *, age_days: int) -> UUID:
    row = one(
        table.fabrique,
        "insert into public.stock_item (household_id, label, food_id, quantity, unit, location, created_at)"
        " values (%s, 'placard', %s, %s, %s, 'placard', now() - %s) returning id",
        table.household,
        food,
        quantity,
        unit,
        timedelta(days=age_days),
    )
    return UUID(str(row["id"]))


def brought(table: Table, line: UUID, quantity: str, *, age_days: int) -> None:
    """Ce que la coche de la ligne de recette `line`, à confirmer, a fait entrer (0700) : sans aliment."""
    table.fabrique.admin.execute(
        "insert into public.stock_item"
        " (household_id, label, quantity, unit, location, source, shopping_line_id, created_at)"
        " values (%s, 'Pavés de saumon', %s, 'u', 'frigo', 'courses', %s, now() - %s)",
        (table.household, quantity, f"label:a-confirmer--{line}", timedelta(days=age_days)),
    )


def brought_of(table: Table, line: UUID) -> list[Decimal]:
    return [
        Decimal(str(row[0]))  # type: ignore[misc]
        for row in table.fabrique.admin.execute(
            "select quantity from public.stock_item where shopping_line_id = %s and household_id = %s"
            " order by created_at, id",
            (f"label:a-confirmer--{line}", table.household),
        ).fetchall()
    ]


def stock_of(table: Table, food: UUID) -> list[tuple[Decimal, str | None]]:
    return [
        (Decimal(str(row[0])), row[1])  # type: ignore[misc]
        for row in table.fabrique.admin.execute(
            "select quantity, unit from public.stock_item where food_id = %s and household_id = %s"
            " order by created_at, id",
            (food, table.household),
        ).fetchall()
    ]


def journal_of(table: Table, session: UUID) -> list[tuple[UUID | None, str, Decimal]]:
    return [
        (row[0], row[1], Decimal(str(row[2])))  # type: ignore[misc]
        for row in table.fabrique.admin.execute(
            "select food_id, measure, removed from public.cook_pantry_debit"
            " where session_id = %s order by food_id",
            (session,),
        ).fetchall()
    ]


class TestStoring:
    def test_the_containers_go_to_the_fridge_and_the_freezer_for_their_eater(self, table: Table) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        cooked_on = today(table) - timedelta(days=1)

        result = store(
            table, lea, session, [lot(recipe, sam), lot(recipe, lea, "congelateur")], cooked_on=cooked_on
        )

        midnight = datetime.combine(cooked_on, time(), PARIS)
        portions = portions_of(table, session)
        assert result == {"status": "ok", "portion_ids": [str(portion["id"]) for portion in portions]}
        assert [
            (p["label"], p["location"], p["for_user_id"], p["recipe_id"], p["frozen_at"], p["dressed_by"])
            for p in portions
        ] == [
            ("Riz au poulet", "frigo", sam.person, recipe, None, lea.person),
            ("Riz au poulet", "congelateur", lea.person, recipe, midnight, lea.person),
        ]
        assert {(p["prepared_at"], p["source"], p["cycle_id"]) for p in portions} == {
            (midnight, "session", None)
        }
        assert portions[0]["expires_at"].astimezone(PARIS).date() == fridge_until(cooked_on)
        assert state_of(table, session) == "stored"
        assert one(
            table.fabrique, "select stored_by from public.cook_storage where session_id = %s", session
        ) == {"stored_by": lea.person}

    def test_a_container_says_when_its_values_are_unknown(self, table: Table) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        unknown = {**lot(recipe, sam), "kcal": 0, "protein_g": 0, "values_unknown": True}
        # L'API d'avant la colonne n'envoie pas le champ : ses barquettes gardent des valeurs connues.
        before = {key: value for key, value in lot(recipe, lea).items() if key != "values_unknown"}

        assert store(table, sam, session, [unknown, before])["status"] == "ok"

        assert {(p["for_user_id"], p["values_unknown"]) for p in portions_of(table, session)} == {
            (sam.person, True),
            (lea.person, False),
        }

    def test_the_same_key_again_gives_back_the_first_containers(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        key = uuid4()
        first = store(table, sam, session, [lot(recipe, sam)], key=key)

        again = store(table, sam, session, [lot(recipe, sam)], key=key, version=2)

        assert again == {"status": "replay", "portion_ids": first["portion_ids"]}
        assert len(portions_of(table, session)) == 1

    def test_another_key_stores_nothing_and_says_it_is_already_stored(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        first = store(table, sam, session, [lot(recipe, sam)])

        again = store(table, sam, session, [lot(recipe, sam), lot(recipe, sam)], version=2)

        assert again == {"status": "deja_range", "portion_ids": first["portion_ids"]}
        assert len(portions_of(table, session)) == 1

    def test_storing_moves_the_dressing_on_and_keeps_the_cooking_day(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        cooked_on = today(table) - timedelta(days=1)

        store(table, sam, session, [lot(recipe, sam)], cooked_on=cooked_on)

        assert one(
            table.fabrique,
            "select s.dressing_version, s.dressing_changed_by, c.cooked_on from public.cook_session s"
            " join public.cook_storage c on c.session_id = s.id where s.id = %s",
            session,
        ) == {"dressing_version": 2, "dressing_changed_by": sam.person, "cooked_on": cooked_on}

    def test_two_phones_storing_at_once_store_once(self, table: Table) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        results: list[dict[str, Any]] = []
        cooked_on = today(table)

        with connecte(DSN_API) as first:
            results.append(
                store(table, sam, session, [lot(recipe, sam)], cooked_on=cooked_on, connection=first)
            )
            second = threading.Thread(
                target=lambda: results.append(
                    store(table, lea, session, [lot(recipe, lea)], cooked_on=cooked_on)
                )
            )
            second.start()
            wait_until_blocked(table.fabrique, "cuisiner_range_la_session")
            first.commit()
        second.join(timeout=10)

        assert [result["status"] for result in results] == ["ok", "deja_range"]
        assert results[1]["portion_ids"] == results[0]["portion_ids"]
        assert [portion["for_user_id"] for portion in portions_of(table, session)] == [sam.person]

    def test_a_recipe_without_its_recipe_keeps_its_container(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        table.fabrique.admin.execute("delete from public.recipe where id = %s", (recipe,))

        assert store(table, sam, session, [lot(recipe, sam)])["status"] == "ok"

        assert [(p["label"], p["recipe_id"]) for p in portions_of(table, session)] == [
            ("Riz au poulet", None)
        ]


class TestRefusals:
    @pytest.mark.parametrize(
        ("change", "status"),
        [
            ("update public.cook_session set dressing_version = 2 where id = %s", "dressage_change"),
            ("update public.cook_session set state = 'stored' where id = %s", "session_etat_incompatible"),
        ],
    )
    def test_the_session_must_be_as_read(self, table: Table, change: str, status: str) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        table.fabrique.admin.execute(change, (session,))

        assert store(table, sam, session, [lot(recipe, sam)])["status"] == status

        assert portions_of(table, session) == []

    @pytest.mark.parametrize("days", [-4, 1])
    def test_the_cooking_day_is_one_of_the_last_four(self, table: Table, days: int) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        result = store(table, sam, session, [lot(recipe, sam)], cooked_on=today(table) + timedelta(days=days))

        assert result == {"status": "cuit_le_invalide"}
        assert state_of(table, session) == "to_store"

    def test_a_container_for_someone_who_left_means_the_dressing_changed(self, table: Table) -> None:
        sam = table.eater()
        stranger = Table(table.fabrique, table.kitchen).eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        result = store(table, sam, session, [lot(recipe, sam), lot(recipe, stranger)])

        assert result == {"status": "dressage_change", "version": 1}
        assert portions_of(table, session) == []

    def test_a_dropped_recipe_gets_no_container(self, table: Table) -> None:
        sam = table.eater()
        kept, dropped = table.rice_and_chicken(), table.rice_and_chicken("Riz au poulet, bis")
        session = table.to_store(kept, dropped=[dropped])

        result = store(table, sam, session, [lot(kept, sam), lot(dropped, sam)])

        assert result["status"] == "dressage_change"

    @pytest.mark.parametrize(
        ("column", "value"), [("grams", 0), ("grams", 5001), ("kcal", 6001), ("fat_g", 1001)]
    )
    def test_an_implausible_container_is_refused_as_in_0120(
        self, table: Table, column: str, value: int
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        result = store(table, sam, session, [lot(recipe, sam), {**lot(recipe, sam), column: value}])

        assert result == {"status": "barquette_invraisemblable"}
        assert (portions_of(table, session), state_of(table, session)) == ([], "to_store")

    @pytest.mark.parametrize(("column", "value"), [("location", "cave"), ("kcal", None), ("recipe_id", None)])
    def test_a_malformed_container_is_a_fault_of_the_caller(
        self, table: Table, column: str, value: object
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        with pytest.raises(psycopg.errors.InvalidParameterValue):
            store(table, sam, session, [{**lot(recipe, sam), column: value}])

    @pytest.mark.parametrize("removes", [[-1], [100, 100]], ids=["negative", "twice"])
    def test_a_malformed_debit_leaves_everything_as_it_was(self, table: Table, removes: list[int]) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        shelf(table, table.rice, "500", "g", age_days=1)
        debits = [Consume(table.rice, "mass", Decimal(remove)) for remove in removes]

        with pytest.raises(psycopg.errors.InvalidParameterValue):
            store(table, sam, session, [lot(recipe, sam)], debits=debits)

        assert (portions_of(table, session), state_of(table, session)) == ([], "to_store")
        assert stock_of(table, table.rice) == [(Decimal(500), "g")]

    def test_only_the_api_stores_and_nobody_debits_directly(self, table: Table) -> None:
        roles = ("popote_api", "authenticated", "anon", "service_role", "popote_internal")
        store_signature = "public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)"
        debit_signature = "private.cuisiner_debite_le_placard(uuid, uuid, jsonb)"

        def allowed(signature: str) -> list[bool]:
            return [
                one(table.fabrique, "select has_function_privilege(%s, %s, 'execute') as a", role, signature)[
                    "a"
                ]
                for role in roles
            ]

        assert allowed(store_signature) == [True, False, False, False, False]
        assert allowed(debit_signature) == [False] * len(roles)


class TestThePantry:
    def test_a_consumption_takes_the_oldest_first_and_never_more_than_is_held(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        shelf(table, table.rice, "300", "g", age_days=3)
        shelf(table, table.rice, "500", "g", age_days=1)
        shelf(table, table.rice, "2", None, age_days=5)
        shelf(table, table.chicken, "200", "g", age_days=1)

        store(
            table,
            sam,
            session,
            [lot(recipe, sam)],
            debits=[Consume(table.rice, "mass", Decimal(400)), Consume(table.chicken, "mass", Decimal(600))],
        )

        assert stock_of(table, table.rice) == [(Decimal(2), None), (Decimal(400), "g")]
        assert stock_of(table, table.chicken) == []
        assert sorted(journal_of(table, session)) == sorted(
            [(table.rice, "mass", Decimal(400)), (table.chicken, "mass", Decimal(200))]
        )

    def test_what_is_left_is_what_the_cook_says(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        shelf(table, table.rice, "3", "u", age_days=2)
        shelf(table, table.rice, "4", None, age_days=1)
        shelf(table, table.chicken, "200", "g", age_days=1)

        store(
            table,
            sam,
            session,
            [lot(recipe, sam)],
            debits=[SetTo(table.rice, "count", Decimal(5)), SetTo(table.chicken, "mass", Decimal(250))],
        )

        assert stock_of(table, table.rice) == [(Decimal(1), "u"), (Decimal(4), None)]
        assert stock_of(table, table.chicken) == [(Decimal(200), "g")]
        assert journal_of(table, session) == [(table.rice, "count", Decimal(2))]

    def test_a_count_is_taken_from_the_lines_written_in_its_unit_in_the_fridge(self, table: Table) -> None:
        """« 3 pièces » et « 3 gousses », tapées au Frigo : un compte de pièces prend les pièces, un compte de
        gousses les gousses, et rien d'une autre unité."""
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        shelf(table, table.rice, "3", "Pièces", age_days=3)
        shelf(table, table.rice, "1", "gousse", age_days=2)
        shelf(table, table.chicken, "3", "gousses", age_days=2)
        shelf(table, table.chicken, "2", None, age_days=1)

        store(
            table,
            sam,
            session,
            [lot(recipe, sam)],
            debits=[
                Consume(table.rice, "count", Decimal(2)),
                SetTo(table.chicken, "count", Decimal(1), "gousse"),
            ],
        )

        assert stock_of(table, table.rice) == [(Decimal(1), "Pièces"), (Decimal(1), "gousse")]
        assert stock_of(table, table.chicken) == [(Decimal(1), "gousses"), (Decimal(2), None)]
        assert sorted(journal_of(table, session)) == sorted(
            [(table.rice, "count", Decimal(2)), (table.chicken, "count", Decimal(2))]
        )

    def test_a_mass_with_a_unit_is_refused(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        with pytest.raises(psycopg.errors.InvalidParameterValue, match="mal formé"):
            store(
                table, sam, session, [lot(recipe, sam)], debits=[Consume(table.rice, "mass", Decimal(1), "g")]
            )

    def test_a_mass_is_taken_from_lines_in_any_measure_of_the_list_in_their_own_unit(
        self, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        shelf(table, table.rice, "40", "cl", age_days=3)
        shelf(table, table.rice, "1", "l", age_days=2)
        shelf(table, table.rice, "1", "pot", age_days=1)
        shelf(table, table.chicken, "1.5", "kg", age_days=1)

        store(
            table,
            sam,
            session,
            [lot(recipe, sam)],
            debits=[Consume(table.rice, "mass", Decimal(600)), SetTo(table.chicken, "mass", Decimal(500))],
        )

        assert stock_of(table, table.rice) == [(Decimal("0.8"), "l"), (Decimal(1), "pot")]
        assert stock_of(table, table.chicken) == [(Decimal("0.5"), "kg")]
        assert sorted(journal_of(table, session)) == sorted(
            [(table.rice, "mass", Decimal(600)), (table.chicken, "mass", Decimal(1000))]
        )

    def test_a_line_to_confirm_is_taken_only_from_what_its_shopping_line_brought(self, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        line, other = uuid4(), uuid4()
        brought(table, line, "4", age_days=2)
        brought(table, line, "2", age_days=1)
        brought(table, other, "4", age_days=1)
        shelf(table, table.rice, "4", None, age_days=3)

        store(
            table,
            sam,
            session,
            [lot(recipe, sam)],
            debits=[
                Consume(line, "count", Decimal(5), to_confirm=True),
                SetTo(other, "count", Decimal(3), to_confirm=True),
            ],
        )

        assert (brought_of(table, line), brought_of(table, other)) == ([Decimal(1)], [Decimal(3)])
        assert stock_of(table, table.rice) == [(Decimal(4), None)]
        assert sorted(journal_of(table, session)) == [
            (None, "count", Decimal(1)),
            (None, "count", Decimal(5)),
        ]

    @pytest.mark.parametrize("named", ["neither", "both", "twice"])
    def test_a_debit_names_once_either_a_food_or_a_line_to_confirm(self, table: Table, named: str) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        line = uuid4()
        brought(table, line, "4", age_days=1)
        debit = {"kind": "consume", "measure": "count", "unit": None, "remove": "1"}
        debits = {
            "neither": [debit],
            "both": [debit | {"food_id": str(table.rice), "ingredient_id": str(line)}],
            "twice": [debit | {"ingredient_id": str(line)}] * 2,
        }[named]

        with pytest.raises(psycopg.errors.InvalidParameterValue):
            store(table, sam, session, [lot(recipe, sam)], debits=debits)

        assert brought_of(table, line) == [Decimal(4)]
