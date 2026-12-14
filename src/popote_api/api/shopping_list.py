"""`GET /api/v1/shopping-list` : la liste de courses du foyer, telle que l'écran la lit (spec Cuisiner § 9.2).

La liste ne s'écrit pas : `public.cuisiner_lit_la_liste()` la dérive, à chaque lecture, des sessions, du
placard et des lignes gardées. La route ne décide de rien. Deux personnes dans le même magasin la relisent
toutes les trois secondes : l'`ETag` est l'empreinte du contenu, et une liste qui n'a pas bougé rend `304`.
"""

from typing import Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.shopping_list import ShoppingList
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/shopping-list", tags=["cuisiner"])

READ: Final[LiteralString] = "select public.cuisiner_lit_la_liste() as list"


@router.get(
    "",
    operation_id="get_shopping_list",
    summary="La liste de courses du foyer",
    description=(
        "Les articles à acheter, par rayon dans l'ordre où le foyer parcourt son magasin, appris de ses "
        "cochages (une ligne cochée en bas de son rayon), puis « déjà chez toi ». Chaque ligne dit pour "
        "quelles recettes elle est là, ce que chaque session en demande, et l'âge du dernier prix connu. Les "
        "compteurs, l'estimation (`estimate_cents`, nulle dès qu'un article alimentaire n'a pas de prix "
        "connu), qui a coché, et le rayon où une autre personne a coché en dernier. Tout le foyer lit la "
        "même liste."
    ),
    response_model=ShoppingList,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def get_shopping_list(request: Request, member: PersonneDuFoyer) -> Response:
    body = (await read_shopping_list(member)).model_dump(mode="json", by_alias=True)
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


async def read_shopping_list(member: MembreDuFoyer) -> ShoppingList:
    """La liste du foyer, lue dans la transaction de la personne : après un geste, elle le voit."""
    return await shopping_list_in(member.personne.curseur)


async def shopping_list_in(curseur: Curseur) -> ShoppingList:
    await curseur.execute(READ)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    return ShoppingList.model_validate(row["list"])
