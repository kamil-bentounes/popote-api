"""L'écran « Frigo » et la fiche d'un plat, en lecture (plan « Semaine et Frigo », W8c, S7, S8).

Une requête SQL par route : `public.frigo_etat`, `public.plat_detail`, `public.selection_de_parts` (0276)
composent tout, à l'heure de la base. Une lecture qui échoue n'est jamais rendue vide : l'erreur de la base
remonte telle quelle et devient un `503` à la frontière (`erreurs_base.py`), jamais un frigo sans parts. Un
plat d'un autre foyer se lit comme un plat inconnu : `404`, sans rien révéler.
"""

from typing import Annotated, Any, Final, Literal, LiteralString
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.frigo import DishDetail, FridgeView, Gesture, Selection
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(tags=["frigo"])

READ_FRIDGE: Final[LiteralString] = "select public.frigo_etat(%s) as result"
READ_DISH: Final[LiteralString] = "select public.plat_detail(%s) as result"
READ_SELECTION: Final[LiteralString] = "select public.selection_de_parts(%s, %s, %s) as result"
UNKNOWN_DISH: Final = Probleme(404, "introuvable", "Ce plat n'existe pas.")
ETAG_200: Final[dict[int | str, dict[str, Any]]] = {
    200: {"headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}},
    304: REPONSE_304,
}


@router.get(
    "/me/fridge",
    operation_id="get_fridge",
    summary="L'écran « Frigo » : la porte, la bulle, les plats et les produits par lieu",
    description=(
        "La porte (le calcul de la tuile « Frigo » d'« Aujourd'hui »), la bulle (la chose à faire du foyer, "
        "sinon le plat à manger aujourd'hui, sinon « tout est frais », ou « rien à sortir » à l'arrivée par "
        "le rappel), puis les plats et les produits du frigo, du congélateur et du placard. Aucun texte "
        "rédigé. L'heure est celle du serveur (`server_now`), hors de l'`ETag`. `403 aucun_foyer` sans "
        "foyer."
    ),
    response_model=FridgeView,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**ETAG_200, **reponses_erreur(400, 403, 412, 422)},
)
async def read_fridge(
    request: Request,
    member: PersonneDuFoyer,
    arrival: Annotated[
        Literal["take_out_reminder"] | None,
        Query(description="On arrive par le rappel « Sors… » : la bulle peut dire « Rien à sortir »."),
    ] = None,
) -> Response:
    fridge = await _read(member, READ_FRIDGE, (arrival,))
    if fridge is None:
        # Le profil a disparu entre sa lecture et celle du frigo (un effacement en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    body = FridgeView.model_validate(fridge).model_dump(mode="json", by_alias=True)
    # Sans l'heure, qui change à chaque lecture : le même frigo garde la même étiquette.
    content = {key: value for key, value in body.items() if key != "server_now"}
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(content).body)), body)


@router.get(
    "/dishes/{dish_id}",
    operation_id="get_dish",
    summary="La fiche d'un plat : ses parts vivantes, leur repas prévu et les gestes qu'elles permettent",
    description=(
        "Le plat et chacune de ses parts encore au frigo ou au congélateur : jeton (`version`), lieu, état, "
        "date, urgence, premier repas prévu et gestes permis. `404` pour un plat inconnu, sans part vivante "
        "ou d'un autre foyer."
    ),
    response_model=DishDetail,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**ETAG_200, **reponses_erreur(400, 403, 404, 412, 422)},
)
async def read_dish(request: Request, member: PersonneDuFoyer, dish_id: UUID) -> Response:
    dish = await _read(member, READ_DISH, (dish_id,))
    if dish is None:
        raise UNKNOWN_DISH
    body = DishDetail.model_validate(dish).model_dump(mode="json", by_alias=True)
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.get(
    "/dishes/{dish_id}/selections",
    operation_id="get_dish_selection",
    summary="Les parts qu'un geste prendrait par défaut",
    description=(
        "Les `count` premières parts du plat qui permettent le geste, dans l'ordre du serveur : « Jeter » "
        "prend les parts à jeter d'abord ; « En manger », les libres (les miennes d'abord), puis les "
        "prévues, le repas le plus lointain d'abord ; les autres gestes, les miennes, puis les plus "
        "pressées ; à date égale, « Jeter », « Congeler » et « Il y en a moins » prennent les libres, puis "
        "le repas le plus lointain d'abord ; « Sortir », les libres, puis les parts des repas qu'elles "
        "tiendront une fois sorties, le plus proche d'abord, puis celles qui perdraient le leur "
        "(`take_out_releases_meal` de la fiche). Vide si aucune ne s'y prête. `404` pour un plat "
        "inconnu, sans part vivante ou d'un autre foyer."
    ),
    response_model=Selection,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**ETAG_200, **reponses_erreur(400, 403, 404, 412, 422)},
)
async def read_selection(
    request: Request,
    member: PersonneDuFoyer,
    dish_id: UUID,
    gesture: Annotated[Gesture, Query(description="Le geste de la fiche.")],
    count: Annotated[int, Query(ge=1, le=50, description="Le nombre de parts choisi sur la fiche.")],
) -> Response:
    selection = await _read(member, READ_SELECTION, (dish_id, gesture, count))
    if selection is None:
        raise UNKNOWN_DISH
    body = Selection.model_validate(selection).model_dump(mode="json", by_alias=True)
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


async def _read(member: MembreDuFoyer, query: LiteralString, parameters: tuple[object, ...]) -> Any:
    """Le `result` d'une fonction de lecture : nul quand elle ne trouve rien pour cette personne."""
    cursor = member.personne.curseur
    await cursor.execute(query, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    return row["result"]
