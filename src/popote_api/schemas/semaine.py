"""Les modèles de `GET /me/week` : l'écran « Semaine » (spec § 4.4, § 4.5, § 5 ; plan « Semaine et Frigo »).

Aucun texte rédigé : des codes, des nombres, des jours, et seulement trois sortes de chaînes libres (le prénom
d'un membre, le nom d'un plat et ce qu'on a écrit pour « autre chose »). Le front compose les phrases. Ce qui
change de champs selon sa sorte est une union discriminée : le plan d'un repas et la carte par `kind`, leur
étiquette par `code`, la bulle par `kind`.
"""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from popote_api.domain.moment import Repas
from popote_api.schemas.aujourdhui import MealMoment
from popote_api.schemas.base import Sortie


class Member(Sortie):
    person_id: UUID
    first_name: str
    color_slot: int = Field(
        ge=1, description="Le rang d'ancienneté dans le foyer : 1 pour le premier membre."
    )


class SlotDish(Sortie):
    dish_id: UUID
    short_name: str
    image_id: UUID | None = Field(description="La recette dont on montre la photo ; nul sans photo.")


class PortionPlan(Sortie):
    kind: Literal["portion"]
    dish: SlotDish
    portion_id: UUID
    for_person_id: UUID | None = Field(
        description="Le membre pour qui la part a été dressée ; nul pour tous."
    )
    label: str = Field(description="Le nom de la part.")


class OtherPlan(Sortie):
    kind: Literal["other"]
    label: str = Field(description="Ce qu'on a écrit : « Resto », ou ce qu'on a noté avoir mangé.")


Plan = Annotated[PortionPlan | OtherPlan, Field(discriminator="kind")]


class MealSlot(Sortie):
    """Le repas d'un membre, lu sur sa case ; une case qui n'existe pas encore est rendue en version 0."""

    person_id: UUID
    version: int = Field(ge=0, description="À rendre telle quelle à toute écriture de cette case.")
    state: Literal["nothing_planned", "planned", "away", "eaten", "eaten_other", "nothing_eaten"]
    needs_noting: bool = Field(
        description="Un repas passé ces 7 jours, prévu, vide ou « pas là », pas noté, fini après l'arrivée "
        "de la personne au foyer, d'un jour qu'elle n'a pas marqué « je ne note pas ce jour »."
    )
    plan: Plan | None = Field(description="Ce qui est prévu ou a été mangé ; nul s'il n'y a rien à montrer.")
    set_by: UUID | None = Field(description="Le membre qui a rempli la case ; nul si on ne le sait pas.")
    skipped: bool = Field(description="Le repas a été passé au rattrapage (« Je ne sais plus »).")


class TakeOutLabel(Sortie):
    code: Literal["to_take_out"]
    day: date = Field(description="Le jour où sortir la part : la veille du repas.")


class CardStateLabel(Sortie):
    code: Literal["still_frozen", "eat_today", "eaten", "taken_out"]


CardLabel = Annotated[TakeOutLabel | CardStateLabel, Field(discriminator="code")]


class PortionCard(Sortie):
    kind: Literal["portion"]
    person_ids: list[UUID] = Field(min_length=1, description="Ceux qui mangent ce plat à ce repas, par rang.")
    dish_id: UUID
    from_other: list[UUID] = Field(description="Ceux qui mangent une part dressée pour un autre membre.")
    label: CardLabel | None


class OtherCard(Sortie):
    kind: Literal["other"]
    person_ids: list[UUID] = Field(min_length=1)
    text: str = Field(description="Ce qu'on a écrit pour « autre chose ».")
    label: CardLabel | None


Card = Annotated[PortionCard | OtherCard, Field(discriminator="kind")]


class WeekMeal(Sortie):
    meal: Repas
    passed: bool = Field(description="Le midi passe à 15 h (Paris), le soir à minuit.")
    slots: list[MealSlot] = Field(min_length=1, description="Une case par membre, par rang.")
    cards: list[Card] = Field(description="Deux membres qui mangent le même plat font une seule carte.")


class WeekDay(Sortie):
    day: date
    editable: bool
    marked: bool = Field(
        description=(
            "J'ai dit « je ne note pas ce jour » (`PUT /me/day-marks/{day}`) ; jamais rendu pour l'autre"
            " membre."
        )
    )
    meals: list[WeekMeal] = Field(min_length=2, max_length=2, description="Le midi, puis le soir.")


class PlannedMeal(Sortie):
    day: date
    meal: Repas
    plan: Plan


class Replacement(Sortie):
    dish_id: UUID
    short_name: str
    portion_id: UUID
    portion_version: int = Field(ge=1)


class PartTaken(Sortie):
    kind: Literal["part_taken"]
    taker_first_name: str | None = Field(description="Nul si ce membre a quitté le foyer depuis.")
    dish_short_name: str | None = Field(description="Nul si le plat n'a plus aucune part.")
    lost_meals: list[MealMoment] = Field(min_length=1)
    ids: list[UUID] = Field(
        min_length=1,
        description="Les avis à marquer lus par « Je regarde » : `POST /me/taken-notices/reads`.",
    )
    replacement: Replacement | None = Field(description="Une part libre et bonne à proposer ; nulle sinon.")


class FreshPortions(Sortie):
    kind: Literal["fresh_portions"]
    count: int = Field(ge=1)


class UnplacedPortions(Sortie):
    kind: Literal["unplaced_portions"]
    dish_id: UUID
    dish_short_name: str
    count: int = Field(ge=1)
    due_on: date = Field(description="À manger avant ce jour.")
    freezable: Literal["yes", "check", "no"] = Field(description="`check` : à vérifier sur la recette.")


class UncaughtMeals(Sortie):
    kind: Literal["uncaught_meals"]
    count: int = Field(ge=1)
    oldest_day: date
    newest_day: date


class EmptyMealAhead(Sortie):
    kind: Literal["empty_meal_ahead"]
    next_planned: PlannedMeal | None = Field(description="Mon prochain repas prévu ; nul s'il n'y en a pas.")
    empty: MealMoment = Field(description="Mon premier repas vide, d'ici demain soir.")


class AllSet(Sortie):
    kind: Literal["all_set"]
    next: PlannedMeal | None = Field(description="Mon prochain repas prévu ; nul s'il n'y en a pas.")
    covered_until: MealMoment | None = Field(
        description="Mon dernier repas couvert avant le premier vide ; nul si rien n'est couvert."
    )


Bubble = Annotated[
    PartTaken | FreshPortions | UnplacedPortions | UncaughtMeals | EmptyMealAhead | AllSet,
    Field(discriminator="kind"),
]


class WeekFresh(Sortie):
    count: int = Field(
        ge=0,
        description="Les parts bonnes, sur aucun repas, créées depuis la dernière réponse au placement.",
    )
    cursor: str | None = Field(
        description="Opaque : à rendre tel quel en `fresh_cursor` au placement ; nul sans part neuve."
    )


class Week(Sortie):
    today: date = Field(description="Le jour de Paris, selon l'horloge de la base.")
    server_now: datetime = Field(description="L'horloge de la base, lue une fois pour toute la réponse.")
    valid_until: datetime = Field(
        description="Le prochain passage d'un repas ou de « Sors… » : relire alors."
    )
    me: UUID
    people: list[Member] = Field(min_length=1, description="Les membres du foyer, par rang.")
    days: list[WeekDay] = Field(min_length=14, max_length=14, description="De 7 jours avant à 6 jours après.")
    bubble: Bubble = Field(description="La première des six situations qui s'applique.")
    fresh: WeekFresh


class WeekPatch(Sortie):
    """Ce qu'une écriture de la semaine a pu changer, à fusionner dans `Week` sans relire."""

    today: date
    server_now: datetime
    valid_until: datetime
    people: list[Member] = Field(min_length=1)
    days: list[WeekDay] = Field(
        min_length=7, max_length=7, description="D'aujourd'hui à aujourd'hui + 6 : les jours qu'on remplit."
    )
    bubble: Bubble
