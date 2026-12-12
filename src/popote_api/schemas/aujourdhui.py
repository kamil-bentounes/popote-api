"""Les modèles de `GET /me/today` : l'écran « Aujourd'hui » (spec #57, plan API « Aujourd'hui », P1).

Aucun texte rédigé : des codes, des nombres, des jours, et seulement trois sortes de chaînes libres (le nom
d'un plat, le prénom de la personne et, s'il a mangé le même plat, celui de l'autre membre). Le front compose
les phrases. Un monde dont les champs changent selon son état est une union discriminée par `state` ; les
autres gardent un seul modèle et une énumération d'états.
"""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from popote_api.domain.moment import Repas, Salutation
from popote_api.schemas.base import Sortie
from popote_api.schemas.budget_etat import Tuile


class Person(Sortie):
    first_name: str
    color_slot: int = Field(
        ge=1, description="Le rang d'ancienneté dans le foyer : 1 pour le premier membre."
    )


class Streak(Sortie):
    days: int = Field(ge=0)
    counts_today: bool


class Dish(Sortie):
    name: str
    short_name: str
    image_id: UUID | None = Field(description="La recette dont on montre la photo ; nul sans photo.")
    portion_id: UUID | None = Field(description="La part prévue ou mangée ; nul pour « autre chose ».")


class LastEntry(Sortie):
    """La dernière saisie vivante de ce repas : celle que « Annuler » désigne, avec sa version."""

    id: UUID
    version: int = Field(ge=1)
    kind: Literal["meal", "addition", "nothing"]
    estimated: bool


class OtherMember(Sortie):
    first_name: str


class MealRow(Sortie):
    state: Literal["planned", "eaten", "other_noted", "nothing_planned"] = Field(
        description="Lu sur la case de la personne, jamais sur une saisie."
    )
    dish: Dish | None = Field(description="Nul pour `nothing_planned`.")
    last_entry: LastEntry | None = Field(description="Nul si rien n'a été noté par l'API pour ce repas.")
    other_ate_planned: OtherMember | None = Field(
        description="L'autre membre, s'il a mangé à ce repas le plat que la personne a prévu ; nul sinon."
    )


class Gauge(Sortie):
    value: int = Field(ge=0)
    goal: int | None = Field(description="Nul tant que les objectifs ne sont pas réglés.")


class Journey(Sortie):
    goals_set: bool
    energy: Gauge = Field(description="En kcal.")
    protein: Gauge = Field(description="En grammes.")


class DiscardThawed(Sortie):
    kind: Literal["discard_thawed"]
    dish_short_name: str
    portion_ids: list[UUID] = Field(min_length=1, max_length=50)
    thawed_on: date


class MealMoment(Sortie):
    day: date
    meal: Repas


class TakeOut(Sortie):
    kind: Literal["take_out"]
    dish_short_name: str
    portion_ids: list[UUID] = Field(min_length=1, max_length=50)
    for_: MealMoment = Field(alias="for", description="Le repas pour lequel sortir ces parts.")


Chore = Annotated[DiscardThawed | TakeOut, Field(discriminator="kind")]


class NextMeal(Sortie):
    day: date
    meal: Repas
    short_name: str


class WeekUpcoming(Sortie):
    state: Literal["upcoming"]
    next: list[NextMeal] = Field(min_length=1, max_length=2)


class WeekNothingPlanned(Sortie):
    state: Literal["nothing_planned"]


Week = Annotated[WeekUpcoming | WeekNothingPlanned, Field(discriminator="state")]


class SingleDish(Sortie):
    short_name: str
    portions: int = Field(ge=1)


class Fridge(Sortie):
    state: Literal["empty", "ok", "to_take_out", "to_discard"] = Field(
        description="« À jeter » passe avant « à sortir »."
    )
    portions: int = Field(
        ge=0, description="Les parts encore à manger, frigo et congélateur ; sans les parts à jeter."
    )
    dishes: int = Field(ge=0)
    to_take_out: int = Field(ge=0)
    to_discard: int = Field(ge=0)
    single_dish: SingleDish | None = Field(description="Le plat, quand il n'y en a qu'un.")


class Kitchen(Sortie):
    state: Literal["new_session", "suggest", "in_progress"]
    highlight: bool = Field(description="Vrai pour `suggest` seulement : la seule tuile mise en avant.")
    suggested_day: date = Field(
        description="Le prochain jour, aujourd'hui compris, du jour de cuisine habituel."
    )


class Worlds(Sortie):
    week: Week
    fridge: Fridge
    budget: Tuile
    kitchen: Kitchen


class Popote(Sortie):
    available: bool
    back_at: datetime | None = Field(description="Quand Popote revient ; nul si on ne le sait pas.")


class Today(Sortie):
    day: date = Field(description="Le jour de Paris.")
    meal: Repas = Field(description="`lunch` jusqu'à 15 h (Paris), `dinner` ensuite.")
    greeting: Salutation = Field(description="`daytime` de 5 h à 18 h, `evening` sinon.")
    valid_until: datetime = Field(
        description="Le prochain changement de jour, de repas ou de salutation : relire alors."
    )
    person: Person
    streak: Streak
    meal_row: MealRow
    journey: Journey
    chore: Chore | None = Field(description="La chose la plus pressée du foyer ; nulle s'il n'y en a pas.")
    worlds: Worlds
    popote: Popote
