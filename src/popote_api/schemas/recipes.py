from typing import Final, Literal, Self, cast, get_args
from uuid import UUID

from pydantic import Field

from popote_api.domain.recipes import nutrition
from popote_api.domain.recipes.durations import StepNature, TimeOrigin
from popote_api.domain.recipes.quantity import LineState
from popote_api.errors import ProblemDetails
from popote_api.schemas.base import Entree, Sortie

Provenance = Literal["catalogue", "added", "invented"]
PROVENANCE = (
    "`catalogue` : du catalogue partagé ; `added` : ajoutée par le foyer ; `invented` : inventée pour "
    "le foyer."
)
# Les codes de `appliance_catalog` : ceux qu'on allume ou qu'on éteint au plan.
Appliance = Literal[
    "four", "plaques", "air_fryer", "micro_ondes", "robot_cuiseur", "autocuiseur", "blender", "batteur"
]
APPLIANCES: Final = frozenset(get_args(Appliance))


def named_appliance(code: str | None) -> Appliance | None:
    """Une recette nomme les appareils du catalogue ; un autre code, venu de l'ancienne appli, reste dans le
    texte de son étape."""
    return cast(Appliance, code) if code in APPLIANCES else None


class RecipeItem(Sortie):
    """Une recette de la liste."""

    id: UUID
    title: str | None
    image_id: UUID | None = Field(description="L'identifiant de la photo du plat ; nul sans photo.")
    active_min: int | None = Field(
        description="Le temps « pour toi » de la fiche, en minutes ; nul si on ne sait pas."
    )
    kcal: int | None = Field(description="Par part ; nul si on ne sait pas.")
    protein_g: float | None = Field(description="Par part, au dixième ; nul si on ne sait pas.")
    freezable: bool | None = Field(description="Nul : on ne sait pas.")
    missing_count: int | None = Field(
        description="Les ingrédients comptés qui manquent au placard, avec le filtre `with_fridge` seulement."
    )
    provenance: Provenance = Field(description=PROVENANCE)


class RecentRecipes(Sortie):
    """« Mes recettes », à l'entrée de Cuisiner (§ 5)."""

    items: list[RecipeItem] = Field(
        description=(
            "Les quatre dernières recettes que le foyer a ajoutées ou cuisinées (session rangée), la "
            "dernière d'abord ; ni une recette « Plus jamais », ni une du catalogue que le foyer a "
            "remplacée par sa copie."
        )
    )


class IngredientFood(Sortie):
    id: UUID
    name: str


class LineFood(IngredientFood):
    everyday_name: str = Field(
        description="Le nom que dit la liste de courses, « Beurre » pour « Beurre à 82% MG, doux » : "
        "la cuisine dit l'aliment ainsi."
    )


WRITTEN_NAME = (
    "Le nom que la ligne écrit, sans quantité, mesure, parenthèses ni apprêt (« Piment doux » pour "
    "« 1 cuil. à café Piment doux ») : la cuisine reconnaît ainsi, dans une étape, une ligne sans aliment."
)


class SheetIngredient(Sortie):
    rank: int
    text: str = Field(description="La ligne telle que la recette l'écrit.")
    name: str = Field(description=WRITTEN_NAME)
    quantity: float | None = Field(description="À l'échelle des parts choisies, au centième.")
    unit: str | None = Field(description="Nulle pour une pièce.")
    state: LineState
    food: LineFood | None = Field(
        description="L'aliment reconnu sûrement ; nul sinon, la ligne à confirmer (`to_confirm`) comprise."
    )


class RecipeStep(Sortie):
    rank: int
    text: str
    nature: StepNature | None = Field(
        description="`hands` : tes gestes ; `watch` : à surveiller ; `alone` : sans toi. Nulle si inconnue."
    )
    minutes: int | None = Field(description="À l'échelle des parts choisies, selon la règle de l'étape.")
    hands_minutes: int | None = Field(
        description="Une étape sans toi : les gestes faits avant son attente (`minutes`), à l'échelle des "
        "parts choisies. Nulle sans gestes."
    )
    time_origin: TimeOrigin | None
    appliance_type: Appliance | None
    temperature_c: int | None
    needs_check: bool = Field(description="Une valeur de l'étape est à vérifier.")
    learned_from: int | None = Field(
        description="Durée apprise par le foyer (`time_origin = learned`) : le nombre de mesures retenues."
    )


class RecipeTimes(Sortie):
    for_you: int | None = Field(
        description="Tes gestes et ce qui est à surveiller, gestes d'une étape sans toi compris, en minutes."
    )
    in_all: int | None = Field(description="Du premier geste à la fin, quand une seule personne cuisine.")


class Amount(Sortie):
    value: float
    low: float
    high: float

    @classmethod
    def of(cls, amount: nutrition.Amount) -> Self:
        return cls(value=float(amount.value), low=float(amount.low), high=float(amount.high))


class ServingValues(Sortie):
    """Par part de la recette telle qu'elle est écrite, avec la fourchette des poids estimés."""

    kcal: Amount
    protein_g: Amount
    fiber_g: Amount
    carb_g: Amount
    fat_g: Amount
    salt_g: Amount
    grams: Amount

    @classmethod
    def of(cls, values: nutrition.ServingValues) -> Self:
        return cls(
            kcal=Amount.of(values.kcal),
            protein_g=Amount.of(values.protein_g),
            fiber_g=Amount.of(values.fiber_g),
            carb_g=Amount.of(values.carb_g),
            fat_g=Amount.of(values.fat_g),
            salt_g=Amount.of(values.salt_g),
            grams=Amount.of(values.grams),
        )


class ValuesUnknown(Sortie):
    reason: LineState | Literal["no_servings"] = Field(
        description="La raison la plus fréquente parmi les lignes qui empêchent le calcul ; `no_servings` : "
        "la recette n'écrit pas ses parts."
    )
    count: int = Field(description="Le nombre de lignes qui ont cette raison.")


PreferenceKind = Literal["like", "never"]


class Preference(Sortie):
    kind: PreferenceKind | None
    version: int = Field(description="0 tant que le foyer n'a rien dit ; l'`If-Match` qui la change.")


class PreferenceChange(Entree):
    kind: PreferenceKind | None = Field(
        description="`like` : « On aime » ; `never` : « Plus jamais », hors de la liste ; `null` : retirer."
    )


class StalePreference(ProblemDetails, Sortie):
    """Le `412` d'une préférence : celle qui est posée est dans `current`, sa version dans l'`ETag`."""

    current: Preference


class RecipeSheet(Sortie):
    """La fiche à l'échelle des parts choisies."""

    id: UUID
    title: str | None
    image_id: UUID | None
    provenance: Provenance = Field(description=PROVENANCE)
    version: int
    servings: int | None = Field(
        description="Les parts choisies ; nulles si la recette n'écrit pas les siennes."
    )
    recipe_servings: int | None = Field(description="Les parts que la recette écrit.")
    servings_origin: Literal["written", "assumed"] | None
    freezable: bool | None
    preference: Preference
    times: RecipeTimes
    ingredients: list[SheetIngredient]
    steps: list[RecipeStep]
    values: ServingValues | None
    values_unknown: ValuesUnknown | None = Field(
        description="Nul avec `values` : rien à peser (aucun ingrédient, ou des assaisonnements seuls)."
    )
