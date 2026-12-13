"""Le récapitulatif de « Ranger » (S10, W18a) : ce que Popote a compris d'une phrase, avant toute écriture.

Le modèle n'écrit qu'un brouillon (`RecapDraft`), fermé et borné, où ne figure rien que le serveur sait mieux
que lui : ni qu'un produit est « connu », ni de quel produit du stock il parle, ni ce qu'il en reste. Le
serveur rapproche les noms de « Nos produits » et du stock (`Matches`), puis `recap_of` écrit le
récapitulatif, validé de nouveau avant d'être rendu. Rien n'est écrit : la personne corrige le récapitulatif,
puis envoie ses lignes à `POST /stock-batches`, qui recalcule et borne tout.

Une photo du frigo, d'un ticket ou d'une étiquette (S11, W18c) suit le même chemin, avec des produits seuls
(`PhotoDraft`, puis `photo_recap_of`) : chaque ligne dit si elle est vue ou devinée, et si le stock du lieu a
déjà ce produit ; aucune n'est cochée d'avance.
"""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BeforeValidator, Field, StrictInt, ValidationInfo, model_validator

from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.produits import PARTS_MAX, Label, Place, StockAmount, Unit
from popote_api.schemas.valeurs import au_dixieme

RECAP_TEXT_MAX: Final = 500
RECAP_ITEMS_MAX: Final = 30
RECAP_QUANTITY_MIN: Final = 0.1
RECAP_QUANTITY_MAX: Final = 1000
DISH_KCAL_MAX: Final = 5000
DISH_PROTEIN_MAX: Final = 500

DishPlace = Literal["fridge", "freezer"]
Parts = Annotated[StrictInt, Field(ge=1, le=PARTS_MAX)]
Kcal = Annotated[StrictInt, Field(ge=0, le=DISH_KCAL_MAX)]
Protein = Annotated[float, Field(ge=0, le=DISH_PROTEIN_MAX, strict=True, allow_inf_nan=False)]
# Telle que le modèle l'a lue : `recap_of` écarte celle qui sort des bornes du récapitulatif.
DraftQuantity = Annotated[float, Field(strict=True)]
RecapQuantity = Annotated[float, Field(ge=RECAP_QUANTITY_MIN, le=RECAP_QUANTITY_MAX, strict=True)]
PhotoKind = Literal["fridge", "receipt", "label"]
Confidence = Literal["sure", "guess"]
# Huit chiffres ou plus, même séparés d'un blanc (insécable compris), d'un point ou d'un tiret : une carte, un
# code-barres, un numéro de fidélité, que le nom d'un produit ne porte jamais.
LONG_NUMBER: Final = re.compile(r"\d(?:[\s.\-]?\d){7,}")


def _one_line(value: object) -> object:
    """Une phrase tapée sur plusieurs lignes reste une phrase : un caractère de contrôle (le retour à la ligne
    compris) sépare deux mots comme un blanc, et les blancs se réduisent à un."""
    if not isinstance(value, str):
        return value
    return " ".join("".join(" " if unicodedata.category(c) == "Cc" else c for c in value).split())


class StockRecapRequest(Entree):
    id: UUID = Field(description="Tiré par le client : il désigne la lecture dans la trace de Popote.")
    text: Annotated[str, BeforeValidator(_one_line), Field(min_length=1, max_length=RECAP_TEXT_MAX)] = Field(
        description=f"Ce que la personne a rangé, en 1 à {RECAP_TEXT_MAX} caractères une fois les blancs "
        "réduits."
    )


class DraftDish(Entree):
    type: Literal["dish"]
    label: Label
    parts: Parts
    place: DishPlace
    kcal_per_part: Kcal
    protein_per_part: Protein


class DraftProduct(Entree):
    type: Literal["product"]
    name: Label
    quantity: DraftQuantity | None
    unit: Unit | None
    place: Place


class DraftAmount(Entree):
    quantity: DraftQuantity | None
    unit: Unit | None


class DraftStockChange(Entree):
    type: Literal["stock_change"]
    name: Label
    place: Place
    after: DraftAmount | None = Field(description="Nul : le produit est fini.")


DraftItem = Annotated[DraftDish | DraftProduct | DraftStockChange, Field(discriminator="type")]


class RecapDraft(Entree):
    """La sortie du modèle, refusée entière au moindre écart : une clé inconnue, un nom trop long, un nombre
    hors bornes. Elle n'a pas de plafond de lignes : `recap_of` coupe, et le dit."""

    items: list[DraftItem]


class DraftSeen(Entree):
    name: Label
    quantity: DraftQuantity | None
    unit: Unit | None
    place: Place
    confidence: Confidence


def _without_numbers(items: list[DraftSeen]) -> list[DraftSeen]:
    return [
        item for item in items if not any(LONG_NUMBER.search(text or "") for text in (item.name, item.unit))
    ]


class PhotoDraft(Entree):
    """La sortie du modèle pour une photo, refusée entière au moindre écart comme `RecapDraft`. Une ligne qui
    porte un long numéro est retirée sans refuser le reste : le modèle a pu lire fidèlement un ticket, mais ce
    numéro ne sort jamais du serveur, pas même vers le rapprochement."""

    items: Annotated[list[DraftSeen], AfterValidator(_without_numbers)]


@dataclass(frozen=True)
class KnownProduct:
    """Les valeurs d'une part, ou d'une unité, d'un produit de « Nos produits »."""

    kcal: int
    protein: float


@dataclass(frozen=True)
class StockLine:
    product_id: UUID
    version: int
    quantity: float | None
    unit: str | None


@dataclass(frozen=True)
class Matches:
    """Ce que le serveur a trouvé, sous le nom même que porte le brouillon (le rapprochement se fait en base,
    par `public.nom_comparable`) : les produits de « Nos produits », et le stock de chaque lieu."""

    products: Mapping[str, KnownProduct]
    stock: Mapping[tuple[str, Place], StockLine]


def _known_by_the_server(name: str, info: ValidationInfo) -> None:
    if name not in (info.context or {}).get("products", {}):
        raise ValeurRefusee("« Connu » se dit d'un produit que le serveur a trouvé dans Nos produits.")


class RecapDish(Sortie):
    type: Literal["dish"]
    label: Label
    parts: Parts
    place: DishPlace
    kcal_per_part: Kcal
    protein_per_part: Annotated[Protein, AfterValidator(au_dixieme)]
    values: Literal["known", "estimated"] = Field(
        description="`known` : les valeurs de Nos produits ; `estimated` : celles du modèle."
    )

    @model_validator(mode="after")
    def _known(self, info: ValidationInfo) -> Self:
        if self.values == "known":
            _known_by_the_server(self.label, info)
        return self


class RecapProduct(Sortie):
    type: Literal["product"]
    name: Label
    quantity: RecapQuantity | None = Field(description="Nulle : la ligne demande « Combien ? ».")
    unit: Unit | None
    place: Place
    values: Literal["known", "none"] = Field(description="`known` : le produit est dans Nos produits.")

    @model_validator(mode="after")
    def _known(self, info: ValidationInfo) -> Self:
        if self.values == "known":
            _known_by_the_server(self.name, info)
        return self


class RecapAmount(Sortie):
    quantity: RecapQuantity | None = Field(description="Nulle : la ligne demande « Combien ? ».")
    unit: Unit | None


class RecapStockChange(Sortie):
    type: Literal["stock_change"]
    name: Label
    place: Place
    product_id: UUID | None = Field(description="Nul : Popote n'a pas trouvé ce produit dans ce lieu.")
    product_version: StrictInt | None = Field(ge=1)
    before: StockAmount | None = Field(description="Ce que le stock en dit, jamais le modèle.")
    after: RecapAmount | None = Field(description="Nul : le produit est fini.")

    @model_validator(mode="after")
    def _found_whole(self) -> Self:
        if len({self.product_id is None, self.product_version is None, self.before is None}) > 1:
            raise ValeurRefusee("Un produit trouvé vient avec sa version et ce qu'il en reste.")
        return self


RecapItem = Annotated[RecapDish | RecapProduct | RecapStockChange, Field(discriminator="type")]


class StockRecap(Sortie):
    understood: bool = Field(description="Faux : rien n'est reconnu dans la phrase, et `items` est vide.")
    items: list[RecapItem] = Field(max_length=RECAP_ITEMS_MAX)
    warnings: list[Literal["truncated"]] = Field(
        description=f"`truncated` : la phrase disait plus de {RECAP_ITEMS_MAX} choses, seules les premières "
        "sont gardées."
    )

    @model_validator(mode="after")
    def _understood(self) -> Self:
        if self.understood != bool(self.items):
            raise ValeurRefusee("Une phrase comprise a des lignes ; une phrase incomprise n'en a pas.")
        return self


class PhotoRecapProduct(RecapProduct):
    confidence: Confidence = Field(description="`sure` : vu sur la photo ; `guess` : deviné, à vérifier.")
    already_there: bool = Field(description="Vrai : le stock de ce lieu a déjà ce produit.")


class StockPhotoRecap(Sortie):
    understood: bool = Field(description="Faux : rien n'est lisible sur la photo, et `items` est vide.")
    items: list[PhotoRecapProduct] = Field(
        max_length=RECAP_ITEMS_MAX, description="Aucune ligne n'est cochée d'avance : la personne choisit."
    )
    warnings: list[Literal["truncated"]] = Field(
        description=f"`truncated` : la photo montrait plus de {RECAP_ITEMS_MAX} produits, seuls les premiers "
        "sont gardés."
    )

    @model_validator(mode="after")
    def _understood(self) -> Self:
        if self.understood != bool(self.items):
            raise ValeurRefusee("Une photo lue a des lignes ; une photo illisible n'en a pas.")
        return self


class AssistantLimited(ProblemDetails, Sortie):
    """`limite_assistant` dit quand Popote revient : sa limite est atteinte, la phrase n'est pas lue."""

    back_at: datetime | None = Field(
        None,
        description="Pour `limite_assistant` seulement : quand Popote revient ; nul si on ne le sait pas.",
    )


def recap_of(draft: RecapDraft, matches: Matches) -> StockRecap:
    items = draft.items[:RECAP_ITEMS_MAX]
    return StockRecap.model_validate(
        {
            "understood": bool(items),
            "items": [_line(item, matches) for item in items],
            "warnings": ["truncated"] if len(draft.items) > RECAP_ITEMS_MAX else [],
        },
        context={"products": matches.products},
    )


def photo_recap_of(draft: PhotoDraft, matches: Matches) -> StockPhotoRecap:
    items = draft.items[:RECAP_ITEMS_MAX]
    return StockPhotoRecap.model_validate(
        {
            "understood": bool(items),
            "items": [
                item.model_dump()
                | {
                    "type": "product",
                    "quantity": _bounded(item.quantity),
                    "values": "known" if item.name in matches.products else "none",
                    "already_there": (item.name, item.place) in matches.stock,
                }
                for item in items
            ],
            "warnings": ["truncated"] if len(draft.items) > RECAP_ITEMS_MAX else [],
        },
        context={"products": matches.products},
    )


def _line(item: DraftDish | DraftProduct | DraftStockChange, matches: Matches) -> dict[str, object]:
    match item:
        case DraftDish():
            known = _part_values(matches.products.get(item.label))
            values = known or KnownProduct(item.kcal_per_part, item.protein_per_part)
            return item.model_dump() | {
                "kcal_per_part": values.kcal,
                "protein_per_part": round(values.protein, 1),
                "values": "known" if known else "estimated",
            }
        case DraftProduct():
            return item.model_dump() | {
                "quantity": _bounded(item.quantity),
                "values": "known" if item.name in matches.products else "none",
            }
        case DraftStockChange():
            found = matches.stock.get((item.name, item.place))
            after = item.after
            return {
                "type": item.type,
                "name": item.name,
                "place": item.place,
                "product_id": found.product_id if found else None,
                "product_version": found.version if found else None,
                "before": {"quantity": found.quantity, "unit": found.unit} if found else None,
                "after": {"quantity": _bounded(after.quantity), "unit": after.unit} if after else None,
            }


def _part_values(known: KnownProduct | None) -> KnownProduct | None:
    """Une unité de Nos produits (jusqu'à 5 kg) peut dépasser ce qu'une part admet : le plat garde alors les
    valeurs du modèle, que la personne corrige."""
    if known is None or known.kcal > DISH_KCAL_MAX or known.protein > DISH_PROTEIN_MAX:
        return None
    return known


def _bounded(quantity: float | None) -> float | None:
    """Une quantité nulle, négative ou au-delà du plafond ne se corrige pas : elle se redemande."""
    if quantity is None or not RECAP_QUANTITY_MIN <= quantity <= RECAP_QUANTITY_MAX:
        return None
    return round(quantity, 3)
