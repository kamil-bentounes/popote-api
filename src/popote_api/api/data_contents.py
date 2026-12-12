"""`/api/v1/me/data-contents` (E-A2) : ce que contient le téléchargement, tel que le dit son registre."""

from typing import Final

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.export_registry import (
    HOUSEHOLD_CONTENTS,
    NEVER_FROM_THE_OTHER_MEMBER,
    PERSONAL_CONTENTS,
)
from popote_api.errors import reponses_erreur
from popote_api.schemas.data_contents import DataContents

router = APIRouter(prefix="/me", tags=["export"])

# Le registre est le même pour tous et ne change qu'avec le code : corps et `ETag` calculés une fois.
_BODY: Final = DataContents(
    personal=list(PERSONAL_CONTENTS),
    household=list(HOUSEHOLD_CONTENTS),
    never_other=list(NEVER_FROM_THE_OTHER_MEMBER),
).model_dump(mode="json")
_ETAG: Final = etag_de_contenu(bytes(JSONResponse(_BODY).body))


@router.get(
    "/data-contents",
    operation_id="get_my_data_contents",
    summary="Ce que contient le téléchargement",
    description=(
        "Les trois listes du registre de l'export : ce qui est à la personne, ce qui est au foyer, et "
        "ce qui, de l'autre membre, n'en sort jamais. Les mêmes pour tous, avec ou sans foyer ; sans "
        "preuve récente, puisqu'elles décrivent l'export sans en donner une ligne."
    ),
    response_model=DataContents,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 412),
    },
)
async def read_data_contents(request: Request) -> Response:
    return repond_ou_304(request, _ETAG, _BODY)
