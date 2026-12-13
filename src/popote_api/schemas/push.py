"""Les notifications push : ce que le navigateur remet (secrets) et ce que l'API en rend (rien de secret)."""

from datetime import datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, StrictBool, field_validator

from popote_api.errors import ValeurRefusee
from popote_api.push.cles import CleInvalide, decode_auth, decode_p256dh
from popote_api.push.types import Monde, SujetDesEnvois
from popote_api.schemas.appareils import Navigateur, Systeme
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.reglages import SettingsPatch

LONGUEUR_MAX_DE_L_ADRESSE: Final = 2048

Adresse = Annotated[str, Field(min_length=1, max_length=LONGUEUR_MAX_DE_L_ADRESSE, repr=False)]


class ClesDAbonnement(Entree):
    """Les deux clés que `PushSubscription.toJSON()` rend, en base64url sans remplissage."""

    # Même tronquée, une valeur reçue ne doit figurer dans aucune erreur (`str(erreur)` en recopie les bords).
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    p256dh: str = Field(
        min_length=1,
        max_length=120,
        repr=False,
        description="Clé publique P-256 du navigateur : 65 octets, base64url sans remplissage.",
    )
    auth: str = Field(
        min_length=1,
        max_length=60,
        repr=False,
        description="Secret d'authentification : 16 octets, base64url sans remplissage.",
    )

    @field_validator("p256dh")
    @classmethod
    def _p256dh_valide(cls, valeur: str) -> str:
        try:
            decode_p256dh(valeur)
        except CleInvalide as erreur:
            raise ValeurRefusee("La clé publique de l'abonnement n'est pas valide.") from erreur
        return valeur

    @field_validator("auth")
    @classmethod
    def _auth_valide(cls, valeur: str) -> str:
        try:
            decode_auth(valeur)
        except CleInvalide as erreur:
            raise ValeurRefusee("Le secret de l'abonnement n'est pas valide.") from erreur
        return valeur


class AbonnementDemande(Entree):
    """Un abonnement tel que `PushSubscription.toJSON()` le rend ; la route vérifie l'adresse."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    endpoint: Adresse = Field(
        description="Adresse du service de push de l'appareil ; secrète, jamais rendue ni journalisée."
    )
    keys: ClesDAbonnement


class AbonnementCree(Sortie):
    """L'abonnement est enregistré pour la session qui fait la requête. Ni adresse ni clé."""

    id: UUID


class AbonnementPush(Sortie):
    """Un appareil qui reçoit les notifications : ce qu'on reconnaît, jamais l'adresse ni les clés."""

    id: UUID
    browser: Navigateur
    os: Systeme
    created_at: datetime = Field(description="L'inscription de l'appareil aux notifications.")
    current: bool = Field(description="Vrai pour l'appareil de la session qui fait cette requête.")


class ConfigurationPush(Sortie):
    """Ce qu'il faut au navigateur pour s'abonner."""

    enabled: bool = Field(description="Faux : le serveur n'envoie pas (clés absentes ou interrupteur coupé).")
    public_key: str | None = Field(
        description="`applicationServerKey` : la clé publique VAPID en base64url ; `null` sans clés."
    )


class EssaiEnFile(Sortie):
    """L'essai attend son envoi, qui part juste après la réponse."""

    state: Literal["queued"]


class ReglagePush(Sortie):
    """L'interrupteur d'un monde pour la personne : son choix, ou la valeur par défaut du monde."""

    world: Monde
    enabled: bool


class ReglagesPush(Sortie):
    """Un interrupteur par monde, les quatre toujours, dans l'ordre de l'écran ; une liste courte."""

    items: list[ReglagePush]


class ReglageDemande(Entree):
    # Strict : `"false"` ou `0` ne valent pas un booléen, ils sont refusés (`422`).
    enabled: StrictBool = Field(
        description="Faux : aucune notification de ce monde ne part vers la personne."
    )


class ReglagePushPose(ReglagePush):
    """Le réglage posé ; aucune carte de « Réglages » ne montre un sujet, `patch.cards` est vide."""

    patch: SettingsPatch


class SujetDeNotification(Sortie):
    subject: Monde = Field(description="`household` s'affiche « Popote et le foyer ».")
    enabled: bool


class CetAppareil(Sortie):
    """Des faits seulement : l'état affiché se compose dans le navigateur avec `Notification.permission`."""

    subscribed: bool = Field(description="Vrai : la session de cette requête a un abonnement.")
    subscription_id: UUID | None


class AppareilsNotifies(Sortie):
    activated: int = Field(ge=0, description="Les appareils de la personne qui reçoivent, celui-ci compris.")
    this_device: CetAppareil


class HeuresCalmes(Sortie):
    """Fixes : aucune route ne les règle."""

    start: str = Field(serialization_alias="from", examples=["22:00"])
    end: str = Field(serialization_alias="to", examples=["08:00"])
    tz: Literal["Europe/Paris"]
    fixed: Literal[True]


class ReglagesDeNotification(Sortie):
    subjects: list[SujetDeNotification] = Field(
        description="Les quatre sujets, toujours, dans l'ordre de l'écran."
    )
    devices: AppareilsNotifies
    quiet_hours: HeuresCalmes
    kitchen_always: Literal[True] = Field(
        description="La cuisine en session prévient toujours, sans interrupteur."
    )


class EnvoiPush(Sortie):
    sent_at: datetime
    subject: SujetDesEnvois


class EnvoisPush(Sortie):
    """Les envois réussis des trois derniers jours, le plus récent d'abord ; cinquante au plus, sans page."""

    items: list[EnvoiPush]
