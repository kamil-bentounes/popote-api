"""`/api/v1/assistant` : le réglage de modèle du foyer et les services où ses données peuvent partir (plan
socle 0.5 IA, § 11 et § 13). Tout ce qui est dit d'un fournisseur vient de `llm-config.yaml`."""

from typing import Literal

from pydantic import Field

from popote_api.formats import Montant
from popote_api.ia.llm_config import PresetName
from popote_api.schemas.base import Entree, Sortie

LINK_DESCRIPTION = "Le maillon, `palier/modèle` (`gemini_payant/gemini-4-hydrogen`)."


class ModelOption(Sortie):
    id: str = Field(description=LINK_DESCRIPTION)
    label: str = Field(description="Le fournisseur et le modèle, à montrer tels quels.")
    where: str = Field(description="Où il tourne (« États-Unis », « n'importe quel pays »).")
    kept: str = Field(description="Ce que le fournisseur garde des données, ou en fait.")
    cost_hint_month: Montant | None = Field(
        description="Un mois d'usage fort de la tâche servi par ce modèle, au centime supérieur ; absent "
        "quand la tâche n'a pas d'estimation."
    )
    free_per_day: int | None = Field(
        description="Gratuit jusqu'à ce nombre d'appels par jour ; absent sinon."
    )
    level: Literal["normal", "reduced"] = Field(
        description="`reduced` : le mode réduit (des réponses plus courtes, sans les outils)."
    )


class TaskSetting(Sortie):
    task: str
    preset: PresetName = Field(description="Le préréglage du foyer.")
    first: str | None = Field(
        description="Le modèle passé en tête : le choix du foyer, sinon celui du préréglage ; absent quand "
        "la tâche suit l'ordre de sa chaîne. La chaîne de repli ne change pas."
    )
    options: list[ModelOption] = Field(
        description="Les modèles que la tâche peut mettre en tête : admis par son évaluation, appelés sans "
        "attendre, d'un fournisseur ouvert ; une tâche d'exactitude n'a pas le mode réduit."
    )


class PresetOffer(Sortie):
    id: PresetName
    cost_hint_month: Montant = Field(description="Un mois d'usage fort du foyer sous ce préréglage.")
    available: bool = Field(
        description="Faux quand son coût dépasse le plafond d'un foyer que fixe l'instance : il ne se "
        "choisit pas."
    )


class ModelSettings(Sortie):
    """Le réglage de modèle du foyer : son préréglage, ceux qu'il peut choisir, et tâche par tâche le modèle
    en tête. Seules les tâches qui ont au moins un modèle à proposer sont listées."""

    preset: PresetName
    presets: list[PresetOffer]
    tasks: list[TaskSetting]


class ChosenFirst(Entree):
    first: str | None = Field(
        max_length=160,
        description=f"{LINK_DESCRIPTION} `null` : la tâche reprend le modèle de son préréglage.",
    )


class ChosenPreset(Entree):
    preset: PresetName


class DataService(Sortie):
    name: str
    location: str = Field(description="Où il tourne.")
    kept: str = Field(description="Ce qu'il garde des données, ou en fait.")
    may_train: bool = Field(description="Vrai quand il peut s'en servir pour entraîner ses modèles.")
    human_review: bool = Field(description="Vrai quand une personne peut les relire.")
    used_for: list[str] = Field(description="Les tâches de l'assistant qui peuvent lui envoyer des données.")


class DataServices(Sortie):
    services: list[DataService]
