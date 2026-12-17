from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from popote_api.infra.comptes import adresse_valide
from popote_api.infra.mails_textes import destinataire_valide, prenom_valide
from popote_api.schemas.base import Entree, Sortie
from popote_api.security.empreintes import email_normalise

StatutDInvitation = Literal["sent", "opened", "accepted", "expired"]
EtatDuMail = Literal["queued", "accepted_by_provider", "failed"]


class InvitationDemandee(Entree):
    """Le prénom et l'adresse de la personne invitée. Les deux sont des données personnelles."""

    first_name: str = Field(
        max_length=200,
        description=(
            "Le prénom de l'invité (30 caractères au plus : lettres, espaces, tirets, apostrophes), "
            "rendu en NFC."
        ),
        repr=False,
    )
    email: str = Field(
        max_length=254,
        description="L'adresse de l'invité ; le lien d'invitation part à cette adresse seulement.",
        repr=False,
    )

    @field_validator("first_name")
    @classmethod
    def _prenom_presentable(cls, texte: str) -> str:
        prenom = prenom_valide(texte)
        if prenom is None:
            raise ValueError(
                "Un prénom : des lettres, espaces, tirets ou apostrophes, 30 caractères au plus."
            )
        return prenom

    @field_validator("email")
    @classmethod
    def _adresse_valide(cls, texte: str) -> str:
        adresse = email_normalise(texte)
        if not adresse_valide(adresse) or not destinataire_valide(adresse):
            raise ValueError("Cette adresse n'est pas valide.")
        return adresse


class EtatDeLEnvoi(Sortie):
    state: EtatDuMail = Field(
        description=(
            "`queued` : l'envoi suit la réponse ; `accepted_by_provider` : le fournisseur a pris le mail "
            "(pas « remis ») ; `failed` : le mail n'est pas parti, le lien de secours reste utilisable."
        )
    )


class InvitationCreee(Sortie):
    """Une invitation qui vient d'être créée. Le jeton du lien n'est dans aucune réponse de création."""

    id: UUID
    first_name: str | None = Field(
        description="Le prénom de l'invité ; `null` dans un rejeu (même `Idempotency-Key`).", repr=False
    )
    email: str | None = Field(
        description="L'adresse de l'invité ; `null` dans un rejeu (même `Idempotency-Key`).", repr=False
    )
    status: StatutDInvitation
    mail: EtatDeLEnvoi
    expires_at: datetime = Field(description="Échéance du lien : sept jours après la création.")


def _prenom_ou_rien(valeur: object) -> object:
    """Un prénom lu en base ne sort que s'il passe encore `prenom_valide` : sinon `null`."""
    return prenom_valide(valeur) if isinstance(valeur, str) else valeur


class InvitationDuFoyer(Sortie):
    """Une invitation du foyer : jamais son jeton, son empreinte ni le nom de qui l'a créée."""

    id: UUID
    first_name: str | None = Field(description="Le prénom saisi par l'hôte, ou `null`.", repr=False)
    email: str | None = Field(
        description="L'adresse de l'invité, seulement tant que l'invitation n'est pas acceptée.", repr=False
    )
    status: StatutDInvitation = Field(
        description=(
            "`sent`, `opened` (l'invité a ouvert le lien), `accepted`, `expired` (échue depuis moins de sept "
            "jours : elle se renvoie)."
        )
    )
    mail: EtatDeLEnvoi | None = Field(description="Le sort du dernier envoi, `null` pour un lien sans mail.")
    created_at: datetime
    expires_at: datetime
    last_sent_at: datetime | None = Field(description="Le dernier envoi demandé (création ou renvoi).")
    resend_count: int = Field(description="Les renvois faits, trois au plus.")
    renewal_requested_at: datetime | None = Field(description="Quand l'invité a demandé un lien neuf.")

    _prenom_lu = field_validator("first_name", mode="before")(_prenom_ou_rien)


class RenvoiDemande(Sortie):
    """Un renvoi pris en compte : le mail suit la réponse."""

    id: UUID
    mail: EtatDeLEnvoi
    expires_at: datetime = Field(description="Nouvelle échéance : sept jours après le renvoi.")


class LienDeSecours(Sortie):
    """Le lien à copier, rendu UNE seule fois ; il remplace celui du mail."""

    link: str | None = Field(
        description="Le lien d'invitation, `null` dans un rejeu (même `Idempotency-Key`).", repr=False
    )
    expires_at: datetime = Field(description="Nouvelle échéance : sept jours après la demande.")


class InspectionDemandee(Entree):
    """Le lien à lire, dans le corps : jamais dans l'adresse de la route (journaux d'accès)."""

    token: str = Field(max_length=256, description="Le jeton du lien.", repr=False)


class InvitationInspectee(Sortie):
    """Ce que voit la personne invitée avant de créer son compte : les prénoms, jamais l'adresse."""

    host_first_name: str | None = Field(description="Le prénom de qui invite, ou `null`.")
    host_color_slot: int | None = Field(
        ge=1, le=6, description="La couleur de qui invite, de 1 à 6 ; `null` sans hôte (compte effacé)."
    )
    invited_first_name: str | None = Field(description="Le prénom saisi par l'hôte, ou `null`.")
    expires_at: datetime = Field(description="Échéance du lien.")
    needs_mail_code: bool = Field(
        description="Vrai quand l'hôte a vu le lien : l'invité devra prouver sa boîte par un code."
    )

    _prenoms_lus = field_validator("host_first_name", "invited_first_name", mode="before")(_prenom_ou_rien)


class CodeDInvitationDemande(Entree):
    """Le lien dont l'invité veut le code : il part à l'adresse DU LIEN, jamais à une adresse du corps."""

    token: str = Field(max_length=256, description="Le jeton du lien.", repr=False)


class CodeDInvitationAccepte(Sortie):
    code_request_id: UUID = Field(description="L'identifiant de la demande : l'acceptation le redemande.")
    expires_in_s: int = Field(description="Les secondes de validité du code.")


class RenouvellementDemande(Entree):
    """Le lien qui ne marche plus : l'hôte est prévenu s'il peut en renvoyer un."""

    token: str = Field(max_length=256, description="Le jeton du lien.", repr=False)


class RenouvellementRecu(Sortie):
    message: str = Field(description="La même phrase pour tout jeton : elle ne dit pas si le lien existe.")


class AcceptationDemandee(Entree):
    """Accepter un lien : ni adresse ni mot de passe, l'adresse est celle du lien."""

    token: str = Field(max_length=256, description="Le jeton du lien.", repr=False)
    first_name: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "Le prénom corrigé par l'invité (30 caractères au plus : lettres, espaces, tirets, "
            "apostrophes) ; "
            "absent, c'est celui de l'invitation."
        ),
        repr=False,
    )
    code_request_id: UUID | None = Field(
        default=None, description="L'identifiant rendu par `POST /invitations/codes`, avec `code`."
    )
    code: str | None = Field(
        default=None,
        pattern=r"^[0-9]{6}$",
        description="Le code à six chiffres reçu à l'adresse de l'invitation, exigé si `needs_mail_code`.",
        json_schema_extra={"format": "password"},
        repr=False,
    )

    @field_validator("first_name")
    @classmethod
    def _prenom_presentable(cls, texte: str | None) -> str | None:
        if texte is None:
            return None
        prenom = prenom_valide(texte)
        if prenom is None:
            raise ValueError(
                "Un prénom : des lettres, espaces, tirets ou apostrophes, 30 caractères au plus."
            )
        return prenom

    @model_validator(mode="after")
    def _le_code_va_avec_sa_demande(self) -> "AcceptationDemandee":
        if (self.code is None) != (self.code_request_id is None):
            raise ValueError("`code` et `code_request_id` vont ensemble.")
        return self
