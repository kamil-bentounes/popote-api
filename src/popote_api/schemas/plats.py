"""Les modèles des gestes de la fiche d'un plat (plan « Semaine et Frigo », W15d, S8 ; spec § 9, § 10 ; D10).

Aucun texte rédigé : des codes, des jours, des identifiants. Le front compose les phrases (« Sortie ! Je la
mets à demain midi ? », « Annuler »).

Les bornes d'un geste sont celles de `private.identifiants_du_geste` (0283), qui les vérifie de nouveau : la
route refuse d'abord, pour qu'un corps hors contrat soit un `422` lisible.
"""

from datetime import date, datetime
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.domain.moment import Repas
from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.frigo import DishDetail
from popote_api.schemas.semaine import WeekPatch

PORTIONS_MAX: Final = 50
DISH_REREAD: Final = "La fiche relue ; nulle si le plat n'a plus aucune part vivante."


class ChosenPortion(Entree):
    portion_id: UUID
    version: int = Field(ge=1, description="Celle que la fiche a donnée.")


class PortionGesture(Entree):
    id: UUID = Field(
        description="Créé par le client : le même `id` renvoyé ne refait rien ; « Annuler » le désigne."
    )
    parts: list[ChosenPortion] = Field(
        min_length=1, max_length=PORTIONS_MAX, description="Des parts du plat, chacune une fois."
    )

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if len({part.portion_id for part in self.parts}) < len(self.parts):
            raise ValeurRefusee("Une part se donne une fois.")
        return self


class Freezing(PortionGesture):
    release_planned: bool = Field(
        description="« Je les retire de lundi soir ? » : `true` lâche les repas prévus de ces parts ; "
        "`false` les y laisse, congelées."
    )


class ReleasedMeal(Sortie):
    day: date
    meal: Repas
    person_id: UUID


class MealOffer(Sortie):
    """« Sortie ! Je la mets à demain soir ? » : un repas vide de demain pour une part sortie sans repas."""

    portion_id: UUID
    day: date
    meal: Repas
    person_id: UUID = Field(description="Celui qui a sorti la part : c'est son repas.")
    slot_version: int = Field(ge=0, description="À rendre telle quelle pour y poser la part.")


class GestureDone(Sortie):
    outcome: Literal["done", "already_done"] = Field(description="`already_done` : le même `id` renvoyé.")
    gesture_id: UUID
    undo_until: datetime = Field(
        description="« Annuler » est permis jusque-là, à l'heure de la base (l'écran ne l'offre que 6 s)."
    )
    dish: DishDetail | None = Field(description=DISH_REREAD)
    week_patch: WeekPatch = Field(description="La semaine relue après le geste.")


class GestureReleasingMeals(GestureDone):
    released_meals: list[ReleasedMeal] = Field(
        description="Les repas prévus que le geste a vidés ; vide pour `already_done` (dit au premier envoi)."
    )


class TakeOutDone(GestureDone):
    offers: list[MealOffer] = Field(
        description="Une offre par part sortie sans repas, tant que demain a des repas vides ; vide pour "
        "`already_done`."
    )


class GestureCancelled(Sortie):
    dish: DishDetail | None = Field(description=DISH_REREAD)
    restored: list[UUID] = Field(
        description="Les parts revenues à leur état et à leur date d'avant, sans repas."
    )
    not_restored: list[UUID] = Field(
        description="Les parts changées depuis le geste, laissées telles quelles."
    )


class IneligiblePortion(Sortie):
    portion_id: UUID
    reason: Literal[
        "eaten",
        "discarded",
        "to_discard",
        "not_frozen",
        "take_out_too_late",
        "already_frozen",
        "taken_out",
        "not_freezable",
        "freeze_too_late",
    ]


class ProblemeDuGeste(ProblemDetails, Sortie):
    """Un `409` porte la fiche relue, à montrer sans relire."""

    dish: DishDetail | None = Field(
        None,
        description="Pour `parts_changees`, `part_non_eligible` et `annulation_trop_tard` : " + DISH_REREAD,
    )
    parts: list[IneligiblePortion] | None = Field(
        None, description="Pour `part_non_eligible` : chaque part que le geste ne prend pas, et pourquoi."
    )
