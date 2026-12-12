"""Les modèles de la feuille d'un repas de la semaine (spec § 5.2 ; plan « Semaine et Frigo », W12, S3).

Aucun texte rédigé : des codes, des nombres, des jours, et pour seule chaîne libre le nom d'un plat. Le front
compose les phrases (« À sortir lundi soir », « encore congelée »).
"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Sortie
from popote_api.schemas.frigo import Urgency
from popote_api.schemas.semaine import SlotDish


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
