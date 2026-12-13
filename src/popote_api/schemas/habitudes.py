"""Les modèles de `/me/habits` : les habitudes de la personne, en enregistrer une, la doser (plan
« Aujourd'hui », P6), la corriger et la supprimer (plan « Foyer et réglages », G10b).

L'unité d'une ligne vient de l'aliment, jamais du client : la route ne borne la quantité qu'à ce que toutes
les unités permettent (un entier de 1 à 200), et la base la juge selon l'aliment (un multiple de 5 de 5 à
200 g, ou de 1 à 20 pièces) : `public.enregistre_une_habitude` (0241) comme `public.corrige_une_habitude`
(0304).
"""

from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field, field_validator

from popote_api.domain.dosage import ModeDeDosage, ModeDeLigne
from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.aujourdhui import Gauge
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.valeurs import sans_controle

LIGNES_MAX: Final = 6
QUANTITE_MAX: Final = 200
PAS_DU_MODE: Final[dict[ModeDeLigne, Literal[1, 5]]] = {"gram": 5, "unit": 1}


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


NomDHabitude = Annotated[str, BeforeValidator(sans_controle), Field(min_length=1, max_length=80)]
DESCRIPTION_DU_NOM: Final = (
    "1 à 80 caractères une fois retirés les caractères de contrôle et les espaces du bord ; gardé tel quel, "
    "comme une donnée. Unique pour la personne, sans compter la casse, les accents ni les espaces."
)
LignesDHabitude = Annotated[list[NewHabitItem], Field(min_length=1, max_length=LIGNES_MAX)]
DESCRIPTION_DES_LIGNES: Final = f"De 1 à {LIGNES_MAX} lignes, dans l'ordre ; 10 000 kcal au plus en tout."


class NewHabit(Entree):
    id: UUID = Field(description="Créé par le client : le même `id` renvoyé n'enregistre rien de plus.")
    name: NomDHabitude = Field(description=DESCRIPTION_DU_NOM)
    items: LignesDHabitude = Field(description=DESCRIPTION_DES_LIGNES)


class HabitChange(Entree):
    """Le corps d'un `PATCH /me/habits/{habit_id}` (RFC 7396) : une clé absente ne change rien ; rien ne
    s'efface."""

    name: NomDHabitude | None = Field(None, description=DESCRIPTION_DU_NOM)
    items: LignesDHabitude | None = Field(
        None,
        description=(
            f"{DESCRIPTION_DES_LIGNES} Remplacent toutes celles d'avant, recopiées de l'aliment tel "
            "qu'il est."
        ),
    )

    @field_validator("name", "items")
    @classmethod
    def _ne_s_efface_pas(cls, valeur: object) -> object:
        # Appelé seulement pour un champ envoyé : `null` y est explicite.
        if valeur is None:
            raise ValeurRefusee("Cette valeur ne s'efface pas.")
        return valeur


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
    version: int = Field(
        description=(
            'À renvoyer dans `If-Match: "v<version>"` pour la corriger ou la supprimer ; un repas qui la '
            "reprend ne la change pas."
        )
    )


def unite_de_la_ligne(mode: ModeDeLigne, unit_label: str) -> str:
    """`g` au gramme, quelle que soit la façon dont l'aliment l'écrivait ; sinon son unité."""
    return "g" if mode == "gram" else unit_label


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
                    "unit": unite_de_la_ligne(item["mode"], item["unit_label"]),
                    "step": PAS_DU_MODE[item["mode"]],
                    "usual_quantity": item["usual_quantity"],
                    "available": item["available"],
                }
                for item in ligne["items"]
            ],
            "last_used_at": ligne["last_used_at"],
            "version": ligne["version"],
        }
    )


class HabitTaken(ProblemDetails, Sortie):
    """`habitude_existe` rend l'habitude qui porte déjà ce nom : la reprendre, ou changer de nom."""

    habit: Habit | None = Field(None, description="Présent pour `habitude_existe` seulement.")


class HabitOutdated(ProblemDetails, Sortie):
    """Le `412` d'une habitude : la version courante est dans `current`."""

    current: Habit | None = Field(None, description="L'habitude à jour.")


class DosedItem(Sortie):
    food_id: UUID
    name: str = Field(description="Le nom de la ligne à l'enregistrement.")
    unit: str = Field(description="`g`, ou l'unité de l'aliment (`pot`).")
    step: Literal[1, 5] = Field(description="Le pas de la quantité : 5 g, ou une pièce.")
    usual_quantity: int
    quantity: int = Field(description="Entre un pas et la quantité habituelle.")
    kcal: int = Field(description="Arrondies par ligne : ce que la journée additionnera.")
    protein_g: float = Field(description="En grammes, au dixième, arrondis par ligne.")


class DosageTotals(Sortie):
    kcal: int
    protein_g: float = Field(description="La somme des lignes arrondies, en grammes.")


class DayAfter(Sortie):
    energy: Gauge = Field(description="En kcal.")
    protein: Gauge = Field(description="En grammes.")


class RemainingBefore(Sortie):
    energy: int = Field(description="En kcal ; négatif une fois l'objectif dépassé.")
    protein: int = Field(description="En grammes ; négatif une fois l'objectif dépassé.")


class HabitDosage(Sortie):
    day: date = Field(description="Le jour de Paris, celui du serveur, dont les repas comptent.")
    mode: ModeDeDosage = Field(
        description=(
            "`usual` : les quantités habituelles (sans objectifs, sans reste, ou quand l'habitude tient) ; "
            "`adjusted` : au moins une ligne baisse ; `minimum` : un pas par ligne dépasse déjà le reste."
        )
    )
    fits: bool = Field(description="Faux quand le total dépasse le reste : rien n'est interdit.")
    items: list[DosedItem] = Field(min_length=1, max_length=LIGNES_MAX)
    totals: DosageTotals
    day_after: DayAfter = Field(
        description=(
            "La journée avec ce dosage, arrondie une fois depuis les sommes exactes, comme `/me/today`."
        )
    )
    remaining_before: RemainingBefore | None = Field(
        description=(
            "Les objectifs moins la journée, avant ce dosage ; nul tant que les objectifs ne sont pas réglés."
        )
    )


class PopoteResting(ProblemDetails, Sortie):
    """`popote_au_repos` dit quand Popote revient : sans elle, ni dosage proposé ni phrase lue."""

    back_at: datetime | None = Field(
        None,
        description="Pour `popote_au_repos` seulement : quand Popote revient ; nul si on ne le sait pas.",
    )
