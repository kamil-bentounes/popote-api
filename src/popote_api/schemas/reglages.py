"""Ce que rend une écriture de « Réglages » : les cartes de `GET /me/settings` qu'elle a changées."""

from datetime import datetime

from pydantic import Field

from popote_api.schemas.base import Sortie


class SettingsCards(Sortie):
    """Les cartes de `GET /me/settings` qu'une écriture change, et seulement elles (mêmes clés)."""


class SettingsPatch(Sortie):
    """Le morceau de `GET /me/settings` à remplacer après une écriture ; un `409` porte le même."""

    cards: SettingsCards = Field(description="Les cartes changées ; vide si l'écriture n'en change aucune.")
    server_now: datetime = Field(description="L'instant du serveur qui a fait l'écriture.")
