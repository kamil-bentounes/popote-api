"""La liste de courses telle que l'écran la lit (spec Cuisiner § 9.2, § 13)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Sortie

Aisle = Literal[
    "produce",
    "butcher_fish",
    "chilled",
    "frozen",
    "dry_savory",
    "dry_sweet",
    "drinks",
    "cleaning",
    "hygiene",
    "other",
]
ListUnit = Literal["g", "cl", "piece"]


class Quantity(Sortie):
    amount: float
    unit: ListUnit


class SessionNeed(Sortie):
    """Ce qu'une session demande de l'article, avant le placard."""

    session_id: UUID
    amount: float
    unit: ListUnit


class LineRecipe(Sortie):
    recipe_id: UUID
    title: str | None = Field(description="Le titre que la session a copié ; nul s'il ne l'a pas été.")


class LinePurpose(Sortie):
    recipes: list[LineRecipe] = Field(description="Les recettes des sessions qui demandent l'article.")
    manual: bool = Field(description="Une ligne ajoutée à la main, ou gardée par « Je repasserai ».")


class ShoppingLine(Sortie):
    line_key: str = Field(
        description="`food:<aliment>` ou `label:<nom>` : ce que vise un geste sur la ligne."
    )
    name: str
    state: Literal["to_buy", "to_resume", "partly", "checked", "at_home"] = Field(
        description="`partly` : prise, mais le besoin a monté depuis ; `to_buy` dit la différence."
    )
    to_buy: list[Quantity] = Field(description="Ce qui reste à acheter, en g, cl puis pièces ; vide : rien.")
    taken: list[Quantity] | None = Field(
        description="La quantité prise en cochant ; nulle sans coche qui compte."
    )
    at_home: list[Quantity] = Field(description="Ce que le placard couvre (« tu en as 300 g »).")
    at_home_unknown: bool = Field(description="Un article du placard sans quantité comparable (« un pot »).")
    checked_by: UUID | None = Field(description="La personne qui l'a cochée ; son nom est dans `checked_by`.")
    needs: list[SessionNeed]
    for_: LinePurpose = Field(alias="for", description="Pour quoi l'article est là.")
    recurring: bool = Field(description="« Le remettre à chaque fois ».")
    version: int = Field(
        description='À rendre dans `If-Match: "v<version>"` pour un geste sur la ligne ; 0 : jamais écrite.'
    )


class AisleLines(Sortie):
    aisle: Aisle
    lines: list[ShoppingLine] = Field(description="Les lignes cochées en bas, puis par nom.")


class Counts(Sortie):
    done: int = Field(description="Les lignes cochées.")
    total: int = Field(description="Les lignes des rayons, cochées comprises.")


class CheckingPerson(Sortie):
    name: str


class LastAisleOfOther(Sortie):
    """Où est l'autre : le rayon de la dernière ligne cochée par une autre personne que soi."""

    person_id: UUID
    aisle: Aisle
    checked_at: datetime


class ShoppingList(Sortie):
    aisles: list[AisleLines] = Field(description="Dans l'ordre du magasin ; un rayon vide n'y est pas.")
    at_home: list[ShoppingLine] = Field(
        description="« Déjà chez toi » : ce que le placard couvre entièrement."
    )
    counts: Counts
    estimate_cents: int | None = Field(
        description="Ce que coûteront les articles à acheter, d'après les derniers prix du foyer (moins de "
        "12 mois) ; nulle dès qu'un article alimentaire n'a pas de prix."
    )
    checked_by: dict[UUID, CheckingPerson] = Field(
        description="Le nom de chaque personne qui a coché une ligne."
    )
    last_aisle_of_other: LastAisleOfOther | None
