"""Les modèles de « Ranger » (« Semaine et Frigo », W16a, S10 à S12 ; spec § 4.7, § 11).

Un lot range, tout ou rien, des plats tout prêts (des parts achetées), des produits et des changements de
stock. Les bornes sont celles de `private.article_de_rangement` (0452), qui les vérifie de nouveau : la
route refuse d'abord, pour qu'un corps hors contrat soit un `422` lisible. Un nom est gardé tel quel, comme
une donnée, jamais comme une consigne.
"""

from datetime import date
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BeforeValidator, Field, StrictInt, model_validator

from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.aujourdhui import Fridge
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.frigo import Places
from popote_api.schemas.valeurs import au_dixieme, sans_controle

ITEMS_MAX: Final = 50
PARTS_MAX: Final = 50
QUANTITY_MAX: Final = 100_000

Label = Annotated[
    str,
    BeforeValidator(sans_controle),
    Field(
        min_length=1,
        max_length=80,
        description="1 à 80 caractères une fois retirés les caractères de contrôle et les espaces du bord ; "
        "gardé tel quel.",
    ),
]
BEST_BEFORE: Final = (
    "La date de l'emballage, inclusive : bon jusqu'à ce jour au soir, « à vérifier » le lendemain."
)


def au_millieme(valeur: float) -> float:
    if round(valeur, 3) != valeur:
        raise ValeurRefusee("Une quantité se donne au millième au plus.")
    return valeur


Quantity = Annotated[
    float,
    Field(gt=0, le=QUANTITY_MAX, strict=True, allow_inf_nan=False),
    AfterValidator(au_millieme),
]


class ReadyDish(Entree):
    type: Literal["dish"]
    id: UUID = Field(description="Créé par le client : l'identifiant du plat, que ses parts portent.")
    label: Label
    parts: StrictInt = Field(ge=1, le=PARTS_MAX)
    place: Literal["fridge", "freezer"]
    kcal_per_part: StrictInt = Field(ge=0, le=5000)
    protein_per_part: Annotated[
        float, Field(ge=0, le=500, strict=True, allow_inf_nan=False), AfterValidator(au_dixieme)
    ]
    grams_per_part: (
        Annotated[float, Field(ge=0.1, le=5000, strict=True, allow_inf_nan=False), AfterValidator(au_dixieme)]
        | None
    ) = Field(None, description="Absent : un plat sans poids, compté à la part.")
    values_estimated: bool = Field(description="Les valeurs sont estimées, pas lues sur l'emballage.")
    best_before: date | None = Field(
        None,
        description=f"{BEST_BEFORE} Jamais passée. Absente : la règle d'une part cuite aujourd'hui "
        "(4 jours au frigo, 90 au congélateur).",
    )


class NewProduct(Entree):
    type: Literal["product"]
    id: UUID = Field(description="Créé par le client : l'identifiant du produit.")
    label: Label
    place: Literal["fridge", "freezer", "pantry"]
    quantity: Quantity | None = Field(None, description="Absente : un produit qu'on ne compte pas.")
    unit: Annotated[str, BeforeValidator(sans_controle)] | None = Field(
        None, min_length=1, max_length=20, description="Libre (`g`, `pot`, `paquet`) ; exige `quantity`."
    )
    best_before: date | None = Field(
        None, description=f"{BEST_BEFORE} Absente : 90 jours au congélateur, aucune ailleurs."
    )

    @model_validator(mode="after")
    def _unit_of_a_quantity(self) -> Self:
        if self.unit is not None and self.quantity is None:
            raise ValeurRefusee("Une unité dit de quoi est faite une quantité.")
        return self


class StockChange(Entree):
    type: Literal["stock_change"]
    product_id: UUID = Field(description="Un produit du foyer, dans l'un des trois lieux.")
    product_version: Annotated[StrictInt, Field(ge=1, le=2**31 - 1)] = Field(
        description="Celle que le frigo a donnée."
    )
    change: Literal["set", "add", "remove", "finish"] = Field(
        description="« Il me reste » (`set`), « J'en ai ajouté » (`add`), « Enlève » (`remove`), "
        "« J'ai fini » (`finish`). La base recalcule l'avant et l'après ; à zéro, le produit part."
    )
    quantity: Quantity | None = Field(
        None, description="Dans l'unité du produit ; exigée, sauf pour `finish` qui n'en prend pas."
    )

    @model_validator(mode="after")
    def _quantity_of_a_change(self) -> Self:
        if (self.change == "finish") != (self.quantity is None):
            raise ValeurRefusee(
                "« J'ai fini » ne prend pas de quantité ; les autres changements en exigent une."
            )
        return self


Item = Annotated[ReadyDish | NewProduct | StockChange, Field(discriminator="type")]


class StockBatch(Entree):
    id: UUID = Field(
        description="Créé par le client : le même `id` renvoyé ne range rien de plus (`200`, `already_done`)."
    )
    items: list[Item] = Field(min_length=1, max_length=ITEMS_MAX)

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        ids = [item.product_id if isinstance(item, StockChange) else item.id for item in self.items]
        if len(set(ids)) < len(ids):
            raise ValeurRefusee("Un plat ou un produit se donne une fois par lot.")
        return self


class StockAmount(Sortie):
    quantity: float | None
    unit: str | None


class StockChangeDone(Sortie):
    product_id: UUID
    label: str
    place: Literal["fridge", "freezer", "pantry"]
    before: StockAmount
    after: StockAmount | None = Field(description="Nul : le produit est fini, il a quitté le stock.")


class ShoppingOffer(Sortie):
    product_id: UUID = Field(description="Le produit fini, qui n'est plus dans le stock.")
    label: str
    food_id: UUID | None = Field(
        description="L'aliment de référence (Ciqual, Open Food Facts) du produit, que la liste de courses "
        "reprend."
    )


class StockBatchDone(Sortie):
    outcome: Literal["done", "already_done"]
    changes: list[StockChangeDone] = Field(
        description="Chaque changement de stock, l'avant et l'après relus par la base ; vide si déjà fait."
    )
    shopping_offers: list[ShoppingOffer] = Field(
        description="Les produits tombés à zéro, à proposer pour la liste de courses ; vide si déjà fait."
    )
    places: Places = Field(description="Les trois lieux relus après le lot.")
    door: Fridge = Field(description="Le mot de la porte du frigo, relu.")


class ProblemeDeStock(ProblemDetails, Sortie):
    """Un `409 produit_change` porte les trois lieux relus, à montrer sans relire."""

    places: Places | None = Field(
        None, description="`produit_change` : les trois lieux relus, pour corriger le récapitulatif."
    )
