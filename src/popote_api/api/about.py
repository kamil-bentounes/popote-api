"""`/api/v1/about` : la version de l'API qui répond et « Quoi de neuf »."""

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import reponses_erreur
from popote_api.schemas.about import About, AboutNews

router = APIRouter(tags=["a-propos"])


@router.get(
    "/about",
    operation_id="get_about",
    summary="À propos",
    description=(
        "La version de la construction qui tourne et les trois dernières nouveautés, la plus récente d'abord."
    ),
    response_model=About,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 412),
    },
)
async def read_about(request: Request) -> Response:
    state = request.app.state
    body = About(
        api_version=state.settings.version,
        news=[AboutNews(id=item.id, date=item.date, text=item.text) for item in state.news],
    ).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)
