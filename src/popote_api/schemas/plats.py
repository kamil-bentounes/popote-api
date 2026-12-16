"""Les modèles des gestes de la fiche d'un plat (« Semaine et Frigo », W15c, W15d, S8 ; spec § 9, § 10 ; D10).

Aucun texte rédigé : des codes, des jours, des identifiants. Le front compose les phrases (« Sortie ! Je la
mets à demain midi ? », « Annuler »).

Les bornes d'un geste sont celles de `private.identifiants_du_geste` (0283), qui les vérifie de nouveau : la
route refuse d'abord, pour qu'un corps hors contrat soit un `422` lisible.
"""

from datetime import date, datetime
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.domain.moment import Repas
from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.frigo import DishDetail
from popote_api.schemas.semaine import WeekPatch

PORTIONS_MAX: Final = 50
DISH_REREAD: Final = "La fiche relue ; nulle si le plat n'a plus aucune part vivante."

# « Et ta part de lasagnes ? » (D20) : le devenir d'une part prévue qu'on ne mange pas.
PortionFate = Literal["fridge", "freezer", "trash"]
FATE_DESCRIPTION: Final = (
    "Le devenir de la part prévue qu'on ne mange pas : « Au frigo » (`fridge`, libre, avec une offre de "
    "repas vide), « Au congélateur » (`freezer`), « À la poubelle » (`trash`)."
)


class ChosenPortion(Entree):
    portion_id: UUID
    version: int = Field(ge=1, description="Celle que la fiche a donnée.")


class ChosenPortions(Entree):
    parts: list[ChosenPortion] = Field(
        min_length=1, max_length=PORTIONS_MAX, description="Des parts du plat, chacune une fois."
    )

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if len({part.portion_id for part in self.parts}) < len(self.parts):
            raise ValeurRefusee("Une part se donne une fois.")
        return self


class PortionGesture(ChosenPortions):
    id: UUID = Field(
        description="Créé par le client : le même `id` renvoyé ne refait rien ; « Annuler » le désigne."
    )


class Freezing(PortionGesture):
    release_planned: bool = Field(
        description="« Je les retire de lundi soir ? » : `true` lâche les repas prévus de ces parts ; "
        "`false` les y laisse, congelées."
    )


class Eating(ChosenPortions):
    id: UUID = Field(
        description="Créé par le client, l'identifiant de la saisie : le même `id` renvoyé ne mange rien de "
        "plus ; « Annuler » le désigne (`POST /me/meal-entries/{entry_id}/cancellations`)."
    )
    day: date = Field(
        description="Le jour du repas montré à l'écran : aujourd'hui ou l'un des 7 jours passés (Paris)."
    )
    meal: Repas = Field(description="Le repas montré à l'écran, jamais déduit de l'heure.")
    expired_ok: bool = Field(
        False,
        description="« Je l'ai mangée » : des parts à jeter, reconnues mangées sur un repas passé seulement.",
    )
    part_fate: PortionFate | None = Field(
        None,
        description=f"{FATE_DESCRIPTION} Pour la part prévue à ce repas, si elle n'est pas mangée ; nul : "
        "elle attend sa réponse (`POST /parts/{portion_id}/fates`).",
    )


class Correction(ChosenPortions):
    """Un changement partiel : seuls les champs donnés changent, et il en faut au moins un."""

    cooked_on: date | None = Field(
        None,
        description="Le vrai jour de cuisson : pas dans le futur, et jamais plus tard que celui d'une part "
        "choisie. La date à manger le suit si elle suivait la règle ; une date donnée reste.",
    )
    for_person_id: UUID | None = Field(
        None, description="Un membre du foyer ; `null` : la part est pour vous deux."
    )

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        if not self.model_fields_set & {"cooked_on", "for_person_id"}:
            raise ValeurRefusee("Une correction change le jour de cuisson ou la personne.")
        if "cooked_on" in self.model_fields_set and self.cooked_on is None:
            raise ValeurRefusee("Le jour de cuisson ne se retire pas.")
        return self


class Removal(ChosenPortions):
    reason: Literal["fewer", "ate_it"] = Field(
        description="`fewer` : « Il y en a moins » ; `ate_it` : « Je l'ai mangée », pour une part à jeter "
        "depuis 7 jours ou plus. Le retrait n'est jamais compté comme jeté."
    )


class ReleasedMeal(Sortie):
    day: date
    meal: Repas
    person_id: UUID


class MealOffer(Sortie):
    """Un repas vide où poser une part libre : « Sortie ! Je la mets à demain soir ? », « Au frigo » (D20)."""

    portion_id: UUID
    day: date
    meal: Repas
    person_id: UUID = Field(
        description="C'est son repas : qui a sorti la part, ou dont le repas prévu la portait."
    )
    slot_version: int = Field(ge=0, description="À rendre telle quelle pour y poser la part.")


class PortionFateAnswer(Entree):
    id: UUID = Field(description="Créé par le client : le même `id` renvoyé ne refait rien.")
    # `p_version` est un `integer` de la base : au-delà, l'appel ne trouverait plus la fonction.
    version: Annotated[int, Field(ge=1, le=2**31 - 1)] = Field(description="Celle de la part lue.")
    fate: PortionFate = Field(description=FATE_DESCRIPTION)


class PortionFateDone(Sortie):
    outcome: Literal["done", "already_done"] = Field(description="`already_done` : le même `id` renvoyé.")
    offer: MealOffer | None = Field(
        description="Pour `fridge` : le prochain repas vide de la personne avant la date de la part, s'il y "
        "en a un ; nulle sinon, et pour `already_done`."
    )
    week_patch: WeekPatch = Field(description="La semaine relue après la réponse.")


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


class TakeOutDone(GestureReleasingMeals):
    """`released_meals` : les repas prévus à la nouvelle date de la part, ou après, ne la portent plus."""

    offers: list[MealOffer] = Field(
        description="Une offre par part sortie sans repas, tant que demain a des repas vides ; vide pour "
        "`already_done`."
    )


class CorrectionDone(Sortie):
    dish: DishDetail | None = Field(description=DISH_REREAD)
    released_meals: list[ReleasedMeal] = Field(
        description="Les repas prévus le jour où une part corrigée devient à jeter, ou après : vidés."
    )
    week_patch: WeekPatch = Field(description="La semaine relue après la correction.")


class CorrectionPreview(Sortie):
    released_meals: list[ReleasedMeal] = Field(
        description="Les repas prévus que la correction viderait : le jour où une part corrigée deviendrait "
        "à jeter, ou après."
    )


class RemovalDone(Sortie):
    dish: DishDetail | None = Field(description=DISH_REREAD)
    released_meals: list[ReleasedMeal] = Field(description="Les repas prévus des parts retirées, vidés.")
    week_patch: WeekPatch = Field(description="La semaine relue après le retrait.")


class GestureCancelled(Sortie):
    dish: DishDetail | None = Field(description=DISH_REREAD)
    restored: list[UUID] = Field(
        description="Les parts revenues à leur état et à leur date d'avant, et à leurs repas prévus "
        "encore libres."
    )
    not_restored: list[UUID] = Field(
        description="Les parts changées depuis le geste, laissées telles quelles."
    )
    lost_meals: list[ReleasedMeal] = Field(
        description="Les repas que le geste avait vidés et qui ont pris autre chose depuis : leur part "
        "revient libre."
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
        "still_notable",
        "cooked_after",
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
