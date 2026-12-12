"""`POST /api/v1/cooking-sessions/{id}/menu-proposals` et `…/menu-confirmations` de bout en bout : Popote
propose un menu, « Autre menu », « Ça me va » (spec Cuisiner § 6.2, K3).

Données inventées ; chaque cas a son foyer neuf, qui a dit « Plus jamais » à tout le catalogue : seules ses
propres recettes peuvent sortir.
"""

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
REASONS = {"with_stock", "protein", "never_tried", "liked", "quick", "freezes_well"}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@dataclass(frozen=True)
class Member:
    household: UUID
    person: UUID
    headers: dict[str, str]


class Kitchen:
    """Un foyer sans le catalogue, ses recettes, ses aliments et ses sessions, posés en direct."""

    def __init__(self, fabrique: Fabrique) -> None:
        self._fabrique = fabrique
        self._admin = fabrique.admin
        self._recipes: list[UUID] = []
        self._foods: list[UUID] = []

    def member(self) -> Member:
        household = self._fabrique.foyer()
        self._admin.execute(
            "insert into public.recipe_preference (household_id, recipe_id, kind)"
            " select %s, r.id, 'never' from public.recipe r where r.owner_household_id is null",
            (household,),
        )
        person = self._fabrique.personne(household).id
        return Member(household, person, cookie(self._fabrique.session(person)) | WRITE)

    def recipe(
        self,
        household: UUID,
        title: str | None = "Plat",
        *,
        servings: int | None = 4,
        plannable: bool = True,
        appliances: tuple[str, ...] = (),
        minutes: int = 20,
        freezable: bool | None = None,
    ) -> UUID:
        recipe = uuid4()
        self._admin.execute(
            "insert into public.recipe (id, owner_household_id, origin, visibility, title, yield_servings,"
            " plannable, appliances, active_time_min, freezable)"
            " values (%s, %s, 'manuelle', 'privee', %s, %s, %s, %s, %s, %s)",
            (recipe, household, title, servings, plannable, list(appliances), minutes, freezable),
        )
        self._recipes.append(recipe)
        return recipe

    def food(self, name: str) -> UUID:
        row = self._admin.execute(
            "insert into public.food (source, source_code, name) values ('ciqual', %s, %s) returning id",
            (f"test-{secrets.token_hex(8)}", name),
        ).fetchone()
        assert row is not None
        self._foods.append(row[0])  # type: ignore[arg-type]
        return row[0]  # type: ignore[return-value]

    def ingredient(self, recipe: UUID, ordinal: int, food: UUID, grams: int) -> None:
        self._admin.execute(
            "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, grams_reference)"
            " values (%s, %s, 'ingrédient', %s, %s)",
            (recipe, ordinal, food, grams),
        )

    def stock(self, household: UUID, food: UUID) -> None:
        self._admin.execute(
            "insert into public.stock_item (household_id, label, food_id, location, expires_at)"
            " values (%s, 'test', %s, 'frigo', now() + interval '2 days')",
            (household, food),
        )

    def like(self, member: Member, recipe: UUID) -> None:
        self._admin.execute(
            "insert into public.recipe_preference (household_id, recipe_id, kind, set_by)"
            " values (%s, %s, 'like', %s)",
            (member.household, recipe, member.person),
        )

    def session(self, household: UUID, *, servings: int = 10, path: tuple[str, ...] = ()) -> UUID:
        session = uuid4()
        self._admin.execute(
            "insert into public.cook_session (id, household_id, target_servings, created_on)"
            " values (%s, %s, %s, current_date)",
            (session, household, servings),
        )
        for state in path:
            self._admin.execute("update public.cook_session set state = %s where id = %s", (state, session))
        return session

    def clean(self) -> None:
        self._admin.execute("delete from public.recipe where id = any(%s)", (self._recipes,))
        self._admin.execute("delete from public.food where id = any(%s)", (self._foods,))


@pytest.fixture
def kitchen(fabrique: Fabrique) -> Iterator[Kitchen]:
    built = Kitchen(fabrique)
    yield built
    built.clean()


async def _propose(
    application: httpx.AsyncClient, member: Member, session: UUID, **body: Any
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/menu-proposals",
        json={"mode": "propose"} | body,
        headers=member.headers | {"Idempotency-Key": f'"{uuid4()}"'},
    )


async def _menu(application: httpx.AsyncClient, member: Member, session: UUID, **body: Any) -> dict[str, Any]:
    response = await _propose(application, member, session, **body)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


async def _confirm(
    application: httpx.AsyncClient, member: Member, session: UUID, menu_hash: str, key: UUID
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/menu-confirmations",
        json={"key": str(key), "menu_hash": menu_hash},
        headers=member.headers | {"Idempotency-Key": f'"{uuid4()}"'},
    )


async def _every_menu(application: httpx.AsyncClient, member: Member, session: UUID) -> list[dict[str, Any]]:
    """Les menus du classement, du premier à celui après lequel il n'y en a plus."""
    menus = [await _menu(application, member, session)]
    while True:
        response = await _propose(application, member, session, mode="another", rank=menus[-1]["rank"])
        if response.status_code == 409:
            assert response.json()["code"] == "plus_de_menu"
            return menus
        assert response.status_code == 200, response.text
        menus.append(response.json())


def _retained(fabrique: Fabrique, session: UUID) -> dict[str, int]:
    rows = fabrique.admin.execute(
        "select recipe_id, servings from public.cook_session_recipe"
        " where session_id = %s and dropped_at is null",
        (session,),
    ).fetchall()
    return {str(recipe): servings for recipe, servings in rows}  # type: ignore[misc]


async def test_ten_servings_make_a_menu_of_ten_with_a_reason_from_the_closed_list(
    application: httpx.AsyncClient, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    recipes = {str(kitchen.recipe(member.household, f"Plat {index}")) for index in range(4)}
    session = kitchen.session(member.household, servings=10)

    menu = await _menu(application, member, session)

    assert menu["rank"] == 0
    assert len(menu["menu_hash"]) == 64
    assert sum(item["servings"] for item in menu["menu"]) == 10
    assert {item["recipe_id"] for item in menu["menu"]} <= recipes
    assert all(item["reason"]["code"] in REASONS for item in menu["menu"])
    assert menu["summary"] == {"servings": 10, "minutes_two": None, "estimate_cents": None}
    assert menu["reduced_to"] is None
    assert menu["allergy_notice"] == "unknown"


async def test_a_recipe_written_without_a_title_is_offered_without_one(
    application: httpx.AsyncClient, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    recipe = kitchen.recipe(member.household, None)
    session = kitchen.session(member.household, servings=3)

    menu = await _menu(application, member, session)

    assert [(item["recipe_id"], item["title"]) for item in menu["menu"]] == [(str(recipe), None)]


async def test_the_same_inputs_give_the_same_menu_and_another_menu_is_the_next_one(
    application: httpx.AsyncClient, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    for index in range(4):
        kitchen.recipe(member.household, f"Plat {index}")
    session = kitchen.session(member.household, servings=10)

    first = await _menu(application, member, session)
    again = await _menu(application, member, session)
    other = await _menu(application, member, session, mode="another", rank=first["rank"])

    assert again == first
    assert other["rank"] == first["rank"] + 1
    assert other["menu_hash"] != first["menu_hash"]


async def test_a_target_out_of_reach_stops_at_the_largest_menu_and_says_so(
    application: httpx.AsyncClient, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    kitchen.recipe(member.household, "Petit plat", servings=1)
    kitchen.recipe(member.household, "Autre petit plat", servings=1)
    session = kitchen.session(member.household, servings=10)

    menu = await _menu(application, member, session)

    assert menu["reduced_to"] == 6
    assert menu["summary"]["servings"] == 6
    assert sorted(item["servings"] for item in menu["menu"]) == [3, 3]


async def test_recipes_without_servings_unplannable_never_again_or_lacking_an_appliance_are_left_out(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    kept = kitchen.recipe(member.household, "Poêlée", appliances=("plaques",))
    simple = kitchen.recipe(member.household, "Salade")
    kitchen.recipe(member.household, "Sans parts", servings=None)
    kitchen.recipe(member.household, "Pas planifiable", plannable=False)
    kitchen.recipe(member.household, "Au four", appliances=("four",))
    never = kitchen.recipe(member.household, "Plus jamais")
    fabrique.admin.execute(
        "insert into public.recipe_preference (household_id, recipe_id, kind) values (%s, %s, 'never')",
        (member.household, never),
    )
    kitchen.recipe(fabrique.foyer(), "Chez les voisins")
    last = kitchen.session(member.household, path=("ready", "cooking", "to_store", "stored"))
    fabrique.admin.execute(
        "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
        " values (%s, 'plaques', 4, true), (%s, 'four', 1, false)",
        (last, last),
    )
    session = kitchen.session(member.household, servings=3)

    menus = await _every_menu(application, member, session)

    assert sorted(item["recipe_id"] for menu in menus for item in menu["menu"]) == sorted(
        [str(kept), str(simple)]
    )


async def test_without_a_past_session_no_appliance_is_missing(
    application: httpx.AsyncClient, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    oven = kitchen.recipe(member.household, "Au four", appliances=("four",))
    session = kitchen.session(member.household, servings=3)

    menu = await _menu(application, member, session)

    assert [item["recipe_id"] for item in menu["menu"]] == [str(oven)]


async def test_each_reason_is_a_computed_fact(application: httpx.AsyncClient, kitchen: Kitchen) -> None:
    member = kitchen.member()
    spinach = kitchen.food("Épinards, crus")
    with_stock = kitchen.recipe(member.household, "Lasagnes aux épinards")
    kitchen.ingredient(with_stock, 1, spinach, 400)
    kitchen.stock(member.household, spinach)
    liked = kitchen.recipe(member.household, "Curry")
    kitchen.like(member, liked)
    new = kitchen.recipe(member.household, "Soupe de lentilles", minutes=25)
    session = kitchen.session(member.household, servings=3)

    reasons = {
        item["recipe_id"]: item["reason"]
        for menu in await _every_menu(application, member, session)
        for item in menu["menu"]
    }

    assert reasons == {
        str(with_stock): {"code": "with_stock", "food_id": str(spinach), "food_name": "Épinards, crus"},
        str(liked): {"code": "liked"},
        str(new): {"code": "never_tried", "minutes": 25},
    }


async def test_no_menu_beyond_the_ranking_or_without_any_recipe(
    application: httpx.AsyncClient, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    alone = kitchen.member()
    empty = kitchen.session(alone.household)
    kitchen.recipe(member.household)
    session = kitchen.session(member.household, servings=3)

    nothing = await _propose(application, alone, empty)
    beyond = await _propose(application, member, session, mode="another", rank=0)

    assert nothing.status_code == 409
    assert nothing.json()["code"] == "plus_de_menu"
    assert beyond.status_code == 409
    assert beyond.json()["code"] == "plus_de_menu"


async def test_another_menu_needs_its_rank(application: httpx.AsyncClient, kitchen: Kitchen) -> None:
    member = kitchen.member()
    session = kitchen.session(member.household)

    without = await _propose(application, member, session, mode="another")
    with_rank = await _propose(application, member, session, rank=0)
    too_far = await _propose(application, member, session, mode="another", rank=10)

    assert [without.status_code, with_rank.status_code, too_far.status_code] == [422, 422, 422]


async def test_a_session_of_another_household_or_already_cooking_is_refused(
    application: httpx.AsyncClient, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    stranger = kitchen.member()
    kitchen.recipe(member.household)
    cooking = kitchen.session(member.household, path=("ready", "cooking"))
    elsewhere = kitchen.session(stranger.household)

    refused = await _propose(application, member, cooking)
    unknown = await _propose(application, member, elsewhere)

    assert refused.status_code == 409
    assert refused.json()["code"] == "session_etat_incompatible"
    assert refused.json()["state"] == "cooking"
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "session_introuvable"


async def test_a_confirmed_menu_is_retained_in_one_write_and_validated(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    for index in range(4):
        kitchen.recipe(member.household, f"Plat {index}")
    session = kitchen.session(member.household, servings=10)
    earlier = kitchen.recipe(member.household, "Retenue avant", servings=None)
    fabrique.admin.execute(
        "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)"
        " values (%s, %s, 'Retenue avant', 2, 1)",
        (session, earlier),
    )
    menu = await _menu(application, member, session)
    key = uuid4()

    confirmed = await _confirm(application, member, session, menu["menu_hash"], key)
    replayed = await _confirm(application, member, session, menu["menu_hash"], key)

    assert confirmed.status_code == 200, confirmed.text
    assert replayed.status_code == 200, replayed.text
    assert replayed.json() == confirmed.json()
    assert confirmed.json()["state"] in {"shopping", "ready"}
    assert confirmed.headers["ETag"] == f'"v{confirmed.json()["version"]}"'
    assert _retained(fabrique, session) == {item["recipe_id"]: item["servings"] for item in menu["menu"]}
    validated = fabrique.admin.execute(
        "select menu_validated_at from public.cook_session where id = %s", (session,)
    ).fetchone()
    assert validated is not None
    assert validated[0] is not None


async def test_a_stale_expired_or_unknown_menu_is_refused(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    for index in range(4):
        kitchen.recipe(member.household, f"Plat {index}")
    session = kitchen.session(member.household, servings=10)
    first = await _menu(application, member, session)
    second = await _menu(application, member, session, mode="another", rank=0)
    fabrique.admin.execute(
        "update public.cook_session set inputs_epoch = inputs_epoch + 1 where id = %s", (session,)
    )
    fresh = await _menu(application, member, session, mode="another", rank=1)
    fabrique.admin.execute(
        "update public.cook_menu_proposal set expires_at = now() - interval '1 second'"
        " where session_id = %s and hash = %s",
        (session, fresh["menu_hash"]),
    )

    stale = await _confirm(application, member, session, first["menu_hash"], uuid4())
    expired = await _confirm(application, member, session, fresh["menu_hash"], uuid4())
    unknown = await _confirm(application, member, session, "0" * 64, uuid4())

    assert second["menu_hash"] != first["menu_hash"]
    for response in (stale, expired, unknown):
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "menu_perime"
    assert _retained(fabrique, session) == {}


@pytest.mark.parametrize(
    "change",
    [
        "insert into public.recipe_preference (household_id, recipe_id, kind)"
        " values (%(household)s, %(recipe)s, 'never')",
        "update public.recipe set plannable = false where id = %(recipe)s",
    ],
    ids=["never_again", "unplannable"],
)
async def test_a_menu_whose_recipe_can_no_longer_be_offered_is_stale(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen, change: str
) -> None:
    member = kitchen.member()
    recipe = kitchen.recipe(member.household)
    session = kitchen.session(member.household, servings=3)
    menu = await _menu(application, member, session)
    fabrique.admin.execute(change, {"household": member.household, "recipe": recipe})

    response = await _confirm(application, member, session, menu["menu_hash"], uuid4())

    assert response.status_code == 409
    assert response.json()["code"] == "menu_perime"
    assert _retained(fabrique, session) == {}


async def test_a_proposal_is_read_only_within_its_household(
    application: httpx.AsyncClient, base: Base, kitchen: Kitchen
) -> None:
    member = kitchen.member()
    stranger = kitchen.member()
    kitchen.recipe(member.household)
    session = kitchen.session(member.household, servings=3)
    menu = await _menu(application, member, session)

    seen = {}
    for person in (member.person, stranger.person):
        async with base.personne(person) as curseur:
            await curseur.execute(
                "select count(*) as proposals from public.cook_menu_proposal where session_id = %s",
                (session,),
            )
            row = await curseur.fetchone()
            assert row is not None
            seen[person] = row["proposals"]
    confirmed_elsewhere = await _confirm(application, stranger, session, menu["menu_hash"], uuid4())

    assert seen == {member.person: 1, stranger.person: 0}
    assert confirmed_elsewhere.status_code == 404
