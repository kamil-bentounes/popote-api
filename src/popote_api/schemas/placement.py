"""Les modèles du placement des parts (spec § 5.1 ; plan « Semaine et Frigo », S2) : les repas à remplir.

Le réglage est par personne (critère 56). Ses booléens sont stricts : un `1` ou un `"true"` n'est pas une
réponse à « Je remplis quels repas ? ».
"""

from pydantic import Field, StrictBool

from popote_api.schemas.base import Entree, Sortie


class FillMealsChoice(Entree):
    lunch: StrictBool
    dinner: StrictBool


class PlacementSettingsChoice(Entree):
    fill_meals: FillMealsChoice


class FillMeals(Sortie):
    lunch: bool
    dinner: bool


class PlacementSettings(Sortie):
    fill_meals: FillMeals | None = Field(
        description="Nul tant que la personne n'a pas répondu : le placement remplit alors ses soirs."
    )
