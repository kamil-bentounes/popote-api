"""Les modèles du rattrapage d'un repas (spec § 5.3 ; plan « Semaine et Frigo », W13, S4).

Aucun texte rédigé : des codes, des jours, des nombres, et pour seules chaînes libres le nom d'un plat et le
libellé d'« Autre chose ». Le front compose les phrases (« Tu as mangé les lasagnes mercredi soir ? »).
"""

from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.domain.moment import Repas
from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.plats import FATE_DESCRIPTION, IneligiblePortion, MealOffer, PortionFate
from popote_api.schemas.semaine import SlotDish, WeekPatch


class CatchUpPortion(Sortie):
    portion_id: UUID
    version: int = Field(ge=1)
    to_discard: bool = Field(
        description="À jeter aujourd'hui : mangée ce jour-là, elle se dit encore mangée."
    )
    still_there: bool = Field(
        description="Encore là pour ce repas : vivante, et qu'aucun autre repas prévu ne prend."
    )


class CatchUpCard(Sortie):
    day: date
    meal: Repas
    slot_version: int = Field(ge=0, description="Celle de la case, à renvoyer ; 0 sans case.")
    kind: Literal["planned_portion", "planned_other", "away", "empty"] = Field(
        description="Ce qui était prévu : une part, « autre chose », « pas là », ou rien."
    )
    dish: SlotDish | None = Field(description="Pour `planned_portion`.")
    portion: CatchUpPortion | None = Field(
        description="Pour `planned_portion` : la part d'origine, même partie depuis."
    )
    other_label: str | None = Field(description="Ce qu'on avait écrit pour « autre chose ».")


class CatchUp(Sortie):
    meals: list[CatchUpCard] = Field(
        description="Les repas passés et pas notés des 7 derniers jours, du plus ancien au plus récent ; "
        "sans ceux finis avant l'arrivée de la personne au foyer, les jours marqués « je ne note pas » ni "
        "les cartes passées par « je ne sais plus »."
    )


class CatchUpAnswer(Entree):
    id: UUID = Field(description="Créé par le client : le même `id` renvoyé n'écrit rien de plus.")
    person_id: UUID = Field(description="La personne dont on rattrape le repas : soi, ou un membre du foyer.")
    day: date
    meal: Repas
    slot_version: int = Field(ge=0, description="Celle de la carte lue.")
    answer: Literal["eaten_planned", "nothing", "skip"] = Field(
        description="« Oui, mangé » (le plat prévu), « Rien », « Je ne sais plus ». « Autre chose » se note "
        "par `POST /me/meal-entries` ou `POST /members/{person_id}/meal-entries`."
    )
    part_fate: PortionFate | None = Field(
        None,
        description=f"Pour « Rien » seulement. {FATE_DESCRIPTION} Nul : la part prévue attend sa réponse "
        "(`POST /parts/{portion_id}/fates`).",
    )

    @model_validator(mode="after")
    def _fate_with_nothing(self) -> Self:
        if self.part_fate is not None and self.answer != "nothing":
            raise ValeurRefusee("Le devenir de la part ne se dit qu'avec « Rien ».")
        return self


class CatchUpAnswered(Sortie):
    outcome: Literal["done", "already_done"] = Field(description="`already_done` : le même `id` renvoyé.")
    day_complete: bool = Field(
        description="Les deux repas du jour sont notés : mangé, autre chose ou rien ; jamais après "
        "« je ne sais plus »."
    )
    release_offer: MealOffer | None = Field(
        description="Pour `part_fate: fridge` : le prochain repas vide où poser la part prévue, avant sa "
        "date ; nulle sinon, et pour `already_done`."
    )
    week_patch: WeekPatch


class ProblemeDuRattrapage(ProblemDetails, Sortie):
    """Un `409` porte la semaine relue, à montrer sans relire."""

    week_patch: WeekPatch | None = Field(
        None, description="Pour `semaine_changee`, `repas_note`, `plus_de_part` et `part_non_eligible`."
    )
    dish_id: UUID | None = Field(None, description="Pour `plus_de_part` : le plat qui n'a plus de part.")
    parts: list[IneligiblePortion] | None = Field(
        None, description="Pour `part_non_eligible` : la part prévue, et pourquoi elle refuse `part_fate`."
    )
