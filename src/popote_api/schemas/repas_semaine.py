"""Les modèles de la feuille d'un repas de la semaine (spec § 5.2 ; plan « Semaine et Frigo », W12, S3).

Aucun texte rédigé : des codes, des nombres, des jours, et pour seules chaînes libres le nom d'un plat et le
libellé d'« Autre chose ». Le front compose les phrases (« À sortir lundi soir », « encore congelée »).

Les bornes de la feuille sont celles de `public.change_un_repas` (0281), celles d'un déplacement celles de
`public.deplace_un_repas` (0282), qui les vérifient de nouveau : la route refuse d'abord, pour qu'un corps
hors contrat soit un `422` lisible.
"""

import unicodedata
from datetime import date
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import BeforeValidator, Field, model_validator

from popote_api.domain.moment import Repas
from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.aujourdhui import MealMoment
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.frigo import Urgency
from popote_api.schemas.semaine import SlotDish, WeekPatch

# Deux membres au plus par foyer : une carte à deux au plus.
GUESTS_MAX: Final = 2


class MealChoice(Sortie):
    dish: SlotDish
    place: Literal["fridge", "freezer"] = Field(
        description="Le lieu de la part choisie ; une part sortie est au frigo."
    )
    portions: int = Field(ge=1, description="Les parts du plat libres et encore bonnes ce jour-là.")
    urgency: Urgency = Field(description="Celle de la part choisie.")
    portion_id: UUID = Field(
        description="La part que le serveur poserait, comme au placement : la sienne, puis celle de "
        "personne, puis celle de l'autre."
    )
    due_on: date = Field(description="Le jour où la part choisie cesse d'être bonne.")
    take_out_on: date | None = Field(
        description="Une part congelée se sort la veille du repas : ce jour-là ; nul sinon."
    )
    still_frozen: bool = Field(
        description="Une part congelée sur un repas d'aujourd'hui : trop tard pour la sortir la veille, "
        "elle sera encore congelée."
    )


class MealChoices(Sortie):
    choices: list[MealChoice] = Field(
        description="Un plat par entrée : le frigo d'abord, puis la part la plus pressée, puis le nom."
    )


def _without_control_characters(value: object) -> object:
    # Comme une ligne de repas (`schemas/repas.py`) : la base refuse `[[:cntrl:]]`, la catégorie Unicode `Cc`.
    if not isinstance(value, str):
        return value
    return "".join(c for c in value if unicodedata.category(c) != "Cc").strip()


class NewPortionPlan(Entree):
    kind: Literal["portion"]
    dish_id: UUID
    portion_id: UUID | None = Field(
        None,
        description="La part de `GET /meal-choices`, pour un seul convive ; sans elle, le serveur choisit.",
    )


class NewOtherPlan(Entree):
    kind: Literal["other"]
    label: Annotated[str, BeforeValidator(_without_control_characters)] = Field(
        min_length=1,
        max_length=80,
        description="1 à 80 caractères une fois retirés les caractères de contrôle et les espaces du bord.",
    )


class NewAwayPlan(Entree):
    kind: Literal["away"]


class NewEmptyPlan(Entree):
    kind: Literal["empty"]


NewPlan = Annotated[NewPortionPlan | NewOtherPlan | NewAwayPlan | NewEmptyPlan, Field(discriminator="kind")]


class MealGuest(Entree):
    person_id: UUID
    slot_version: int = Field(ge=0, description="Celle de la case lue ; 0 si elle n'existe pas.")
    plan: NewPlan = Field(
        description=(
            "`portion` : « Un autre plat » ; `other` : « Autre chose » ; `away` : « Je ne mange pas là » ; "
            "`empty` : « Vider », ou retirer ce convive de la carte."
        )
    )


class MealChange(Entree):
    id: UUID = Field(description="Créé par le client : le même `id` renvoyé n'écrit rien de plus.")
    day: date
    meal: Repas
    persons: list[MealGuest] = Field(
        min_length=1, max_length=GUESTS_MAX, description="Chaque convive dont la feuille change, une fois."
    )

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if len({guest.person_id for guest in self.persons}) < len(self.persons):
            raise ValeurRefusee("Un convive se donne une fois.")
        portions = [
            g.plan.portion_id
            for g in self.persons
            if isinstance(g.plan, NewPortionPlan) and g.plan.portion_id
        ]
        if len(set(portions)) < len(portions):
            raise ValeurRefusee("Une part se pose sur un convive au plus.")
        return self


class PortionFate(Sortie):
    code: Literal["part_released", "part_stays_in_fridge", "part_stays_in_freezer"] = Field(
        description=(
            "La part qu'avait ce convive n'est plus prévue : libre (`part_released`), ou, pour « Je ne mange "
            "pas là », restée au frigo ou au congélateur."
        )
    )
    person_id: UUID
    dish_id: UUID


class TakeOutNeeded(Sortie):
    code: Literal["take_out_needed"] = Field(
        description="Une part congelée posée sur un repas d'après aujourd'hui : à sortir la veille."
    )
    dish_id: UUID
    day: date
    meal: Repas
    take_out_on: date


Consequence = Annotated[PortionFate | TakeOutNeeded, Field(discriminator="code")]


class MealChanged(Sortie):
    outcome: Literal["done", "already_done"] = Field(description="`already_done` : le même `id` renvoyé.")
    meals: list[MealMoment] = Field(description="Les repas réécrits.")
    consequences: list[Consequence] = Field(
        description="Ce que le changement a fait aux parts ; vide pour `already_done` (dit au premier envoi)."
    )
    week_patch: WeekPatch


class MovingGuest(Entree):
    person_id: UUID
    slot_version: int = Field(ge=0, description="Celle de sa case à ce repas, lue ; 0 si elle n'existe pas.")


class MealMoveEnd(Entree):
    day: date
    meal: Repas
    persons: list[MovingGuest] = Field(
        min_length=1, max_length=GUESTS_MAX, description="Chaque convive de la carte, une fois."
    )

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if len({guest.person_id for guest in self.persons}) < len(self.persons):
            raise ValeurRefusee("Un convive se donne une fois.")
        return self


class MealMove(Entree):
    id: UUID = Field(description="Créé par le client : le même `id` renvoyé ne déplace rien de plus.")
    from_: MealMoveEnd = Field(alias="from", description="Le repas de la carte.")
    to: MealMoveEnd = Field(description="Le repas visé : ce qui y est prévu prend la place de la carte.")

    @model_validator(mode="after")
    def _same_guests(self) -> Self:
        if {g.person_id for g in self.from_.persons} != {g.person_id for g in self.to.persons}:
            raise ValeurRefusee("Une carte se déplace pour ses convives, les mêmes des deux côtés.")
        return self


class MealMoved(Sortie):
    outcome: Literal["done", "already_done"] = Field(description="`already_done` : le même `id` renvoyé.")
    meals: list[MealMoment] = Field(description="Le repas de départ, puis celui d'arrivée.")
    consequences: list[TakeOutNeeded] = Field(
        description="Une part congelée qui change de jour pour un repas d'après aujourd'hui ; vide pour "
        "`already_done`."
    )
    week_patch: WeekPatch


class ProblemeDuChangement(ProblemDetails, Sortie):
    """Un `409` porte la semaine relue, à montrer sans relire ; `422 trop_tard`, la date de la part.

    Le même pour un changement et pour un déplacement.
    """

    week_patch: WeekPatch | None = Field(
        None, description="Pour `semaine_changee`, `repas_note` et `plus_de_part`."
    )
    person_ids: list[UUID] | None = Field(
        None,
        description="Pour `repas_note` (les convives dont un repas est noté, ou « pas là » au "
        "déplacement) et `plus_de_part` (ceux sans part).",
    )
    dish_id: UUID | None = Field(None, description="Pour `plus_de_part` et `trop_tard`.")
    due_on: date | None = Field(
        None,
        description="Pour `trop_tard` : au changement, la plus tardive des dates des parts libres de ce "
        "plat ; au déplacement, celle de la part.",
    )
