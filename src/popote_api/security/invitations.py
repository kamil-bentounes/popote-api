"""L'envoi du mail d'invitation (0.4bis S12 ; spec § 4, § 3.6).

Le mail part APRÈS la réponse et la validation de la transaction de la route : une transaction annulée
n'envoie rien, et un envoi trop long ne tient aucune connexion du pool.

Le sort de l'envoi s'écrit ensuite dans une transaction courte (`note_l_envoi`) : `accepted_by_provider`
(le fournisseur a pris le mail, ce qui n'est pas « remis ») ou `failed`. Un processus qui meurt avant cette
note laisse `queued`, que la liste lit `failed` après cinq minutes. Le lien de secours reste utilisable.

Ni l'adresse, ni les prénoms, ni le lien n'entrent dans un `repr` ou un journal : seul le type d'une erreur.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from starlette.datastructures import State

from popote_api.config import Settings
from popote_api.errors import Probleme
from popote_api.infra.mails import MessageInvitation, TypeDeMail, envoie_sans_remonter
from popote_api.security.limites_base import prendre_un_envoi

journal = logging.getLogger(__name__)

ACCEPTE: str = "accepted_by_provider"
ECHOUE: str = "failed"


@dataclass(frozen=True, slots=True)
class CourrierDInvitation:
    """Ce qu'il faut envoyer, et à quelle ligne noter le sort de l'envoi."""

    invitation: UUID
    hote: UUID = field(repr=False)
    adresse: str = field(repr=False)
    prenom_invite: str = field(repr=False)
    prenom_hote: str = field(repr=False)
    lien: str = field(repr=False)
    expire_le: datetime = field(repr=False)


def lien_d_invitation(reglages: Settings, jeton: str) -> str:
    """`<origine du front>/invitation#<jeton>` ; sans origine publique réglée : `503`.

    À appeler AVANT la base : refuser après aurait déjà compté le quota, brûlé un renvoi ou remplacé le jeton.
    """
    if reglages.public_base_url is None:
        raise Probleme(503, "lien_indisponible", "Le lien d'invitation est momentanément indisponible.")
    return f"{str(reglages.public_base_url).rstrip('/')}/invitation#{jeton}"


def courrier_d_invitation(
    lien: str,
    *,
    invitation: UUID,
    hote: UUID,
    adresse: str,
    prenom_invite: str,
    prenom_hote: str | None,
    expire_le: datetime,
) -> CourrierDInvitation:
    return CourrierDInvitation(invitation, hote, adresse, prenom_invite, prenom_hote or "", lien, expire_le)


async def envoie_l_invitation(app_state: State, courrier: CourrierDInvitation) -> None:
    """Après la réponse : le coupe-circuit global, l'envoi, puis la note. Rien n'en remonte à la réponse."""
    sort = await _envoie(app_state, courrier)
    try:
        async with app_state.base.personne(courrier.hote) as curseur:
            await curseur.execute("select public.note_l_envoi(%s, %s)", (courrier.invitation, sort))
    except Exception as erreur:  # une tâche d'arrière-plan ne fait jamais échouer une réponse déjà partie
        journal.error("Mail (invitation) : sort de l'envoi non noté (%s)", type(erreur).__name__)


async def _envoie(app_state: State, courrier: CourrierDInvitation) -> str:
    try:
        message = MessageInvitation(
            courrier.adresse, courrier.prenom_invite, courrier.prenom_hote, courrier.lien, courrier.expire_le
        )
    except ValueError as erreur:
        journal.error("Mail (invitation) non envoyé : message invalide (%s)", type(erreur).__name__)
        return ECHOUE
    try:
        async with app_state.base.connexion() as curseur:
            attente = await prendre_un_envoi(curseur, app_state.settings)
    except Exception as erreur:
        journal.error("Mail (invitation) non envoyé : coupe-circuit illisible (%s)", type(erreur).__name__)
        return ECHOUE
    if attente:
        journal.error("Mail (invitation) non envoyé : coupe-circuit global ouvert")
        return ECHOUE
    parti = await envoie_sans_remonter(app_state.mails.envoie_l_invitation, message, TypeDeMail.invitation)
    return ACCEPTE if parti else ECHOUE
