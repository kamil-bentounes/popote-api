"""Les entrées d'un menu, telles que `cuisiner_entrees_du_menu` les rend, lues pour le classement (spec
Cuisiner § 6.2).

La base ne rend que des recettes qu'on peut proposer (visibles, planifiables, avec des parts, sans « Plus
jamais ») et celles que la session retient sans être planifiables, que « J'en propose » garde au menu sans
jamais les proposer (0720). Elle marque pour un foyer végétarien celles où elle trouve de la viande ou du
poisson (0621), et les lignes dont l'aliment reconnu n'est pas sûr (0662) ; le classement écarte le reste.
Les objectifs sont deux moyennes du jour pour tout le foyer, jamais par personne : un repas en prend la part
de `goals.per_meal`.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from popote_api.domain.allergens import Allergen, AllergenContent, Ingredient
from popote_api.domain.dish_type import dish_type
from popote_api.domain.goals import per_meal
from popote_api.domain.menu import Candidate, MenuContext, MenuFilters, StockFood
from popote_api.domain.tastes import Tastes


@dataclass(frozen=True, slots=True)
class MenuInputs:
    epoch: int  # l'époque des entrées de la session lue : le menu proposé la garde
    target: int
    candidates: tuple[Candidate, ...]
    context: MenuContext
    titles: Mapping[UUID, str | None]  # une recette du foyer peut n'avoir pas de titre
    pictured: frozenset[UUID]
    food_names: Mapping[UUID, str]
    everyday_names: Mapping[UUID, str]  # « Oignon » pour « Oignon, cru » : ce que l'écran dit


def read_inputs(inputs: Mapping[str, Any]) -> MenuInputs:
    foods: Mapping[str, Mapping[str, Any]] = inputs["foods"]
    recipes = inputs["recipes"]
    targets = inputs["targets"]
    energy, protein = (None, None) if targets is None else per_meal(targets["kcal"], targets["protein_g"])
    return MenuInputs(
        epoch=inputs["epoch"],
        target=inputs["target_servings"],
        candidates=tuple(_candidate(recipe, foods) for recipe in recipes),
        context=MenuContext(
            today=date.fromisoformat(inputs["today"]),
            cooks=inputs["cooks"],
            daily_servings=inputs["members"],
            protein_target=protein,
            energy_target=energy,
            allergies=_allergens(inputs["allergies"]),
            appliances=None if inputs["appliances"] is None else frozenset(inputs["appliances"]),
            filters=MenuFilters(),
            tastes=Tastes(inputs["tastes"]["vegetarian"], inputs["tastes"]["more_protein"]),
        ),
        titles={UUID(recipe["id"]): recipe["title"] for recipe in recipes},
        pictured=frozenset(UUID(recipe["id"]) for recipe in recipes if recipe["pictured"]),
        food_names={UUID(food_id): food["name"] for food_id, food in foods.items()},
        everyday_names={UUID(food_id): food["everyday_name"] for food_id, food in foods.items()},
    )


def _candidate(recipe: Mapping[str, Any], foods: Mapping[str, Mapping[str, Any]]) -> Candidate:
    lines = recipe["foods"]
    names = (foods[food]["name"] for food in lines if food is not None)
    return Candidate(
        recipe_id=UUID(recipe["id"]),
        dish_type=dish_type(recipe["title"] or "", names),
        servings=recipe["servings"],
        never_again=False,
        plannable=recipe["plannable"],
        appliances=frozenset(recipe["appliances"]),
        ingredients=tuple(
            _ingredient(food, doubtful, foods)
            for food, doubtful in zip(lines, recipe["doubtful"], strict=True)
        ),
        main_food=_uuid(recipe["main_food"]),
        stock=tuple(StockFood(UUID(item["food_id"]), _date(item["expires_on"])) for item in recipe["stock"]),
        minutes=recipe["minutes"],
        ready_minutes=recipe["ready"],
        protein_grams=recipe["protein_g"],
        energy_kcal=recipe["kcal"],
        liked=recipe["liked"],
        last_cooked=_date(recipe["last_cooked"]),
        freezable=recipe["freezable"],
        flesh=recipe["flesh"],
    )


def _ingredient(food_id: str | None, doubtful: bool, foods: Mapping[str, Mapping[str, Any]]) -> Ingredient:
    """Un aliment reconnu sans certitude ne dit rien des allergènes de la ligne : elle ne se vérifie pas."""
    if food_id is None:
        return Ingredient(food_id=None, allergens=None)
    if doubtful:
        return Ingredient(food_id=UUID(food_id), allergens=None)
    food = foods[food_id]
    contains, unverifiable = _allergens(food["contains"]), _allergens(food["unverifiable"])
    content = None if contains is None or unverifiable is None else AllergenContent(contains, unverifiable)
    return Ingredient(food_id=UUID(food_id), allergens=content)


def _allergens(codes: list[str] | None) -> frozenset[Allergen] | None:
    return None if codes is None else frozenset(Allergen(code) for code in codes)


def _uuid(value: str | None) -> UUID | None:
    return None if value is None else UUID(value)


def _date(value: str | None) -> date | None:
    return None if value is None else date.fromisoformat(value)
