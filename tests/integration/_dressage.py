"""Le banc du dressage (plan Cuisiner C6) : un foyer, ses objectifs, ses recettes, puis une session à ranger.

Le plat de référence : 400 g de riz (350 kcal, 7 g de protéines pour 100 g, rendement 2,5) et 600 g de poulet
(120 kcal, 23 g, rendement 0,75), cuits sur les plaques, pour 4 parts : 1 450 g cuits, 2 120 kcal et 166 g de
protéines en tout.
Données inventées ; chaque cas a son foyer neuf.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import pytest
from _client import cookie
from _fabrique import Fabrique
from _plan import add_to_menu, one, ready_session
from test_recipes_http import Kitchen


@dataclass(frozen=True)
class Eater:
    person: UUID
    headers: dict[str, str]


class Table:
    """Un foyer, ses objectifs et ses recettes, puis une session à ranger qui les a cuites."""

    def __init__(self, fabrique: Fabrique, kitchen: Kitchen) -> None:
        self.fabrique = fabrique
        self.kitchen = kitchen
        self.household = fabrique.foyer()
        self.eaters: list[Eater] = []
        self.rice = self._food("riz", kcal=350, protein=7, cooking_yield="2.5")
        self.chicken = self._food("poulet", kcal=120, protein=23, cooking_yield="0.75")

    def eater(self, targets: tuple[int, int] | None = None) -> Eater:
        """Un membre de plus, rangé après les autres ; `targets` : son énergie et ses protéines du jour."""
        person = self.fabrique.personne(self.household).id
        self.fabrique.admin.execute(
            "update public.user_profile set created_at = now() + %s where id = %s",
            (timedelta(minutes=len(self.eaters)), person),
        )
        if targets is not None:
            self.fabrique.admin.execute(
                "insert into public.nutrition_target"
                " (user_profile_id, kcal, protein_g, fiber_g, carb_g, fat_g)"
                " values (%s, %s, %s, 31, 257, 83)",
                (person, *targets),
            )
        eater = Eater(person, cookie(self.fabrique.session(person)))
        self.eaters.append(eater)
        return eater

    def rice_and_chicken(self, title: str = "Riz au poulet", *, freezable: bool | None = None) -> UUID:
        recipe = self.kitchen.recipe(title, household=self.household, servings=4, freezable=freezable)
        self.kitchen.ingredient(recipe, 1, "400 g de riz", food=self.rice, quantity=400, unit="g", grams=400)
        self.kitchen.ingredient(
            recipe, 2, "600 g de poulet", food=self.chicken, quantity=600, unit="g", grams=600
        )
        self.kitchen.step(
            recipe, 1, "Cuire le riz et le poulet.", minutes=20, load_type="passif", appliance="plaques"
        )
        return recipe

    def to_store(self, *recipes: UUID, dropped: Sequence[UUID] = (), without: Sequence[UUID] = ()) -> UUID:
        """Une session finie : chaque recette cuite pour 4, sauf celles de `dropped`, laissées tomber ; les
        aliments de `without`, dits « On fait sans » aux courses."""
        session = ready_session(self.fabrique, self.household)
        for position, recipe in enumerate((*recipes, *dropped)):
            add_to_menu(self.fabrique, session, recipe, servings=4, position=position)
        admin = self.fabrique.admin
        for food in without:
            admin.execute(
                "insert into public.cook_need_override (session_id, food_id, mode) values (%s, %s, %s)",
                (session, food, "without"),
            )
        admin.execute(
            "update public.cook_session set state = 'cooking', started_at = now() where id = %s", (session,)
        )
        admin.execute(
            "update public.cook_session_recipe set cooked = not (recipe_id = any(%s)) where session_id = %s",
            (list(dropped), session),
        )
        admin.execute(
            "update public.cook_session set state = 'to_store', ended_at = now() where id = %s", (session,)
        )
        admin.execute("select private.cuisiner_prepare_le_dressage(%s)", (session,))
        return session

    def _food(self, name: str, *, kcal: int, protein: int, cooking_yield: str) -> UUID:
        food = self.kitchen.food(name, {"energie_kcal": kcal, "proteines_g": protein})
        self.fabrique.admin.execute(
            "insert into public.food_yield_factor (food_id, factor) values (%s, %s)", (food, cooking_yield)
        )
        return food


@pytest.fixture
def table(fabrique: Fabrique) -> Iterator[Table]:
    kitchen = Kitchen(fabrique)
    yield Table(fabrique, kitchen)
    kitchen.clean()


def containers_of(table: Table, session: UUID, recipe: UUID) -> int:
    containers: int = one(
        table.fabrique,
        "select containers from public.cook_dressing_recipe where session_id = %s and recipe_id = %s",
        session,
        recipe,
    )["containers"]
    return containers
