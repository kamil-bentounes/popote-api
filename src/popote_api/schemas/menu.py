"""Le menu que Popote propose et sa validation (spec Cuisiner § 6.2, K3)."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.domain.menu import MENU_COUNT
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.cooking_sessions import SessionState


class MenuDemand(Entree):
    mode: Literal["propose", "another", "change", "complete"] = Field(
        description=(
            "`propose` : le meilleur menu ; `another` : celui qui suit le menu de rang `rank` ; `change` : "
            "le menu `menu_hash` où la recette `card` cède sa place ; `complete` : les recettes retenues, "
            "complétées jusqu'à la cible (avec `rank`, la complétion qui suit)."
        )
    )
    rank: int | None = Field(
        default=None,
        ge=0,
        lt=MENU_COUNT,
        description="Le rang du menu affiché : avec `another`, ou `complete` pour la complétion suivante.",
    )
    menu_hash: str | None = Field(
        default=None, pattern="^[0-9a-f]{64}$", description="Le menu affiché : avec `change` seulement."
    )
    card: UUID | None = Field(default=None, description="La recette à changer : avec `change` seulement.")

    @model_validator(mode="after")
    def _fields_follow_the_mode(self) -> Self:
        changing = self.mode == "change"
        if self.mode == "another" and self.rank is None:
            msg = "`another` demande `rank`"
            raise ValueError(msg)
        if self.mode in {"propose", "change"} and self.rank is not None:
            msg = "`rank` accompagne `another` ou `complete`"
            raise ValueError(msg)
        if changing != (self.menu_hash is not None) or changing != (self.card is not None):
            msg = "`menu_hash` et `card` accompagnent `change`, et lui seul"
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
    """« Prête en N min »."""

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
        description="L'estimation de ce qu'il faut acheter ; nulle quand un prix manque."
    )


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
        description="Les parts du menu quand la cible ne se fait pas (« Je m'arrête à 30 ») ; nul sinon."
    )
    all_freeze: bool = Field(description="« Tout se congèle » : chaque recette se congèle, sans doute aucun.")
    allergy_notice: Literal["unknown"] | None = Field(
        description="`unknown` : les allergies du foyer ne sont pas connues, et le menu ne les filtre pas."
    )


class MenuConfirmation(Entree):
    key: UUID = Field(description="L'identifiant du geste, créé par l'écran ; le même rejoue la validation.")
    menu_hash: str = Field(pattern="^[0-9a-f]{64}$", description="L'empreinte du menu proposé.")


class ConfirmedMenu(Sortie):
    id: UUID
    version: int = Field(description='La version de la session, à rendre dans `If-Match: "v<version>"`.')
    state: SessionState = Field(
        description="`shopping` s'il manque un article, `ready` sinon ; rejouée, l'état du moment."
    )
