"""Les corps de `GET /budget/banks`, de `POST /budget/bank-authorizations` et de son retour (B5, D9, D33).

Liste blanche : seuls ces champs sortent ; rien de ce que rend le prestataire ne passe tel quel.
"""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.domain.banque.annuaire import NOM_MAX
from popote_api.schemas.base import Entree, Sortie

Usage = Literal["joint", "personal"]
# Le `state` fait 80 caractères (`<uuid>.<secret en base64url>`) ; les bornes laissent de la marge sans
# laisser passer un corps démesuré.
STATE_MAX = 256
CODE_MAX = 1024
ERREUR_MAX = 256


class GroupeDeBanques(Sortie):
    name: str


class BanqueProposee(Sortie):
    name: str = Field(description="Le nom à renvoyer dans `aspsp.name`, ou celui du groupe.")
    country: str
    group: GroupeDeBanques | None = Field(description="Le groupe de l'entrée ; `null` pour une banque seule.")
    entities_count: int = Field(
        description=(
            "Plus de 1 : l'entrée est un groupe, ses caisses se lisent avec `?group=<name>`. "
            "1 : l'entrée se choisit telle quelle."
        )
    )


class BanqueChoisie(Entree):
    name: str = Field(min_length=1, max_length=NOM_MAX)
    country: Literal["FR"]


class AccordDemande(Entree):
    id: UUID = Field(description="L'identifiant de la demande, tiré par le client.")
    purpose: Literal["new", "renew", "take_over"] = Field(
        description=(
            "`new` : un accord neuf ; `renew` : renouveler le sien ; "
            "`take_over` : reprendre le joint de l'autre."
        )
    )
    account_use: Usage
    aspsp: BanqueChoisie | None = Field(
        None, description="La banque d'un accord neuf ; absente sinon (c'est celle du consentement remplacé)."
    )
    supersedes: UUID | None = Field(
        None, description="Le consentement renouvelé ou repris ; absent d'un accord neuf."
    )

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        neuf = self.purpose == "new"
        if neuf != (self.aspsp is not None) or neuf == (self.supersedes is not None):
            raise ValueError("Un accord neuf porte `aspsp` et pas `supersedes` ; les autres, l'inverse.")
        return self


class Annonce(Sortie):
    """Ce que l'écran annonce avant l'accord, en codes : le texte est celui du front (D33)."""

    automatic_reads_per_day: int = Field(description="Les lectures planifiées de chaque jour.")
    min_reads_per_day: int = Field(
        description="Les lectures garanties par compte et par jour : 1 pour un perso, qui peut tourner (D7)."
    )
    manual_refresh: bool = Field(description="« Actualiser » lit à la demande, avec la personne.")
    max_unattended_reads_per_24h: int = Field(
        description="Les lectures sans la personne, sur 24 heures glissantes."
    )
    balance: bool = Field(description="Le solde est lu : le joint seulement.")
    consent_days: int = Field(description="La durée de l'accord, en jours.")


class AccordDemarre(Sortie):
    id: UUID
    url: str = Field(description="L'adresse de la banque, en `https`, où envoyer la personne.")
    expires_at: datetime = Field(description="Au-delà, le retour de la banque n'est plus accepté.")
    disclosure: Annonce


class RetourDeBanque(Entree):
    """Les paramètres de l'adresse de retour, recopiés par le front. Secrets : hors de tout `repr`."""

    state: str = Field(
        max_length=STATE_MAX,
        repr=False,
        description="Le `state` rendu par la banque, tel quel. Inconnu, périmé ou mal formé : `404`.",
    )
    code: str | None = Field(
        None, min_length=1, max_length=CODE_MAX, repr=False, description="Le code d'accord, s'il y en a un."
    )
    error: str | None = Field(
        None,
        max_length=ERREUR_MAX,
        description="L'erreur rendue par la banque (`access_denied`…) : l'accord est refusé, code ou non.",
    )


class RetourRendu(Sortie):
    outcome: Literal["received", "refused", "no_accounts"] = Field(
        description=(
            "`received` : les comptes attendent le choix (`choosing_account`) ; `refused` : l'accord a été "
            "refusé ou son code a expiré ; `no_accounts` : aucun compte à proposer (tous déjà branchés)."
        )
    )
