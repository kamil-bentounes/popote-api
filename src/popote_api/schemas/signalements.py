"""Les signalements de bug de la personne et les mots qu'elle y ajoute (R9).

Le texte reçu est une donnée de tiers : nettoyé en base (contrôles, bidi, largeur nulle), puis rendu tel quel,
jamais interprété. L'appareil vient de la session, jamais du corps.
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from popote_api.formats import Instant
from popote_api.schemas.appareils import Navigateur, Systeme
from popote_api.schemas.base import Entree, Sortie

EtatDuSignalement = Literal["received", "seen", "fixed", "closed"]
ReferenceDErreur = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class SignalementDemande(Entree):
    id: UUID = Field(description="Choisi par le client : le rejouer avec le même contenu ne crée rien.")
    text: str = Field(
        min_length=5, max_length=1000, description="Ce qui s'est passé, de 5 à 1000 caractères."
    )
    screen: str = Field(pattern=r"^[a-z0-9_/-]{1,60}$", description="L'écran d'où part le signalement.")
    app_version: str = Field(pattern=r"^[0-9A-Za-z._+-]{1,30}$", description="La version de l'appli.")
    error_refs: list[ReferenceDErreur] = Field(
        default_factory=list,
        max_length=3,
        description="Jusqu'à trois `request_id` d'erreurs récentes, pour retrouver leurs journaux.",
    )


class MotDemande(Entree):
    id: UUID = Field(description="Choisi par le client : le rejouer avec le même texte ne crée rien.")
    text: str = Field(min_length=1, max_length=1000)


class LigneDeSignalement(Sortie):
    id: UUID
    text_start: str | None = Field(description="Les 80 premiers caractères ; nul une fois le texte effacé.")
    state: EtatDuSignalement
    created_at: Instant
    state_at: Instant = Field(description="Le dernier changement d'état.")
    fixed_unseen: bool = Field(description="Réparé, et la personne ne l'a pas encore vu : le point vert.")


class MotDuSignalement(Sortie):
    id: UUID
    author: Literal["person", "owner"] = Field(description="`owner` : la réponse de qui tient Popote.")
    body: str | None = Field(description="Nul une fois le mot effacé.")
    created_at: Instant


class Signalement(Sortie):
    id: UUID
    text: str | None = Field(description="Nul une fois le texte effacé (90 jours après la clôture).")
    screen: str
    app_version: str
    error_refs: list[str]
    device_os: Systeme = Field(description="Copié de la session qui a signalé.")
    device_browser: Navigateur = Field(description="Copié de la session qui a signalé.")
    state: EtatDuSignalement
    created_at: Instant
    state_at: Instant
    messages: list[MotDuSignalement] = Field(description="Les mots, du plus ancien au plus récent.")
    has_image: bool = Field(
        description=(
            "Une image est jointe : `GET /me/bug-reports/{id}/image` la rend. Fausse une fois réparé ou clos."
        )
    )


class CarteDeLAide(Sortie):
    open_reports: int = Field(description="Signalements reçus ou vus, pas encore réparés ni clos.")
    fixed_unseen: int = Field(description="Signalements réparés que la personne n'a pas vus : le point vert.")


class CartesRetouchees(Sortie):
    help: CarteDeLAide


class RetoucheDeLAide(Sortie):
    """Ce qui change sur l'écran Réglages, pour ne pas le recharger."""

    cards: CartesRetouchees


class SignalementEnvoye(Sortie):
    outcome: Literal["done", "already_done"] = Field(
        description="`already_done` : ce signalement existait déjà, rien n'a été créé."
    )
    report: LigneDeSignalement
    patch: RetoucheDeLAide


class MotAjoute(Sortie):
    outcome: Literal["done", "already_done"] = Field(
        description="`already_done` : ce mot existait déjà, rien n'a été ajouté."
    )
    message: MotDuSignalement


class ImageJointe(Sortie):
    outcome: Literal["done", "already_done"] = Field(
        description="`already_done` : ces mêmes octets étaient déjà joints, rien n'a changé."
    )


class SignalementsVus(Sortie):
    patch: RetoucheDeLAide
