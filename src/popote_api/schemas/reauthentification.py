"""Les modèles de `POST /api/v1/me/reauthentication` : un code reçu par mail ou une clé d'accès."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Entree
from popote_api.schemas.connexion import ConnexionParCle


class ReauthentificationParCode(Entree):
    """La preuve par le code demandé à `POST /me/reauthentication-codes` : la demande et les six chiffres."""

    method: Literal["email_code"] = Field(description="La preuve présentée : le code reçu par mail.")
    code_request_id: UUID = Field(description="L'identifiant rendu par `POST /me/reauthentication-codes`.")
    # Six chiffres ASCII exactement, ni espace ni saut de ligne : `\d` accepterait d'autres chiffres Unicode.
    code: str = Field(
        pattern=r"^[0-9]{6}$",
        description="Le code à six chiffres.",
        json_schema_extra={"format": "password"},
    )


class ReauthentificationParCle(ConnexionParCle):
    """La preuve par une clé d'accès de la personne : la réponse à `POST /me/passkey-challenges`."""


Reauthentification = Annotated[
    ReauthentificationParCode | ReauthentificationParCle, Field(discriminator="method")
]
