"""Les corps de `GET /budget/banks`, de `POST /budget/bank-authorizations` et de son retour, et des
consentements du foyer (`/budget/bank-connections`) (B5, D9, D33).

Liste blanche : seuls ces champs sortent ; rien de ce que rend le prestataire ne passe tel quel.
"""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from popote_api.domain.banque.annuaire import NOM_MAX
from popote_api.errors import ProblemDetails
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_etat import PersonneNommee
from popote_api.schemas.budget_lecture import IssueDeLecture

Usage = Literal["joint", "personal"]
But = Literal["new", "renew", "take_over", "change_bank"]
EtatDuConsentement = Literal["choosing_account", "reading", "connected", "unreachable", "expired"]
# Le `state` fait 80 caractères (`<uuid>.<secret en base64url>`) ; les bornes laissent de la marge sans
# laisser passer un corps démesuré.
# La borne de `budget_choisit_les_comptes`.
COMPTES_CHOISIS_MAX = 50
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
    purpose: But = Field(
        description=(
            "`new` : un accord neuf ; `renew` : renouveler le sien ; "
            "`take_over` : reprendre le joint de l'autre ; `change_bank` : remplacer le sien par un accord "
            "chez une autre banque."
        )
    )
    account_use: Usage
    aspsp: BanqueChoisie | None = Field(
        None,
        description=(
            "La banque d'un accord neuf ou d'un changement de banque ; absente sinon (c'est celle du "
            "consentement remplacé)."
        ),
    )
    supersedes: UUID | None = Field(
        None, description="Le consentement renouvelé, repris ou quitté ; absent d'un accord neuf."
    )

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        nomme_sa_banque = self.purpose in ("new", "change_bank")
        remplace = self.purpose != "new"
        if (self.aspsp is not None) != nomme_sa_banque or (self.supersedes is not None) != remplace:
            raise ValueError(
                "Un accord neuf porte `aspsp` ; un changement de banque, `aspsp` et `supersedes` ; "
                "les autres, `supersedes`."
            )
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


class BanqueDeLaDemande(Sortie):
    name: str
    country: str


class RetourRendu(Sortie):
    outcome: Literal["received", "refused", "no_accounts"] = Field(
        description=(
            "`received` : les comptes attendent le choix (`choosing_account`) ; `refused` : l'accord a été "
            "refusé ou son code a expiré ; `no_accounts` : aucun compte à proposer (tous déjà branchés)."
        )
    )
    account_use: Usage = Field(description="Le compte de la demande : celui du foyer ou un perso.")
    purpose: But = Field(
        description="Le geste de la demande, tel que `POST /budget/bank-authorizations` l'a reçu."
    )
    supersedes: UUID | None = Field(
        description="Le consentement renouvelé, repris ou quitté ; nul pour un accord neuf."
    )
    aspsp: BanqueDeLaDemande = Field(
        description=(
            "La banque de la demande, celle où la personne est allée : après un refus, « Réessayer » "
            "y retourne sans redemander la caisse."
        )
    )


class CompteDuConsentement(Sortie):
    id: UUID
    last4: str = Field(description="Les quatre derniers caractères du compte, pour le reconnaître.")
    kind: Literal["CACC", "CASH", "CARD", "LOAN", "SVGS", "OTHR"] = Field(
        description="Le type de compte de la banque ; le joint est un compte courant (`CACC`)."
    )
    chosen: bool = Field(description="Faux : proposé par la banque, en attente du choix de son donneur.")


class ConnexionBancaire(Sortie):
    """Un consentement du foyer. Ni session, ni `uid`, ni identité de compte : rien de la banque n'en sort."""

    id: UUID
    account_use: Usage
    owner: PersonneNommee = Field(description="Qui a donné l'accès à sa banque.")
    can_manage: bool = Field(description="Vrai pour le donneur seul : il choisit, renouvelle, débranche.")
    state: EtatDuConsentement = Field(
        description="`choosing_account` : les comptes attendent leur choix ; `expired` : à renouveler."
    )
    valid_until: datetime | None = Field(description="La fin de l'accord donné à la banque.")
    read_state: IssueDeLecture | None = Field(
        description="L'issue de la dernière lecture de la banque ; nulle si elle n'a jamais été lue."
    )
    version: int = Field(description='À renvoyer dans `If-Match: "v<version>"` pour choisir ou débrancher.')
    accounts: list[CompteDuConsentement] = Field(
        description=(
            "Les comptes choisis ; pour le donneur seul, pendant le choix, ceux que la banque propose "
            "(aucun coché d'avance)."
        )
    )


class ChoixDeComptes(Entree):
    account_ids: list[UUID] = Field(
        min_length=1,
        max_length=COMPTES_CHOISIS_MAX,
        description="Les comptes proposés retenus : un seul pour le joint, un ou plusieurs pour un perso.",
    )
    confirmation: Literal["confirm_joint", "confirm_personal"] = Field(
        description=(
            "La case cochée par la personne : `confirm_joint` pour le joint, `confirm_personal` pour un "
            "perso ; l'autre rend `422 confirmation_requise`."
        )
    )

    @field_validator("account_ids")
    @classmethod
    def _distincts(cls, comptes: list[UUID]) -> list[UUID]:
        if len(set(comptes)) != len(comptes):
            raise ValueError("Un compte ne se choisit qu'une fois.")
        return comptes


class ProblemeConnexionPerimee(ProblemDetails, Sortie):
    """Le `412` d'un consentement : la version courante est dans `current`."""

    current: ConnexionBancaire | None = Field(None, description="Le consentement à jour.")
