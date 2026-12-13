"""L'état des réglages (`SettingsState`, R1) et son correctif (`SettingsPatch`).

L'état dit les six cartes de l'écran ; une carte nulle n'y a pas lieu d'être (sans foyer). Le correctif porte
les mêmes clés, seulement celles que la route change : l'écran se met à jour sans relire l'état. Un `409`
porte le même objet dans `extensions.settings`.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import Field
from pydantic.json_schema import SkipJsonSchema

from popote_api.schemas.base import Sortie


class PendingGoals(Sortie):
    effective_from: date = Field(description="Le jour de Paris où le changement prendra effet.")


class GoalsCard(Sortie):
    """Les dernières valeurs enregistrées, celles en attente comprises : la carte dit « dès demain »."""

    state: Literal["set", "to_set"] = Field(description="`to_set` tant qu'aucun objectif n'est enregistré.")
    energy_kcal: int | None = Field(description="En kcal par jour ; nul en `to_set`.")
    protein_g: int | None = Field(description="En grammes par jour ; nul en `to_set`.")
    pending: PendingGoals | None = Field(description="Le changement encore à venir ; nul sinon.")


class SupplementCard(Sortie):
    name: str = Field(description="Le nom du produit choisi comme complément.")


class KitchenCard(Sortie):
    """La carte « Cuisine »."""

    state: Literal["set", "to_set"] = Field(description="`to_set` tant que la cuisine n'a jamais été réglée.")
    appliances: list[str] = Field(description="Les codes des appareils du foyer, dans l'ordre du code.")
    supplement: SupplementCard | None = Field(description="Le complément du foyer ; nul sans complément.")


class HouseholdCard(Sortie):
    state: Literal["two", "alone"] = Field(description="`alone` tant qu'une place du foyer est libre.")


class NotificationsCard(Sortie):
    state: Literal["this_device", "other_device", "off"] = Field(
        description="`this_device` si l'appareil de la session reçoit, `other_device` si un autre seulement."
    )
    devices_activated: int = Field(ge=0, description="Les appareils de la personne qui reçoivent.")


class PopoteCard(Sortie):
    state: Literal["ok", "warn", "full"] = Field(
        description=(
            "`full` quand Popote ne répond plus ; sinon `warn` sous le seuil jaune de l'instance "
            "(`warn_threshold` de `GET /me/popote-usage` ; jamais sans seuil), `ok`."
        )
    )
    remaining_pct: int = Field(ge=0, le=100, description="Ce qui reste, le plus bas des deux fenêtres.")
    blocking: Literal["day", "month", "global", "off"] | None = Field(
        description=(
            "Ce qui fait taire Popote : une limite (`day`, `month`, `global`) ou l'assistant coupé (`off`) ; "
            "nul quand rien ne bloque ou que la cause ne se nomme pas (solde, panne)."
        )
    )


class HelpCard(Sortie):
    open_reports: int = Field(
        ge=0, description="Les signalements reçus ou vus, pas encore réparés ni fermés."
    )
    fixed_unseen: int = Field(
        ge=0, description="Les signalements réparés que la personne n'a pas encore vus."
    )


CardName = Literal["goals", "notifications", "kitchen", "household", "popote", "help"]


def _unchanged(card: Sortie | None) -> bool:
    return card is None


class SettingsCards(Sortie):
    """Les cartes de `GET /me/settings` qu'une écriture change, et seulement elles (mêmes clés)."""

    # Une carte que l'écriture ne change pas est absente du JSON, jamais `null`.
    goals: GoalsCard | SkipJsonSchema[None] = Field(default=None, exclude_if=_unchanged)
    kitchen: KitchenCard | SkipJsonSchema[None] = Field(default=None, exclude_if=_unchanged)
    household: HouseholdCard | SkipJsonSchema[None] = Field(default=None, exclude_if=_unchanged)


class SettingsPatch(Sortie):
    """Le morceau de `GET /me/settings` à remplacer après une écriture ; un `409` porte le même."""

    cards: SettingsCards = Field(description="Les cartes changées ; vides si l'écriture n'en change aucune.")
    server_now: datetime = Field(description="L'instant du serveur qui a fait l'écriture.")


class SettingsPerson(Sortie):
    first_name: str | None = Field(description="Le prénom ; nul sans profil (après un départ du foyer).")
    color_slot: int | None = Field(ge=1, le=6, description="La couleur de la personne ; nulle sans profil.")


class SettingsMember(Sortie):
    first_name: str | None = Field(description="Le prénom du membre ; nul s'il n'en a pas donné.")
    color_slot: int = Field(ge=1, le=6, description="Sa couleur dans le foyer.")
    is_me: bool = Field(description="Vrai pour la personne de la session.")


class SettingsHousehold(Sortie):
    members: list[SettingsMember] = Field(description="Le responsable d'abord, puis par ancienneté.")
    custom_name: str | None = Field(description="Le nom choisi ; nul tant qu'aucun n'est choisi.")
    seats_free: int = Field(ge=0, description="Les places encore libres du foyer.")


class SettingsStateCards(Sortie):
    """Les six cartes, toujours présentes ; nulle, une carte n'a pas lieu d'être."""

    goals: GoalsCard | None = Field(description="Nulle sans foyer.")
    notifications: NotificationsCard = Field(description="Avec ou sans foyer.")
    kitchen: KitchenCard | None = Field(description="Nulle sans foyer.")
    household: HouseholdCard | None = Field(description="Nulle sans foyer.")
    popote: PopoteCard | None = Field(
        description="Nulle sans foyer, ou quand le compte de Popote ne se lit pas (un plafond manquant)."
    )
    help: HelpCard = Field(description="Avec ou sans foyer.")


class SettingsDots(Sortie):
    to_set: list[CardName] = Field(description="Les cartes « À régler » (point jaune).")
    green: list[CardName] = Field(description="Les cartes au point vert : un bug réparé pas encore vu.")


class SettingsState(Sortie):
    """L'écran des réglages, sans heure : l'`ETag` ne change qu'avec lui (l'heure est l'en-tête `Date`)."""

    person: SettingsPerson
    household: SettingsHousehold | None = Field(description="Nul sans foyer.")
    cards: SettingsStateCards
    dots: SettingsDots
