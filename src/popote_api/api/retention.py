"""`/api/v1/me/data-retention` (R10) : ce que Popote garde, tel que le dit son registre."""

from typing import Final

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.retention import RETENTIONS
from popote_api.errors import reponses_erreur
from popote_api.schemas.retention import DataRetention, RetentionDuration, RetentionItem

router = APIRouter(prefix="/me", tags=["moi"])

# Le registre est le même pour tous et ne change qu'avec le code : corps et `ETag` calculés une fois.
_BODY: Final = DataRetention(
    items=[
        RetentionItem(
            thing=retention.thing,
            duration=RetentionDuration(unit=retention.duration.unit, value=retention.duration.value),
            on_account_deletion=retention.on_account_deletion,
            in_backups_days=retention.in_backups_days,
        )
        for retention in RETENTIONS
    ]
).model_dump(mode="json")
_ETAG: Final = etag_de_contenu(bytes(JSONResponse(_BODY).body))


@router.get(
    "/data-retention",
    operation_id="get_my_data_retention",
    summary="Ce que Popote garde",
    description=(
        "Chaque chose gardée, sa durée, ce qui lui arrive si la personne supprime son compte, et son délai "
        "de sortie des sauvegardes. Le même pour tous, avec ou sans foyer."
    ),
    response_model=DataRetention,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 412),
    },
)
async def read_data_retention(request: Request) -> Response:
    return repond_ou_304(request, _ETAG, _BODY)
