"""Les modèles de `/me/meal-entries` : noter un repas, y ajouter, annuler une saisie (plan « Aujourd'hui »).

Les bornes sont celles de `private.ligne_de_repas` (0236), qui les vérifie de nouveau : la route refuse
d'abord, pour qu'un corps hors contrat soit un `422` lisible, et qu'un caractère que la base refuse dans du
JSON (`\\u0000`) ne devienne jamais une erreur de la base.
"""

from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

from pydantic import BeforeValidator, Field, StrictInt, model_validator

from popote_api.domain.moment import RepasSaisi
from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.aujourdhui import Chore, Fridge, Journey, MealRow, Streak, Week
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.frigo import DishDetail
from popote_api.schemas.plats import (
    DISH_REREAD,
    FATE_DESCRIPTION,
    IneligiblePortion,
    MealOffer,
    PortionFate,
    ReleasedMeal,
)
from popote_api.schemas.produits import Place
from popote_api.schemas.valeurs import AU_DIXIEME, SANS_CONTROLE, sans_controle

LIGNES_MAX: Final = 20
GRAMMES_MAX: Final = 5000
PIECES_MAX: Final = 20

# Les bornes avant la vérification du dixième : placées après, elles ne passeraient pas dans le contrat.
Proteines = Annotated[float, Field(ge=0, le=500, allow_inf_nan=False), AU_DIXIEME]
Grammes = Annotated[float, Field(ge=0.1, le=GRAMMES_MAX, allow_inf_nan=False), AU_DIXIEME]


class PlannedDish(Entree):
    type: Literal["planned_dish"]
    portion_id: UUID = Field(description="La part du plat prévu, `dish.portion_id` lue dans `GET /me/today`.")


class StockDishChoice(Entree):
    """Un plat du stock, tel que la liste des barquettes le groupe : la part est choisie par le serveur."""

    recipe_id: UUID | None
    label: str = Field(min_length=1, pattern=SANS_CONTROLE)
    location: Literal["frigo", "congelateur"]
    state: Literal["au_frais", "decongelee"]


class StockDish(Entree):
    type: Literal["stock_dish"]
    dish: StockDishChoice


class Quantity(Entree):
    amount: Annotated[float, Field(gt=0, le=GRAMMES_MAX, allow_inf_nan=False)] = Field(
        description=(
            f"En grammes (`unit: g`) : 0,1 à {GRAMMES_MAX}, au dixième. "
            f"En pièces (l'unité de l'aliment) : un entier de 1 à {PIECES_MAX}."
        )
    )
    unit: str = Field(
        min_length=1,
        max_length=20,
        pattern=SANS_CONTROLE,
        description="`g`, ou l'unité de l'aliment (`pot`, `tranche`...) ; une autre unité est refusée.",
    )

    @model_validator(mode="after")
    def _selon_l_unite(self) -> Self:
        if self.unit == "g":
            AU_DIXIEME.verifie(self.amount)
        elif not (self.amount.is_integer() and 1 <= self.amount <= PIECES_MAX):
            raise ValeurRefusee(f"Une quantité en pièces est un entier de 1 à {PIECES_MAX}.")
        return self


class Food(Entree):
    """Un aliment du foyer : ses valeurs sont recalculées par le serveur, jamais envoyées."""

    type: Literal["food"]
    food_id: UUID
    quantity: Quantity


class Free(Entree):
    type: Literal["free"]
    label: Annotated[str, BeforeValidator(sans_controle)] = Field(
        min_length=1,
        max_length=80,
        description=(
            "1 à 80 caractères une fois retirés les caractères de contrôle et les espaces du bord ; gardé "
            "tel quel, comme une donnée."
        ),
    )
    kcal: int = Field(ge=0, le=5000)
    protein_g: Proteines = Field(description="En grammes, au dixième.")
    grams: Grammes | None = Field(
        description=f"Le poids mangé, de 0,1 à {GRAMMES_MAX} g au dixième ; nul s'il n'est pas connu."
    )
    estimated: bool = Field(description="Des valeurs estimées par la personne, et non lues.")


class ExtraPortion(Entree):
    """« + Manger autre chose en plus » : une part du foyer, mangée en plus du repas prévu (D23)."""

    type: Literal["chosen_portion"]
    portion_id: UUID = Field(
        description="Une part bonne du foyer : d'un autre plat, prévue pour l'autre ou un autre jour, ou du "
        "congélateur (sortie puis mangée) ; jamais celle que porte ce repas."
    )
    # `portion_version` est un `integer` de la base, comparé tel quel.
    portion_version: Annotated[StrictInt, Field(ge=1, le=2**31 - 1)] = Field(
        description="La version lue : une part qui a changé depuis est refusée (`parts_changees`)."
    )
    expired_ok: bool = Field(
        False,
        description="« Je l'ai mangée » : une part à jeter, reconnue mangée sur un repas passé seulement "
        "(A-1).",
    )


Item = Annotated[PlannedDish | StockDish | Food | Free | ExtraPortion, Field(discriminator="type")]


class NewMealEntry(Entree):
    id: UUID = Field(description="Créé par le client : le même `id` renvoyé ne note rien de plus.")
    day: date = Field(description="Le jour du repas : aujourd'hui ou l'un des 7 jours passés (Paris).")
    meal: RepasSaisi = Field(
        description="`rest` : le reste de la journée, qui ne prend que des lignes `food` et `free`, sans "
        "`part_fate` ; chaque saisie s'y ajoute (`addition`)."
    )
    habit_id: UUID | None = Field(None, description="L'habitude de la personne dont viennent les lignes.")
    items: list[Item] = Field(
        min_length=1,
        max_length=LIGNES_MAX,
        description="Au plus une ligne `planned_dish` ou `stock_dish` ; des lignes `chosen_portion`, chacune "
        "pour une part différente.",
    )
    part_fate: PortionFate | None = Field(
        None,
        description=f"{FATE_DESCRIPTION} Pris seulement quand la saisie note le repas sans manger sa part "
        "prévue, ignoré sinon ; nul : la part attend sa réponse (`POST /parts/{portion_id}/fates`).",
    )

    @model_validator(mode="after")
    def _lignes_admises(self) -> Self:
        if sum(isinstance(item, PlannedDish | StockDish) for item in self.items) > 1:
            raise ValeurRefusee("Une saisie porte au plus un plat, prévu ou du stock.")
        parts = [item.portion_id for item in self.items if isinstance(item, PlannedDish | ExtraPortion)]
        if len(set(parts)) != len(parts):
            raise ValeurRefusee("Une part se mange une fois par saisie.")
        if self.meal == "rest" and (
            self.part_fate is not None or any(not isinstance(item, Food | Free) for item in self.items)
        ):
            raise ValeurRefusee("Le reste de la journée ne prend que des aliments et des lignes libres.")
        return self


class MealEntry(Sortie):
    id: UUID
    version: int = Field(ge=1, description="La version qu'« Annuler » envoie.")
    kind: Literal["meal", "addition", "nothing"] = Field(
        description="`meal` si la saisie a noté le repas, `addition` si elle s'ajoute à un repas déjà "
        "noté ou mange des parts en plus d'un repas prévu (qui reste prévu), `nothing` si elle l'a noté "
        "« rien » (au rattrapage)."
    )
    day: date
    meal: RepasSaisi


class LineResult(Sortie):
    index: int = Field(ge=0, lt=LIGNES_MAX, description="Le rang de la ligne dans `items`.")
    result: Literal["noted", "already_noted"] = Field(
        description="`already_noted` : le plat prévu de ce repas était déjà noté ; rien n'a changé."
    )
    kcal: int | None = Field(
        description="Calculé par le serveur ; nul si le plat n'a pas de valeurs connues."
    )
    protein_g: float | None = Field(description="En grammes, au dixième ; nul comme `kcal`.")


class MealWorlds(Sortie):
    week: Week
    fridge: Fridge


class MealPatch(Sortie):
    """Les clés de `GET /me/today` qu'un repas noté change, pour le jour et le repas courants."""

    meal_row: MealRow
    journey: Journey
    streak: Streak
    chore: Chore | None
    worlds: MealWorlds
    server_now: datetime = Field(description="L'instant de la réponse, en UTC.")


class MealPatchWithOutcome(MealPatch):
    outcome: Literal["done", "already_done", "partly_done"] = Field(
        description=(
            "`already_done` : rejeu, ou repas déjà noté sans rien à ajouter ; `partly_done` : le plat prévu "
            "était déjà noté, les autres lignes s'ajoutent."
        )
    )


RELEASE_OFFER: Final = (
    "Pour `part_fate: fridge` : le prochain repas vide où poser la part prévue, avant sa date ; nulle "
    "sinon, et au rejeu."
)
LOST_MEALS: Final = (
    "Les repas prévus (de la personne ou d'un autre membre, averti) qui portaient une part mangée : ils "
    "n'ont plus rien de prévu (D21). Vide au rejeu."
)
LOST_AGAIN_MEALS: Final = (
    "Les repas prévus que les parts mangées en plus avaient quittés et qu'elles ne reprennent pas : pris "
    "depuis (`taken`), ou que la part n'atteint plus avant sa date (`expires_before`). Les autres, encore "
    "libres, la portent de nouveau (spec Semaine et Frigo § 10). Les mêmes au rejeu."
)


class LostAgainMeal(ReleasedMeal):
    """Un repas que la part rendue ne reprend pas : « Le samedi soir de Sam a changé entre-temps »."""

    reason: Literal["taken", "expires_before"] = Field(
        description=(
            "`taken` : le repas a pris autre chose depuis ; `expires_before` : il est encore libre, mais la "
            "part, sortie du congélateur, n'y tient plus."
        )
    )


REPLACEMENT_OFFERS: Final = (
    "Pour chaque repas perdu encore à venir, une part libre à y poser, tant qu'il en reste. Vide au rejeu."
)


class ReplacementOffer(MealOffer):
    """Une part libre pour un repas qui a perdu la sienne : « Je te mets une part de gratin lundi soir ? »."""

    dish_id: UUID = Field(description="Le plat de la part offerte, pas forcément celui de la part perdue.")
    short_name: str


class PantryProduct(Sortie):
    product_id: UUID
    label: str
    place: Place
    unit: str = Field(description="L'unité du produit, celle de `before` et `after`.")
    before: float
    after: float = Field(description="`0` : le produit est fini, il a quitté le stock.")


class PantryLine(Sortie):
    index: int = Field(ge=0, lt=LIGNES_MAX, description="Le rang de l'aliment dans `items`.")
    outcome: Literal["followed", "untouched"] = Field(
        description=(
            "`untouched` : aucun produit compté ne se convertit dans l'unité mangée ; le stock n'a pas bougé."
        )
    )
    products: list[PantryProduct] = Field(description="Les produits pris, du plus tôt périmé au plus tard.")


class Pantry(Sortie):
    outcome: Literal["followed", "untouched", "none"] = Field(
        description=(
            "`untouched` dès qu'un aliment n'a pas pu suivre son stock ; `none` : aucun aliment noté n'a de "
            "produit compté."
        )
    )
    lines: list[PantryLine] = Field(description="Les aliments qui ont un produit compté au stock.")


class MealEntryNoted(Sortie):
    entry: MealEntry | None = Field(
        description="Nulle quand toutes les lignes sont `already_noted` : aucune saisie, rien à annuler."
    )
    lines: list[LineResult] = Field(min_length=1, max_length=LIGNES_MAX)
    release_offer: MealOffer | None = Field(description=RELEASE_OFFER)
    lost_meals: list[ReleasedMeal] = Field(description=LOST_MEALS)
    replacement_offers: list[ReplacementOffer] = Field(description=REPLACEMENT_OFFERS)
    pantry: Pantry | None = Field(
        description="Ce que les aliments notés ont pris au stock, rendu à l'annulation. Nul au rejeu."
    )
    patch: MealPatchWithOutcome

    @classmethod
    def from_result(cls, result: Mapping[str, Any], server_now: datetime) -> Self:
        """Ce que `public.note_un_repas` a rendu (`status` `ok`), à l'instant `server_now` de la réponse."""
        return cls.model_validate(
            {
                "entry": result["entry"],
                "lines": result["lines"],
                "release_offer": result["release_offer"],
                "lost_meals": result["lost_meals"],
                "replacement_offers": result["replacement_offers"],
                "pantry": result["pantry"],
                "patch": result["today"] | {"server_now": server_now, "outcome": result["outcome"]},
            }
        )


class PortionsEaten(Sortie):
    entry: MealEntry = Field(
        description="La saisie du repas (`meal`), ou ajoutée au repas déjà noté (`addition`)."
    )
    release_offer: MealOffer | None = Field(description=RELEASE_OFFER)
    lost_meals: list[ReleasedMeal] = Field(description=LOST_MEALS)
    replacement_offers: list[ReplacementOffer] = Field(description=REPLACEMENT_OFFERS)
    dish: DishDetail | None = Field(description=DISH_REREAD)
    patch: MealPatchWithOutcome


class EntryCancellation(Entree):
    # `p_version` est un `integer` de la base : au-delà, l'appel ne trouverait plus la fonction.
    entry_version: Annotated[StrictInt, Field(ge=1, le=2**31 - 1)] = Field(
        description="La version lue : `entry.version`, ou `meal_row.last_entry.version` de `GET /me/today`."
    )


class CancelledMealEntry(MealEntry):
    version: int = Field(ge=2, description="La version de la saisie annulée.")
    cancelled: Literal[True]


class MealEntryCancelled(Sortie):
    entry: CancelledMealEntry
    restored_planned: bool = Field(
        description=(
            "Vrai si le repas porte de nouveau un plat prévu (toujours pour un ajout) ; faux si le plat "
            "d'avant n'est plus disponible ou s'il n'y en avait pas : le repas revient sans plat."
        )
    )
    lost_meals: list[LostAgainMeal] = Field(description=LOST_AGAIN_MEALS)
    patch: MealPatch


class ProblemeDuRepas(ProblemDetails, Sortie):
    """Un `409` du repas rend l'état à jour : le front le fusionne et propose de nouveau, sans relecture."""

    today: MealPatch | None = Field(None, description="Absent pour `requete_en_cours`.")
    parts: list[IneligiblePortion] | None = Field(
        None,
        description="Pour `part_non_eligible` : les parts choisies refusées, ou la part prévue que "
        "`part_fate` ne prend pas, et pourquoi.",
    )
