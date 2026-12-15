"""Les faits que l'assistant retient (plan 0.5 IA, I11) : des catégories et des objets fermés, jamais un
texte.

Les listes sont celles de `private.ia_fait_admis` (0324) : en ajouter une valeur est une migration, puis une
ligne ici. Un goût porte un aliment de la table de référence (`public.food`), jamais le nom qu'un modèle a
écrit. Le libellé qu'on lit (« N'aime pas : champignon de Paris ») est composé ici, à la lecture.
"""

from collections.abc import Mapping
from typing import Final, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict

Scope = Literal["moi", "foyer"]
FoodCategory = Literal["aime", "n_aime_pas", "evite_par_gout"]
ValueCategory = Literal["habitude_de_repas", "materiel", "rythme"]
Category = FoodCategory | ValueCategory
MealHabit = Literal[
    "saute_le_petit_dejeuner",
    "petit_dejeuner_sucre",
    "petit_dejeuner_sale",
    "dejeuner_hors_de_la_maison",
    "diner_leger",
    "gouter",
]
Equipment = Literal[
    "four",
    "micro_ondes",
    "plaques",
    "robot_cuiseur",
    "friteuse_sans_huile",
    "mixeur",
    "cuiseur_vapeur",
    "autocuiseur",
    "barbecue",
]
Rhythm = Literal[
    "cuisine_chaque_soir", "cuisine_le_week_end", "cuisine_en_avance", "repas_rapides_en_semaine"
]
Value = MealHabit | Equipment | Rhythm
# Un appareil ne se propose plus : il se règle dans « Mes appareils » (plan Foyer, critère 15). Les faits
# `materiel` déjà retenus se lisent et s'oublient encore, jusqu'à la migration qui les retirera.
ProposableCategory = FoodCategory | Literal["habitude_de_repas", "rythme"]
ProposableValue = MealHabit | Rhythm

# Le plafond de `private.ia_fait_plafond` (0324), par portée : au-delà, la base refuse d'écrire.
MAX_FACTS: Final = 60
FOOD_CATEGORIES: Final[frozenset[str]] = frozenset(get_args(FoodCategory))
# Les deux catégories d'évitement : la garde de santé passe avant de les proposer (`outils/sante.py`).
AVOIDANCE: Final[frozenset[str]] = frozenset({"n_aime_pas", "evite_par_gout"})
VALUES: Final[Mapping[str, frozenset[str]]] = {
    "habitude_de_repas": frozenset(get_args(MealHabit)),
    "materiel": frozenset(get_args(Equipment)),
    "rythme": frozenset(get_args(Rhythm)),
}

CATEGORY_LABELS: Final[Mapping[str, str]] = {
    "aime": "Aime",
    "n_aime_pas": "N'aime pas",
    "evite_par_gout": "Évite par goût",
    "habitude_de_repas": "Habitude",
    "materiel": "Matériel",
    "rythme": "Rythme",
}
VALUE_LABELS: Final[Mapping[str, str]] = {
    "saute_le_petit_dejeuner": "saute le petit-déjeuner",
    "petit_dejeuner_sucre": "petit-déjeuner sucré",
    "petit_dejeuner_sale": "petit-déjeuner salé",
    "dejeuner_hors_de_la_maison": "déjeune hors de la maison",
    "diner_leger": "dîner léger",
    "gouter": "goûter",
    "four": "four",
    "micro_ondes": "micro-ondes",
    "plaques": "plaques de cuisson",
    "robot_cuiseur": "robot cuiseur",
    "friteuse_sans_huile": "friteuse sans huile",
    "mixeur": "mixeur",
    "cuiseur_vapeur": "cuiseur vapeur",
    "autocuiseur": "autocuiseur",
    "barbecue": "barbecue",
    "cuisine_chaque_soir": "cuisine chaque soir",
    "cuisine_le_week_end": "cuisine le week-end",
    "cuisine_en_avance": "cuisine en avance",
    "repas_rapides_en_semaine": "repas rapides en semaine",
}
SCOPE_LABELS: Final[Mapping[str, str]] = {"moi": "pour toi", "foyer": "pour le foyer"}


def label(category: str, object_name: str) -> str:
    """`object_name` : le nom de l'aliment de référence, ou la valeur fermée."""
    if category in FOOD_CATEGORIES:
        return f"{CATEGORY_LABELS[category]} : {_everyday(object_name)}"
    return f"{CATEGORY_LABELS[category]} : {VALUE_LABELS.get(object_name, object_name)}"


def _everyday(food_name: str) -> str:
    """« Courgette, pulpe et peau, crue » se dit « courgette » : un goût ne tient ni à la préparation ni à
    la cuisson que la table de référence précise après la première virgule. Un sigle garde ses capitales."""
    name = food_name.split(",", 1)[0].strip() or food_name
    return name if name[1:2].isupper() else name[:1].lower() + name[1:]


class FactObject(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    food_id: UUID | None = None
    valeur: Value | None = None


class FactContent(BaseModel):
    """La charge d'un bloc `fait`, que `private.ia_enregistre_le_fait` relit : ses quatre clés, rien d'autre.
    `garde_sante` n'est écrit que pour une catégorie d'évitement, par le serveur qui a passé la garde."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    categorie: Category
    portee: Scope
    objet: FactObject
    garde_sante: Literal[False] | None = None


class ProposedFact(BaseModel):
    """Ce que `proposer_fait` rend au nœud : la charge, et le libellé qui la dit à la personne. `food_name` :
    le nom de l'aliment de référence, que la garde de santé lit aussi."""

    model_config = ConfigDict(frozen=True)

    content: FactContent
    label: str
    food_name: str | None
