"""Ranger une session (spec § 12.2 à § 12.4 ; plan Cuisiner C7c) : la proposition, puis « Tout ranger »."""

from decimal import Decimal
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.formats import Jour
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.dressing import MAX_CONTAINERS

MAX_PLACEMENTS = 200
MAX_CORRECTIONS = 200
MAX_REMAINING = 100_000


class ToEatBefore(Sortie):
    fridge: Jour = Field(description="Le dernier jour d'une barquette rangée au frigo.")
    freezer: Jour = Field(description="Le dernier jour d'une barquette rangée au congélateur.")


class StoragePlacement(Sortie):
    recipe_id: UUID
    person_id: UUID
    fridge: int
    freezer: int


class NotFreezableWarning(Sortie):
    kind: Literal["not_freezable"]
    recipe_id: UUID
    count: int = Field(description="Les barquettes de la recette rangées au frigo.")
    until: Jour = Field(description="« 2 à manger d'ici mercredi » : le dernier jour du frigo.")
    known: bool = Field(
        description="`true` : la recette ne se congèle pas ; `false` : on ne sait pas si elle se congèle."
    )


class PantryItem(Sortie):
    food_id: UUID = Field(
        description="L'aliment, ou la ligne de recette dont l'aliment est à confirmer et que la liste a fait "
        "entrer sous son nom : une clé de la carte, que `pantry_corrections` rend telle quelle."
    )
    label: str
    measure: Literal["mass", "count"] = Field(
        description="`mass` : en grammes ; `count` : en pièces, ou dans `unit`."
    )
    before: float
    after: float = Field(description="Ce qu'il resterait après la session ; jamais sous zéro.")
    unit: str | None = Field(
        description="L'unité d'un compte, au singulier : « boîte », « gousse » ; nulle pour des pièces ou "
        "une masse."
    )
    volume: bool = Field(
        description="Tout ce qui est compté au placard l'est en volume : `before`, `after` et la correction "
        "sont alors des millilitres (la liste compte un millilitre pour un gramme)."
    )


class PantryCard(Sortie):
    items: list[PantryItem]
    uncountable: int = Field(
        description="Les aliments de la session au placard qui ne se comptent pas (sans quantité, ou dans "
        "une autre mesure) : ils restent tels quels."
    )


class StoragePreview(Sortie):
    version: int = Field(description="La version du dressage proposée : à rendre dans `dressing_version`.")
    cooked_on: Jour
    to_eat_before: ToEatBefore
    freezer_offered: bool = Field(
        description="Faux quand la cuisson date de plus de deux jours : trop tard pour congeler, tout va au "
        "frigo."
    )
    placements: list[StoragePlacement] = Field(
        description="Pour chaque recette, dans l'ordre du menu, et chaque personne, dans l'ordre du foyer : "
        "les places choisies par `PUT …/storage-placements`, sinon celles que Popote propose."
    )
    warnings: list[NotFreezableWarning]
    pantry: PantryCard


class Placement(Entree):
    recipe_id: UUID
    person_id: UUID
    fridge: int = Field(ge=0, le=MAX_CONTAINERS)
    freezer: int = Field(ge=0, le=MAX_CONTAINERS)


class StoragePlacements(Entree):
    placements: list[Placement] = Field(max_length=MAX_PLACEMENTS)


class StoragePlaced(Sortie):
    version: int = Field(
        description="La version du dressage, à rendre dans `If-Match` et `dressing_version`."
    )


class PantryCorrection(Entree):
    food_id: UUID = Field(description="Le `food_id` d'une ligne de la carte du placard.")
    remaining: Decimal = Field(
        ge=0, le=MAX_REMAINING, description="« Il reste 2 oignons » : dans la mesure de la carte."
    )


# La réponse à la carte du placard, à « Tout ranger » comme à l'arrêt de la session.
class PantryAnswer(Entree):
    pantry_corrections: list[PantryCorrection] = Field(default=[], max_length=MAX_CORRECTIONS)
    touch_pantry: bool = Field(default=True, description="Faux : « Ne touche pas au placard ».")

    @model_validator(mode="after")
    def _corrections_touch_the_pantry(self) -> Self:
        if self.pantry_corrections and not self.touch_pantry:
            raise ValueError("des corrections du placard sans y toucher")
        if len({correction.food_id for correction in self.pantry_corrections}) != len(
            self.pantry_corrections
        ):
            raise ValueError("chaque aliment une fois")
        return self


class Storage(PantryAnswer):
    key: UUID = Field(
        description="Tirée une fois par « Tout ranger » : un renvoi après une réponse perdue, même sous une "
        "autre `Idempotency-Key`, rend les mêmes barquettes."
    )
    dressing_version: int
    cooked_on: Jour
    placements: list[Placement] = Field(max_length=MAX_PLACEMENTS)


class Stored(Sortie):
    portion_ids: list[UUID] = Field(description="Les barquettes rangées, pour « Oui, place-les ».")
