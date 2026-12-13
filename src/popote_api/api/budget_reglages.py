"""`GET /api/v1/budget/settings` : les réglages du budget, lus à deux (B11, D50).

`public.budget_reglages()` (0225) rend tout, projeté sur l'appelant ; la route le valide et le rend avec son
ETag. Aucune durée de mémoire ne se règle : il n'y a pas de route pour elle.
"""

from typing import Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.budget_mise_en_place import _appelle, _refuse
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import reponses_erreur
from popote_api.schemas.budget_reglages import ReglagesDuBudget
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/budget/settings", tags=["budget"])

REGLAGES: Final[LiteralString] = "select public.budget_reglages() as resultat"


@router.get(
    "",
    operation_id="get_budget_settings",
    summary="Les réglages du budget",
    description=(
        "La banque du joint et qui l'a branchée, les comptes perso (les siens en entier ; ceux de l'autre "
        "ne disent que leur existence), le partage et la part de chacun, les revenus (et lesquels "
        "l'appelant peut changer), les charges à deux, les charges « à moi » de chacun, les charges "
        "payées par une avance qui se répète, les règles de rangement retenues, la règle du reste et la "
        "mémoire (un an, sans réglage). `changes_from` : le premier mois qu'un changement toucherait. "
        "Tout le foyer lit les mêmes réglages. `403 aucun_foyer`, `409 aucune_place`."
    ),
    response_model=ReglagesDuBudget,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 409, 412),
    },
)
async def lit_les_reglages(request: Request, personne: PersonneDeLaSession) -> Response:
    resultat = await _appelle(personne, REGLAGES)
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    corps = ReglagesDuBudget.model_validate(resultat).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)
