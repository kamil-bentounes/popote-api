"""Les modèles de `/me/habits` : les habitudes de la personne, en enregistrer une (plan « Aujourd'hui », P6).

L'unité d'une ligne vient de l'aliment, jamais du client : la route ne borne la quantité qu'à ce que toutes
les unités permettent (un entier de 1 à 200), et `public.enregistre_une_habitude` (0241) la juge selon
l'aliment (un multiple de 5 de 5 à 200 g, ou de 1 à 20 pièces).
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field

from popote_api.errors import ProblemDetails
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.valeurs import sans_controle

LIGNES_MAX: Final = 6
QUANTITE_MAX: Final = 200
PAS_DU_MODE: Final = {"gram": 5, "unit": 1}


class NewHabitItem(Entree):
    food_id: UUID = Field(description="Un aliment du foyer.")
    usual_quantity: int = Field(
        ge=1,
        le=QUANTITE_MAX,
        strict=True,
        description=(
            "En grammes pour un aliment au gramme (un multiple de 5 de 5 à 200), sinon en pièces (de 1 à 20, "
            "5 kg au plus) ; l'unité est celle de l'aliment."
        ),
    )


class NewHabit(Entree):
    id: UUID = Field(description="Créé par le client : le même `id` renvoyé n'enregistre rien de plus.")
    name: Annotated[str, BeforeValidator(sans_controle)] = Field(
        min_length=1,
        max_length=80,
        description=(
            "1 à 80 caractères une fois retirés les caractères de contrôle et les espaces du bord ; gardé "
            "tel quel, comme une donnée. Unique pour la personne, sans compter la casse, les accents ni les "
            "espaces."
        ),
    )
    items: list[NewHabitItem] = Field(
        min_length=1,
        max_length=LIGNES_MAX,
        description=f"De 1 à {LIGNES_MAX} lignes, dans l'ordre ; 10 000 kcal au plus en tout.",
    )


class HabitItem(Sortie):
    """Une ligne, telle que l'aliment était à l'enregistrement ; `available` : l'aliment l'est encore."""

    food_id: UUID | None = Field(description="`null` une fois l'aliment retiré.")
    name: str
    unit: str = Field(description="`g`, ou l'unité de l'aliment (`pot`).")
    step: Literal[1, 5] = Field(description="Le pas de la quantité : 5 g, ou une pièce.")
    usual_quantity: int
    available: bool = Field(
        description="Faux quand l'aliment est retiré ou qu'il a changé d'unité ou de poids depuis."
    )


class Habit(Sortie):
    id: UUID
    name: str
    items: list[HabitItem]
    last_used_at: datetime | None = Field(description="La dernière fois qu'un repas l'a reprise.")


def habitude_de_la_ligne(ligne: Mapping[str, Any]) -> Habit:
    """Une ligne de la lecture de `api/habitudes.py` : l'habitude et ses lignes en `jsonb`."""
    return Habit.model_validate(
        {
            "id": ligne["id"],
            "name": ligne["name"],
            "items": [
                {
                    "food_id": item["food_id"],
                    "name": item["name"],
                    "unit": "g" if item["mode"] == "gram" else item["unit_label"],
                    "step": PAS_DU_MODE[item["mode"]],
                    "usual_quantity": item["usual_quantity"],
                    "available": item["available"],
                }
                for item in ligne["items"]
            ],
            "last_used_at": ligne["last_used_at"],
        }
    )


class HabitTaken(ProblemDetails, Sortie):
    """`habitude_existe` rend l'habitude qui porte déjà ce nom : la reprendre, ou changer de nom."""

    habit: Habit | None = Field(None, description="Présent pour `habitude_existe` seulement.")
