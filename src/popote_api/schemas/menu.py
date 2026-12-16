"""Le menu que Popote propose et sa validation (spec Cuisiner § 6.2, K3)."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from popote_api.domain.dish_type import DishType
from popote_api.domain.menu import MAX_SERVINGS, MENU_COUNT
from popote_api.domain.menu_filters import MAX_EXCLUDED_FOODS, MAX_MINUTES
from popote_api.errors import ProblemDetails
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.cooking_sessions import SessionState


class MenuFilterChoice(Entree):
    """Les filtres en vigueur, tels que la dernière proposition les a rendus."""

    exclude_dish_types: list[DishType] = Field(default=[], max_length=len(DishType))
    exclude_foods: list[UUID] = Field(
        default=[], max_length=MAX_EXCLUDED_FOODS, description="Des aliments (`food_id`)."
    )
    want_appliance: str | None = Field(
        default=None,
        pattern="^[a-z_]{1,40}$",
        description="Le code d'un appareil du catalogue : au moins un plat du menu s'en sert.",
    )
    max_minutes: int | None = Field(
        default=None,
        ge=1,
        le=MAX_MINUTES,
        description="Chaque recette proposée est prête dans ce temps, en tout.",
    )


class MenuDemand(Entree):
    mode: Literal["propose", "another", "change", "resize", "complete"] = Field(
        description=(
            "`propose` : le meilleur menu ; `another` : celui qui suit le menu de rang `rank` ; `change` : "
            "le menu `menu_hash` où la recette `card` cède sa place ; `resize` (« moins » et « plus ») : "
            "le menu `menu_hash` où la recette `card` fait `servings` parts, ou s'en va à 0 ; `complete` : "
            "les recettes retenues, complétées jusqu'à la cible (avec `rank`, la complétion qui suit)."
        )
    )
    rank: int | None = Field(
        default=None,
        ge=0,
        lt=MENU_COUNT,
        description="Le rang du menu affiché : avec `another`, ou `complete` pour la complétion suivante.",
    )
    menu_hash: str | None = Field(
        default=None, pattern="^[0-9a-f]{64}$", description="Le menu affiché : avec `change` ou `resize`."
    )
    card: UUID | None = Field(default=None, description="La recette à changer : avec `change` ou `resize`.")
    servings: int | None = Field(
        default=None,
        ge=0,
        le=MAX_SERVINGS,
        description=f"Les nouvelles parts de `card`, de 0 à {MAX_SERVINGS} : avec `resize` seulement.",
    )
    phrase: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)] | None = (
        Field(
            default=None,
            description="Ce que la personne dit du menu (« Pas de soupe ») : avec `propose` seulement.",
        )
    )
    filters: MenuFilterChoice = Field(
        default_factory=MenuFilterChoice,
        description="Les filtres en vigueur, que la proposition précédente a rendus ; aucun par défaut.",
    )

    @model_validator(mode="after")
    def _fields_follow_the_mode(self) -> Self:
        on_a_card = self.mode in {"change", "resize"}
        if self.phrase is not None and self.mode != "propose":
            msg = "`phrase` accompagne `propose`"
            raise ValueError(msg)
        if self.mode == "another" and self.rank is None:
            msg = "`another` demande `rank`"
            raise ValueError(msg)
        if self.mode not in {"another", "complete"} and self.rank is not None:
            msg = "`rank` accompagne `another` ou `complete`"
            raise ValueError(msg)
        if on_a_card != (self.menu_hash is not None) or on_a_card != (self.card is not None):
            msg = "`menu_hash` et `card` accompagnent `change` ou `resize`, et eux seuls"
            raise ValueError(msg)
        if (self.mode == "resize") != (self.servings is not None):
            msg = "`servings` accompagne `resize`, et lui seul"
            raise ValueError(msg)
        return self


class WithStockReason(Sortie):
    """« Avec tes … » : l'aliment du placard qui périme le premier."""

    code: Literal["with_stock"]
    food_id: UUID
    food_name: str


class ProteinReason(Sortie):
    """« N g de protéines par part »."""

    code: Literal["protein"]
    grams: int


class NeverTriedReason(Sortie):
    """« Jamais essayée, N min pour toi » : les gestes de la recette, partagés entre les cuisiniers."""

    code: Literal["never_tried"]
    minutes: int


class LikedReason(Sortie):
    """« Vous avez aimé »."""

    code: Literal["liked"]


class QuickReason(Sortie):
    """« Prête en N min » : son temps en tout, du premier geste à la fin de la dernière étape."""

    code: Literal["quick"]
    minutes: int


class FreezesWellReason(Sortie):
    """« Se congèle bien »."""

    code: Literal["freezes_well"]


MenuReason = Annotated[
    WithStockReason | ProteinReason | NeverTriedReason | LikedReason | QuickReason | FreezesWellReason,
    Field(discriminator="code"),
]


class MenuItem(Sortie):
    recipe_id: UUID
    title: str | None = Field(description="Tel qu'écrit, peut être nul.")
    image_id: UUID | None = Field(description="L'identifiant de la photo du plat ; nul sans photo.")
    servings: int
    reason: MenuReason


class MenuSummary(Sortie):
    servings: int
    minutes_two: int | None = Field(
        description=(
            "Le temps du plan de ce menu, en minutes, avec les cuisiniers et les appareils de la session, "
            "sinon ceux de la dernière, sinon les membres et tout le catalogue ; nul tant que son calcul "
            "n'est pas fini, ou si aucun plan ne tient."
        )
    )
    minutes_job_id: UUID | None = Field(
        description=(
            "Le calcul de `minutes_two`, que `GET …/plan-jobs/{id}` suit jusqu'à `done` ; nul quand la "
            "session a changé pendant la proposition."
        )
    )
    estimate_cents: int | None = Field(
        description=(
            "Ce que le menu ajoute à la liste du foyer, en centimes, aux derniers prix du foyer ; nulle "
            "quand un aliment à acheter n'a pas de prix de moins de 12 mois, ou quand le menu ne fait rien "
            "acheter."
        )
    )


class MenuFilterSet(Sortie):
    exclude_dish_types: list[DishType] = Field(description="Rangés par code.")
    exclude_foods: list[UUID] = Field(description="Rangés.")
    want_appliance: str | None = Field(description="Un code d'appareil : au moins un plat du menu s'en sert.")
    max_minutes: int | None = Field(description="Chaque recette proposée est prête dans ce temps, en tout.")


class ExcludedFood(Sortie):
    food_id: UUID
    name: str


class UnderstoodFilters(Sortie):
    exclude_dish_types: list[DishType] = Field(description="Rangés par code.")
    exclude_foods: list[ExcludedFood] = Field(description="Rangés par `food_id`.")
    want_appliance: str | None
    max_minutes: int | None


class MenuProposal(Sortie):
    menu_hash: str = Field(description="L'empreinte du menu, à rendre pour le valider (« Ça me va »).")
    rank: int | None = Field(
        description=(
            "Le rang du menu dans le classement, de 0 à 9, que « Autre menu » renvoie ; nul quand "
            "« Changer » a remplacé une carte : « Autre menu » repart alors du rang affiché avant."
        )
    )
    menu: list[MenuItem] = Field(description="Rangées par `recipe_id`.")
    summary: MenuSummary
    reduced_to: int | None = Field(
        description=(
            "Les parts du menu quand Popote ne fait pas la cible (« Je m'arrête à 30 ») ; nul sinon, et "
            "toujours après « Changer », « moins » ou « plus » : les parts sont celles qu'a voulues la "
            "personne."
        )
    )
    all_freeze: bool = Field(description="« Tout se congèle » : chaque recette se congèle, sans doute aucun.")
    allergy_notice: Literal["unknown"] | None = Field(
        description="`unknown` : les allergies du foyer ne sont pas connues, et le menu ne les filtre pas."
    )
    filters: MenuFilterSet = Field(
        description="Les filtres en vigueur, à rendre tels quels avec les demandes suivantes (`filters`)."
    )
    understood: UnderstoodFilters | None = Field(
        description=(
            "Ce que `phrase` a ajouté aux filtres, pour le récapitulatif (« Sans soupe : compris. ») ; nul "
            "sans phrase, ou quand elle ne dit aucun filtre : le menu affiché ne change pas."
        )
    )


class MenuConfirmation(Entree):
    key: UUID = Field(description="L'identifiant du geste, créé par l'écran ; le même rejoue la validation.")
    menu_hash: str | None = Field(
        None,
        pattern="^[0-9a-f]{64}$",
        description="L'empreinte du menu proposé ; absente, le menu retenu à la main est validé tel quel.",
    )


class ConfirmedMenu(Sortie):
    id: UUID
    version: int = Field(description='La version de la session, à rendre dans `If-Match: "v<version>"`.')
    state: SessionState = Field(
        description="`shopping` s'il manque un article, `ready` sinon ; rejouée, l'état du moment."
    )


class AssistantLimited(ProblemDetails, Sortie):
    """`limite_assistant` dit quand Popote revient : sa limite est atteinte, la phrase n'est pas lue."""

    back_at: datetime | None = Field(
        None,
        description="Pour `limite_assistant` seulement : quand Popote revient ; nul si on ne le sait pas.",
    )
