"""`/api/v1/me/popote-knows` : « Ce que je sais de toi » (R7, spec foyer-réglages § 9.3, I-A7).

Une seule source avec le pare-feu de charge : les listes de `ia/charge.py`, et les services lus de la
configuration comme `GET /assistant/services`. Rien n'y dépend du foyer : la page reste ouverte à une
personne partie du sien.
"""

from fastapi import APIRouter, Request

from popote_api.api.assistant import data_services
from popote_api.ia.charge import NEVER_SENT, READ_IN_APP, SENT
from popote_api.schemas.assistant import PopoteKnows, SentToProvider

router = APIRouter(prefix="/me", tags=["assistant"])


@router.get(
    "/popote-knows",
    operation_id="get_what_popote_knows",
    summary="Ce que Popote lit, ce qui part au fournisseur du modèle, et ce qui ne part jamais",
    description=(
        "Des codes que l'écran traduit : ce que Popote lit dans l'appli, ce qui peut partir au fournisseur "
        "(le texte libre toujours), ce qui ne part jamais (refusé par le pare-feu de charge), et les "
        "services où les données peuvent partir. Ouverte à toute session, avec ou sans foyer."
    ),
    response_model=PopoteKnows,
)
async def read_what_popote_knows(request: Request) -> PopoteKnows:
    return PopoteKnows(
        read_in_app=list(READ_IN_APP),
        sent_to_provider=SentToProvider(data=list(SENT), free_text=True, never=list(NEVER_SENT)),
        services=data_services(request.app.state.llm_config),
    )
