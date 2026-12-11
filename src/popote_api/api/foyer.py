"""`GET /api/v1/household` : le foyer de la personne connectée et ses membres."""

from typing import Any, Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.foyer import Foyer
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/household", tags=["foyer"])

# Sous la RLS de la personne : `household` et `user_profile` ne rendent que son foyer. Le responsable d'abord,
# puis l'ancienneté : l'ordre ne dépend pas de la base.
LIT_LE_FOYER: Final[LiteralString] = """
    select h.id as household_id, h.name as household_name, public.places_du_foyer() as seats,
           p.id, nullif(btrim(p.display_name), '') as first_name, p.role, p.id = auth.uid() as is_me
      from public.household h
      join public.user_profile p on p.household_id = h.id
     order by (p.role = 'owner') desc, p.created_at, p.id
"""


def _corps(lignes: list[dict[str, Any]]) -> dict[str, Any]:
    tete = lignes[0]
    foyer = Foyer.model_validate(
        {
            "id": tete["household_id"],
            "name": tete["household_name"],
            "seats": tete["seats"],
            "members": [
                {
                    "id": ligne["id"],
                    "first_name": ligne["first_name"],
                    "role": ligne["role"],
                    "is_me": ligne["is_me"],
                }
                for ligne in lignes
            ],
        }
    )
    return foyer.model_dump(mode="json")


@router.get(
    "",
    operation_id="get_household",
    summary="Le foyer de la personne connectée",
    description=(
        "Le foyer, ses places et ses membres, le responsable (`owner`) d'abord. "
        "`403 aucun_foyer` sans profil."
    ),
    response_description="Le foyer et ses membres.",
    response_model=Foyer,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def lire_le_foyer(request: Request, membre: PersonneDuFoyer) -> Response:
    curseur = membre.personne.curseur
    await curseur.execute(LIT_LE_FOYER)
    lignes = await curseur.fetchall()
    if not lignes:
        # Le profil a disparu entre sa lecture et celle du foyer (un effacement en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    corps = _corps(lignes)
    etag = etag_de_contenu(bytes(JSONResponse(corps).body))
    return repond_ou_304(request, etag, corps)
