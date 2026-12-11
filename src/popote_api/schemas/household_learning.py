from typing import Annotated
from uuid import UUID

from pydantic import Field

from popote_api.domain.recipes.quantity import Container
from popote_api.schemas.base import Entree, Sortie

Grams = Annotated[
    float, Field(gt=0, le=5000, allow_inf_nan=False, description="En grammes, de 0 exclu à 5 000.")
]


class GramsSaid(Entree):
    grams: Grams


class FoodChosen(Entree):
    food_id: UUID


class ContainerWeight(Sortie):
    """Ce que pèse ce contenant de cet aliment, pour le foyer seul."""

    food_id: UUID
    container: Container
    grams: float


class UnitWeight(Sortie):
    """Ce que pèse une pièce de cet aliment pour le foyer ; il prime sur les pesées et le référentiel."""

    food_id: UUID
    grams: float


class IngredientResolution(Sortie):
    """L'aliment que le foyer met derrière ce mot, rangé sans accents ni majuscules."""

    term: str
    food_id: UUID
