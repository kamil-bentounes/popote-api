"""Le dressage d'une session à ranger (spec § 12.1, K13) : les barquettes de chacun, pour l'écran de dressage.

La réponse ne porte que des grammes, des nombres de barquettes et des codes : aucun objectif, ni de
l'appelant, ni des autres (critère 48). Le diagnostic et le complément sont ceux de l'appelant seul.
"""

from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.schemas.base import Entree, Sortie

MAX_CONTAINERS = 40
MAX_RECIPES = 20
MAX_WEIGHT_G = 50_000


class DressingShare(Sortie):
    person_id: UUID
    grams: list[int] = Field(description="Le poids de chacune de ses barquettes de la recette.")


class DressingDiagnosis(Sortie):
    kind: Literal["light", "heavy"] = Field(
        description="`light` : « C'est léger », `heavy` : « C'est copieux », pour le repas visé de "
        "l'appelant."
    )
    proposed_count: int = Field(description="Le nombre de barquettes proposé à la place (« J'en fais 3 ? »).")


class DressingComplement(Sortie):
    food: Literal["skyr"]
    grams: int = Field(
        description="Par pas de 25 g : ce qui manque de protéines à une barquette de l'appelant."
    )


class DressedRecipe(Sortie):
    recipe_id: UUID
    title: str | None
    containers: int
    split: dict[UUID, int] | None = Field(
        description="Les barquettes de chacun, posées à la main ; nul : à parts égales."
    )
    estimated_g: int | None = Field(
        description="Le poids cuit estimé ; nul quand un ingrédient dont la quantité est écrite n'a pas de "
        "poids (« 2 boîtes » sans le poids d'une boîte), ou qu'aucun n'en a : il faut peser le plat."
    )
    weighed_g: int | None
    values_unknown: bool = Field(
        description="Les valeurs de la recette sont inconnues : le plat se partage à parts égales, "
        "sans conseil."
    )
    by_goals: bool = Field(
        description="Les poids suivent les objectifs d'au moins une personne du foyer (« selon vos "
        "objectifs ») ; faux : à parts égales, personne n'a d'objectifs ou les valeurs de la recette sont "
        "inconnues."
    )
    shares: list[DressingShare] = Field(
        description="Les barquettes de chacun, dans l'ordre du foyer ; vide tant que le plat attend "
        "la balance."
    )
    diagnosis: DressingDiagnosis | None
    complement: DressingComplement | None


class DressingStored(Sortie):
    portions: int = Field(description="Le nombre de barquettes rangées.")
    cooked_on: date = Field(description="« Cuit le » : le jour que le rangement leur a donné.")
    stored_by: str | None = Field(
        description="Le prénom de qui a tout rangé ; nul si c'est l'appelant, ou s'il est inconnu."
    )


class Dressing(Sortie):
    version: int = Field(description='La version du dressage, à rendre dans `If-Match: "v<version>"`.')
    recipes: list[DressedRecipe] = Field(description="Les recettes cuites, dans l'ordre du menu.")
    stored: DressingStored | None = Field(
        description="Rangée (« Tout ranger », d'un téléphone ou de l'autre) : ce qui l'est ; nul avant."
    )


class DressingRecipeChange(Entree):
    recipe_id: UUID
    containers: int = Field(ge=1, le=MAX_CONTAINERS)
    split: dict[UUID, int] | None = Field(
        description="« 3 pour moi, 1 pour Léa » : des membres du foyer, dont la somme fait `containers`."
    )

    @model_validator(mode="after")
    def _split_makes_the_containers(self) -> Self:
        if self.split is not None and (
            min(self.split.values(), default=0) < 0 or sum(self.split.values()) != self.containers
        ):
            raise ValueError("le partage fait le nombre de barquettes, sans compte négatif")
        return self


class DressingChange(Entree):
    recipes: list[DressingRecipeChange] = Field(min_length=1, max_length=MAX_RECIPES)

    @model_validator(mode="after")
    def _each_recipe_once(self) -> Self:
        if len({recipe.recipe_id for recipe in self.recipes}) != len(self.recipes):
            raise ValueError("chaque recette une fois")
        return self


class Weighing(Entree):
    recipe_id: UUID
    grams: int = Field(ge=1, le=MAX_WEIGHT_G, description="Le plat entier, sans le récipient.")
    confirm: bool = Field(
        default=False,
        description="« Oui » à « 1 180 g, sans le récipient ? » : hors de la moitié au double de "
        "l'estimation ou, sans estimation, hors des bornes d'une part par barquette.",
    )


class WeighingAccepted(Sortie):
    version: int = Field(description="La nouvelle version du dressage : l'écran le relit.")
    weighed_g: int
