"""`/api/v1/budget/leftovers` : le reste du mois, la question que le point validé pose aux deux (B10, D45).

`public.budget_reste_courant` (0221) rend la question ouverte du foyer avec les parts calculées par le
serveur et la règle du foyer ; la route traduit ses statuts en HTTP. Répondre vient avec C16b.
"""

from typing import Any, Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.budget_mise_en_place import REFUS, _appelle
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import Probleme, reponses_erreur
from popote_api.schemas.budget_reste import ResteCourant
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/budget/leftovers", tags=["budget"])

RESTE_COURANT: Final[LiteralString] = "select public.budget_reste_courant() as resultat"
REFUS_DU_RESTE: Final = {statut: REFUS[statut] for statut in ("aucun_foyer", "aucune_place")}


@router.get(
    "/current",
    operation_id="get_current_budget_leftover",
    summary="Le reste du mois à décider",
    description=(
        "Le reste d'un mois bouclé naît quand son point est validé ; s'il donne au moins 1 € à l'un des "
        "deux, c'est une question aux deux, sinon il va au coussin sans question. Un autre point validé "
        "avant la réponse s'y ajoute. Les parts de chacun (à l'euro inférieur, selon la règle du dernier "
        "mois), l'écart qui irait au coussin, le virement que « Le déduire » viserait, et la règle du foyer. "
        "`leftover` est nul sans question ouverte. Tout le foyer lit la même question."
    ),
    response_model=ResteCourant,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 409, 412),
    },
)
async def lit_le_reste(request: Request, personne: PersonneDeLaSession) -> Response:
    resultat = await _appelle(personne, RESTE_COURANT)
    statut = resultat["status"]
    if statut != "ok":
        if statut not in REFUS_DU_RESTE:
            msg = f"Statut inattendu de la base : {statut}."
            raise RuntimeError(msg)
        raise Probleme(*REFUS_DU_RESTE[statut])
    corps: dict[str, Any] = ResteCourant.model_validate(resultat).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)
