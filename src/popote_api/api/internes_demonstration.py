"""`POST /internal/push/budget-demonstration` : le faux déclencheur de l'essai, jamais montée en production.

Envoie les neuf notifications du Budget aux appareils d'une personne (`push.demonstration`). Idempotente par
la clé de démonstration que l'appelant choisit : un rejeu ne prend plus rien. La réponse ne contient que des
nombres : ni identifiant, ni adresse.
"""

from uuid import UUID

from fastapi import Request

from popote_api.api.internes import nouveau_routeur
from popote_api.errors import Probleme
from popote_api.infra.push_file import FilePush
from popote_api.push.demonstration import envoie_la_demonstration
from popote_api.push.lancement import expediteur_de
from popote_api.schemas.base import Entree

router = nouveau_routeur()


class Demonstration(Entree):
    person_id: UUID
    demonstration_id: UUID


@router.post("/push/budget-demonstration")
async def demontre_les_pushs_budget(demande: Demonstration, request: Request) -> dict[str, int]:
    expediteur = expediteur_de(request.app.state.settings)
    if expediteur is None:
        raise Probleme(503, "push_indisponible", "Les notifications ne sont pas disponibles pour l'instant.")
    prises, bilan = await envoie_la_demonstration(
        FilePush(request.app.state.base),
        request.app.state.client_push,
        expediteur,
        demande.person_id,
        demande.demonstration_id,
    )
    return {
        "taken": prises,
        "sent": bilan.sent,
        "retrying": bilan.retrying,
        "expired": bilan.expired,
        "refused": bilan.refused,
    }
