"""L'état du monde Cuisiner (spec § 5, K1) : les sessions ouvertes, la bulle et les minuteurs qui sonnent.
Des codes, aucun texte rédigé : l'écran écrit les phrases."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Sortie

OpenState = Literal["menu", "shopping", "ready", "cooking", "paused", "to_store"]


class Thumbnail(Sortie):
    recipe_id: UUID
    title: str | None = Field(
        description="Le titre que la session a gardé du plat : sans photo, l'écran en montre l'initiale."
    )
    image_id: UUID | None = Field(description="L'identifiant de la photo du plat ; nul sans photo.")


class StepProgress(Sortie):
    done: int = Field(description="Les étapes faites ou passées.")
    total: int = Field(description="Les étapes du plan, sans celles d'une recette retirée.")


class OpenSession(Sortie):
    """Une carte : une session ni rangée, ni arrêtée, ni annulée."""

    id: UUID
    state: OpenState
    recipes: list[Thumbnail] = Field(description="Les recettes retenues, dans l'ordre du menu.")
    target_servings: int
    retained_servings: int = Field(description="La somme des parts retenues.")
    day: date | None = Field(description="Le jour prévu ; nul, la session est pour le jour où elle est née.")
    created_on: date = Field(description="Le jour de Paris où la session est née.")
    created_at: datetime = Field(
        description="L'instant où elle est née : deux sessions nées le même jour s'en distinguent."
    )
    current_step: StepProgress | None = Field(description="L'avancement, en cuisine ou en pause ; nul sinon.")
    ask_still_current: bool = Field(
        description="« Toujours d'actualité ? » : un menu, des courses ou une session prête sans activité "
        "depuis 14 jours."
    )


class RingingBubble(Sortie):
    """« Dring ! » : un minuteur sonne (priorité 1)."""

    situation: Literal["ringing"]
    session_id: UUID


class CookingBubble(Sortie):
    """« On est en cuisine. » (priorité 2)."""

    situation: Literal["cooking"]
    session_id: UUID
    done: int
    total: int


class ToStoreBubble(Sortie):
    """« C'est cuit ! » : des barquettes à ranger (priorité 3)."""

    situation: Literal["to_store"]
    session_id: UUID
    portions: int = Field(description="Les barquettes à ranger.")


class PausedBubble(Sortie):
    """« En pause » (priorité 4)."""

    situation: Literal["paused"]
    session_id: UUID
    since: datetime | None = Field(description="Le début de la pause ; nul s'il n'a pas été noté.")


class ReadyBubble(Sortie):
    """« Tout est là. » (priorité 5)."""

    situation: Literal["ready"]
    session_id: UUID


class ShoppingBubble(Sortie):
    """Des articles à prendre (priorité 6)."""

    situation: Literal["shopping"]
    session_id: UUID
    to_buy: int = Field(description="Les articles à prendre sur la liste du foyer.")


class MenuBubble(Sortie):
    """Un menu à finir (priorité 7)."""

    situation: Literal["menu"]
    session_id: UUID
    servings: int = Field(description="Les parts retenues.")
    target: int = Field(description="Les parts voulues.")


class NothingBubble(Sortie):
    """« On cuisine quoi ? » (priorité 8)."""

    situation: Literal["nothing"]


Bubble = Annotated[
    RingingBubble
    | CookingBubble
    | ToStoreBubble
    | PausedBubble
    | ReadyBubble
    | ShoppingBubble
    | MenuBubble
    | NothingBubble,
    Field(discriminator="situation"),
]


class RingingTimer(Sortie):
    id: UUID
    session_id: UUID
    step_id: str | None = Field(description="L'étape du minuteur ; nul pour un minuteur à la demande.")
    label_code: str | None
    appliance: str | None
    recipe_ids: list[UUID]
    ends_at: datetime


class CookingState(Sortie):
    sessions: list[OpenSession] = Field(
        description="Rangées comme la bulle : par situation, puis par jour prévu, puis par création."
    )
    bubble: Bubble = Field(
        description="La chose à faire, une seule : la première situation dans l'ordre de priorité. Un "
        "minuteur qui sonne passe avant tout ; sinon la bulle parle de la première session."
    )
    ringing: list[RingingTimer] = Field(
        description="Les minuteurs qui tournent et dont l'heure est passée, le premier échu d'abord."
    )
