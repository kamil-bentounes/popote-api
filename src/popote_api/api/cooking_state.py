"""`GET /api/v1/cooking/state` : l'entrée du monde Cuisiner en une lecture (spec § 5, K1).

Une requête : `public.cuisiner_etat()` rend les sessions ouvertes du foyer, la bulle et les minuteurs qui
sonnent à l'heure de la base. Le front la relit toutes les 3 s en cuisine : `ETag` fort et `304`.
"""

from typing import Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import reponses_erreur
from popote_api.schemas.cooking_state import CookingState
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking", tags=["cuisiner"])

STATE: Final[LiteralString] = "select public.cuisiner_etat() as state"


@router.get(
    "/state",
    operation_id="get_cooking_state",
    summary="L'état du monde Cuisiner : les sessions, la bulle, les minuteurs qui sonnent",
    description=(
        "Les sessions ouvertes du foyer (ni rangées, ni arrêtées, ni annulées), la situation de la bulle "
        "(huit, dans l'ordre de priorité de la spec § 5) et les minuteurs qui sonnent à l'heure de la base. "
        "Aucun texte rédigé. Rien d'un autre foyer. `403 aucun_foyer` sans foyer."
    ),
    response_model=CookingState,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def read_cooking_state(request: Request, member: PersonneDuFoyer) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(STATE)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    body = CookingState.model_validate(row["state"]).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)
