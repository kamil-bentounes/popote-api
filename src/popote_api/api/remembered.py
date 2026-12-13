"""`/api/v1/me/remembered` et `/api/v1/me/forgettings` : ce que Popote a retenu du foyer et de la personne
(R5, G10a, G9b).

Contexte « foyer » : les fonctions SQL (0294, 0540) lisent `auth.uid()` et tiennent le foyer de
`current_household()` ; un genre de portée `person` ne rend et n'oublie que ce qui est à la personne.
L'API ne rend que les genres qu'elle sait décrire : une migration peut en déclarer un avant le code qui le
montre. Oublier exige `Idempotency-Key` ; annuler est idempotent par nature (un oubli annulé le reste).
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.ia import faits
from popote_api.infra.db import Curseur
from popote_api.pagination import (
    Parametres,
    Position,
    Tri,
    encode_curseur,
    lire_curseur,
    parametres_de_page,
)
from popote_api.schemas.remembered import (
    FACT_GENRES,
    GENRE_PATTERN,
    ITEM_BY_GENRE,
    SCOPE_BY_GENRE,
    AnyItem,
    Forgetting,
    ForgettingAboutMeRequest,
    ForgettingRequest,
    Remembered,
    RememberedGenre,
    RememberedPage,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["remembered"])
writing_router = APIRouter(prefix="/me", tags=["remembered"], route_class=RouteIdempotente)

SUMMARY: Final[LiteralString] = "select public.retenu_resume() as summary"
PAGE: Final[LiteralString] = "select etat, items, suivant from public.retenu_page(%s, %s, %s)"
FORGET: Final[LiteralString] = "select etat, count, undo_until from public.retenu_oublie(%s, %s, %s, %s)"
FORGET_ABOUT_ME: Final[LiteralString] = (
    "select etat, count, undo_until from public.retenu_oublie_tout_de_moi(%s)"
)
UNDO: Final[LiteralString] = "select public.retenu_annule_l_oubli(%s) as etat"

REFUSALS: Final[dict[str, tuple[int, str]]] = {
    "genre_inconnu": (404, "Popote ne retient rien de ce genre."),
    "element_introuvable": (404, "Popote ne retient plus cette chose."),
    "oubli_total_impossible": (422, "Ce genre s'oublie une chose à la fois."),
    "identifiant_pris": (409, "Cet identifiant d'oubli est déjà pris."),
    "oubli_introuvable": (404, "Il n'y a pas d'oubli à annuler."),
    "annulation_expiree": (409, "Trop tard : l'oubli ne s'annule que pendant 10 secondes."),
    "deja_reappris": (409, "Popote l'a réappris entre-temps : rien n'est remis."),
    "source_disparue": (409, "Ce qu'il fallait remettre n'existe plus : rien n'est remis."),
}

# La base rend `suivant`, la clé de tri de la dernière ligne ; le nom lie le curseur à son genre.
ORDERS: Final[dict[str, Tri]] = {
    genre: Tri(nom=f"retenu-{genre}", cle="sort_key", type_cle="texte") for genre in ITEM_BY_GENRE
}
ETAG: Final[dict[str, Any]] = {
    "ETag": {"description": "Un condensé de la réponse.", "schema": {"type": "string"}}
}

GenreInPath = Annotated[str, Path(pattern=GENRE_PATTERN, description="Un genre du résumé.")]


def _refuse(status: str) -> Probleme:
    if status == "aucun_foyer":
        return Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    if status in REFUSALS:
        code, detail = REFUSALS[status]
        return Probleme(code, status, detail)
    msg = f"Statut inattendu de ce que Popote a retenu : {status}"
    raise RuntimeError(msg)


def _known(genre: str) -> str:
    if genre not in ITEM_BY_GENRE:
        raise _refuse("genre_inconnu")
    return genre


async def _row(cursor: Curseur, query: LiteralString, parameters: tuple[Any, ...]) -> dict[str, Any]:
    await cursor.execute(query, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    return row


def _item(genre: str, item: dict[str, Any]) -> AnyItem:
    fields = {**item, "genre": genre, "scope": SCOPE_BY_GENRE[genre]}
    if genre in FACT_GENRES:
        fields["label"] = faits.label(item["category"], item["food_name"] or item["value"])
    return ITEM_BY_GENRE[genre].model_validate(fields)


def _forgotten(forgetting: UUID, row: dict[str, Any], response: Response) -> Forgetting:
    if row["etat"] != "ok":
        raise _refuse(row["etat"])
    response.headers["Location"] = f"/api/v1/me/forgettings/{forgetting}"
    return Forgetting(id=forgetting, count=row["count"], undo_until=row["undo_until"])


def _respond(request: Request, body: dict[str, Any]) -> Response:
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.get(
    "/remembered",
    operation_id="get_my_remembered",
    summary="Ce que Popote a retenu du foyer et de moi",
    description=(
        "Les genres non vides et leur nombre, dans l'ordre d'affichage : ceux du foyer (`household`), puis "
        "ceux de la personne (`person`), qu'elle seule voit. L'`ETag` est un condensé."
    ),
    response_model=Remembered,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={200: {"headers": ETAG}, 304: REPONSE_304, **reponses_erreur(400, 403, 412)},
)
async def read_my_remembered(request: Request, member: PersonneDuFoyer) -> Response:
    summary = (await _row(member.personne.curseur, SUMMARY, ()))["summary"]
    if summary is None:
        # Parti du foyer entre la garde de la route et cette lecture.
        raise _refuse("aucun_foyer")
    genres = [
        RememberedGenre(**genre, scope=SCOPE_BY_GENRE[genre["genre"]])
        for genre in summary["genres"]
        if genre["genre"] in ITEM_BY_GENRE
    ]
    remembered = Remembered(total=sum(genre.count for genre in genres), genres=genres)
    return _respond(request, remembered.model_dump(mode="json"))


@router.get(
    "/remembered/{genre}",
    operation_id="list_my_remembered",
    summary="Les choses retenues d'un genre",
    description=(
        "Une page, dans l'ordre d'affichage du genre. `404 genre_inconnu` pour un genre que Popote ne "
        "retient pas ; un curseur d'un autre genre rend `400 curseur_invalide`."
    ),
    response_model=RememberedPage,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={200: {"headers": ETAG}, 304: REPONSE_304, **reponses_erreur(400, 403, 404, 412)},
)
async def list_my_remembered(
    request: Request,
    member: PersonneDuFoyer,
    genre: GenreInPath,
    page: Annotated[Parametres, Depends(parametres_de_page)],
) -> Response:
    order = ORDERS[_known(genre)]
    position = lire_curseur(order, page.cursor)
    row = await _row(
        member.personne.curseur, PAGE, (genre, None if position is None else position.cle, page.limit)
    )
    if row["etat"] != "ok":
        raise _refuse(row["etat"])
    items = [_item(genre, item) for item in row["items"]]
    next_cursor = (
        None if row["suivant"] is None else encode_curseur(order, Position(row["suivant"], items[-1].id))
    )
    return _respond(request, RememberedPage(items=items, next_cursor=next_cursor).model_dump(mode="json"))


@writing_router.post(
    "/forgettings",
    operation_id="create_my_forgetting",
    summary="Oublier une chose retenue, ou tout un genre",
    description=(
        "`item_id: null` oublie tout le genre (`422 oubli_total_impossible` s'il ne le permet pas). "
        "L'oubli s'annule pendant 10 s par `DELETE` sur son `Location`. `id` est choisi par le client ; "
        "pris par un autre oubli, `409 identifiant_pris`. Le rejeu se reconnaît à la même `Idempotency-Key` "
        "(24 h) ; au même `id` seulement pendant 15 s. Une chose d'un autre foyer est "
        "`404 element_introuvable`."
    ),
    status_code=201,
    response_model=Forgetting,
    responses={
        201: {
            "description": "C'est oublié.",
            "headers": {"Location": {"description": "L'oubli, à annuler.", "schema": {"type": "string"}}},
        },
        **reponses_erreur(403, 404, 409, 422),
    },
)
async def create_my_forgetting(
    forgetting: ForgettingRequest, response: Response, member: PersonneDuFoyer
) -> Forgetting:
    genre = _known(forgetting.genre)
    item = forgetting.item_id
    row = await _row(member.personne.curseur, FORGET, (forgetting.id, genre, item, item is None))
    return _forgotten(forgetting.id, row, response)


@writing_router.post(
    "/forgettings/about-me",
    operation_id="forget_all_about_me",
    summary="Tout oublier de moi",
    description=(
        "Oublie d'un coup tout ce que Popote a retenu de la personne seule (les genres `person` : ses faits "
        "et ses habitudes), rien de ce qui est au foyer ; tout ou rien. Rien à oublier : `count: 0`. "
        "L'oubli s'annule pendant 10 s par `DELETE` sur son `Location`, tout ou rien aussi "
        "(`409 deja_reappris` si une seule chose a été réapprise). `id` est choisi par le client ; pris par "
        "un autre oubli, `409 identifiant_pris`."
    ),
    status_code=201,
    response_model=Forgetting,
    responses={
        201: {
            "description": "C'est oublié.",
            "headers": {"Location": {"description": "L'oubli, à annuler.", "schema": {"type": "string"}}},
        },
        **reponses_erreur(403, 409, 422),
    },
)
async def forget_all_about_me(
    forgetting: ForgettingAboutMeRequest, response: Response, member: PersonneDuFoyer
) -> Forgetting:
    row = await _row(member.personne.curseur, FORGET_ABOUT_ME, (forgetting.id,))
    return _forgotten(forgetting.id, row, response)


@router.delete(
    "/forgettings/{forgetting_id}",
    operation_id="undo_my_forgetting",
    summary="Annuler un oubli",
    description=(
        "Remet ce qui vient d'être oublié, pendant 10 s ; un oubli déjà annulé le reste (`204` pendant "
        "15 s, `404` ensuite). Pas d'`Idempotency-Key` : l'effet est idempotent. `409 deja_reappris` si "
        "Popote l'a réappris entre-temps, `409 source_disparue` si ce qu'il fallait remettre n'existe plus. "
        "L'oubli d'une autre personne est un `404`."
    ),
    status_code=204,
    response_class=Response,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def undo_my_forgetting(forgetting_id: UUID, member: PersonneDuFoyer) -> Response:
    status = (await _row(member.personne.curseur, UNDO, (forgetting_id,)))["etat"]
    if status != "ok":
        raise _refuse(status)
    return Response(status_code=204)
