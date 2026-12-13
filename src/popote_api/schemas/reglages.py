"""Le correctif des réglages (`SettingsPatch`) : ce qu'une écriture change à l'écran des réglages.

Ses cartes portent les mêmes clés que l'état des réglages (R1), seulement celles que la route change :
l'écran se met à jour sans relire l'état. Un `409` porte le même objet dans `extensions.settings`.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import Field

from popote_api.schemas.base import Sortie


class PendingGoals(Sortie):
    effective_from: date = Field(description="Le jour de Paris où le changement prendra effet.")


class GoalsCard(Sortie):
    """Les dernières valeurs enregistrées, celles en attente comprises : la carte dit « dès demain »."""

    state: Literal["set", "to_set"] = Field(description="`to_set` tant qu'aucun objectif n'est enregistré.")
    energy_kcal: int | None = Field(description="En kcal par jour ; nul en `to_set`.")
    protein_g: int | None = Field(description="En grammes par jour ; nul en `to_set`.")
    pending: PendingGoals | None = Field(description="Le changement encore à venir ; nul sinon.")


class HouseholdCard(Sortie):
    state: Literal["two", "alone"] = Field(description="`alone` tant qu'une place du foyer est libre.")


def _unchanged(card: Sortie | None) -> bool:
    return card is None


class SettingsCards(Sortie):
    """Les cartes de `GET /me/settings` qu'une écriture change, et seulement elles (mêmes clés).

    Une carte que la route ne change pas est absente, pas nulle : le front remplace les clés reçues.
    """

    goals: GoalsCard | None = Field(
        default=None, exclude_if=_unchanged, description="Absente si la route ne change pas les objectifs."
    )
    household: HouseholdCard | None = Field(
        default=None, exclude_if=_unchanged, description="Absente si la route ne change pas le foyer."
    )


class SettingsPatch(Sortie):
    """Le morceau de `GET /me/settings` à remplacer après une écriture ; un `409` porte le même."""

    cards: SettingsCards = Field(description="Les cartes changées ; vides si l'écriture n'en change aucune.")
    server_now: datetime = Field(description="L'instant du serveur qui a fait l'écriture.")
