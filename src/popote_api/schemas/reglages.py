"""Ce que rend une écriture de « Réglages » : les cartes de `GET /me/settings` qu'elle a changées."""

from datetime import datetime
from typing import Literal

from pydantic import Field
from pydantic.json_schema import SkipJsonSchema

from popote_api.schemas.base import Sortie


class SupplementCard(Sortie):
    name: str


class KitchenCard(Sortie):
    """La carte « Cuisine »."""

    state: Literal["set", "to_set"]
    appliances: list[str] = Field(description="Les codes des appareils que le foyer a, dans l'ordre du code.")
    supplement: SupplementCard | None


class SettingsCards(Sortie):
    """Les cartes de `GET /me/settings` qu'une écriture change, et seulement elles (mêmes clés)."""

    # Une carte que l'écriture ne change pas est absente du JSON, jamais `null`.
    kitchen: KitchenCard | SkipJsonSchema[None] = Field(default=None, exclude_if=lambda card: card is None)


class SettingsPatch(Sortie):
    """Le morceau de `GET /me/settings` à remplacer après une écriture ; un `409` porte le même."""

    cards: SettingsCards = Field(description="Les cartes changées ; vide si l'écriture n'en change aucune.")
    server_now: datetime = Field(description="L'instant du serveur qui a fait l'écriture.")
