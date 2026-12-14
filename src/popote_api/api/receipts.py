"""Lire un ticket de caisse, le relire, l'enregistrer (plan Cuisiner C8c ; spec § 13 ; critère 47).

`POST /receipt-readings` lit une photo en mémoire, sans jamais l'écrire (`infra.photos`). Le ticket qu'en tire
le modèle est nettoyé dès sa validation (`domain.receipt`), avant toute écriture et tout rendu, puis rapproché
des aliments et de la liste. Il devient un brouillon de la personne, qu'elle corrige (`PATCH`) puis enregistre
(`POST /receipts`). Le brouillon s'écrit et s'enregistre par des fonctions réservées à `popote_api` (0352),
d'où `base.connexion()` : un client Supabase ne peut y écrire un contenu que l'API n'a pas nettoyé. La
personne qu'on leur passe est celle de la session.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID, uuid4

from fastapi import APIRouter, Path, Request, Response
from psycopg.types.json import Jsonb

from popote_api.api.assistant import CANNOT_READ, PHOTO_READER, not_served, require_popote_awake
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.receipt import Receipt
from popote_api.domain.receipt_draft import DraftContent, draft_of
from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.ia import routeur
from popote_api.ia.assistant import Assistant
from popote_api.ia.graphes import lire_ticket
from popote_api.ia.quota_cuisiner import CookKind, monthly_limit, spend
from popote_api.infra.db import Base, Curseur
from popote_api.infra.photos import read_photo_form
from popote_api.schemas.receipts import ReceiptDraft, ReceiptDraftChange, ReceiptSaving, SavedReceipt
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDeLaSession, PersonneDuFoyer, RouteSansTransaction

reading_router = APIRouter(tags=["cuisiner"], route_class=RouteSansTransaction)
router = APIRouter(tags=["cuisiner"], route_class=RouteIdempotente)
# `RouteIdempotente` ne prend que `POST` et `PATCH` : la lecture va ici.
unkeyed_router = APIRouter(tags=["cuisiner"])

# La RLS ne laisse voir que les brouillons de la personne, dans son foyer.
DRAFT: Final[LiteralString] = (
    "select id, version, expires_at, receipt_id, content from public.receipt_draft"
    " where id = %s and expires_at > public.maintenant()"
)
DRAFT_OF_PHOTO: Final[LiteralString] = (
    "select id, version, expires_at, receipt_id, content from public.receipt_draft"
    " where photo_fingerprint = %s and expires_at > public.maintenant()"
)
FOODS: Final[LiteralString] = "select id, name, state from public.food"
SHOPPING_LIST: Final[LiteralString] = "select public.cuisiner_lit_la_liste() as list"
KEEP: Final[LiteralString] = "select public.cuisiner_garde_un_ticket_lu(%s, %s, %s) as result"
CORRECT: Final[LiteralString] = "select public.cuisiner_corrige_un_ticket(%s, %s, %s, %s) as result"
SAVE: Final[LiteralString] = "select public.cuisiner_enregistre_un_ticket(%s, %s, %s) as result"

NOT_FOUND: Final = Probleme(404, "brouillon_introuvable", "Ce ticket lu n'existe plus : relis la photo.")
UNREADABLE: Final = Probleme(422, "ticket_illisible", "Je n'arrive pas à lire ce ticket.")
ETAG: Final = {"ETag": {"description": "La version du brouillon.", "schema": {"type": "string"}}}
PHOTO_FORM: Final = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["photo"],
                    "properties": {"photo": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}


def _draft(row: dict[str, Any]) -> ReceiptDraft:
    content = DraftContent.model_validate(row["content"])
    return ReceiptDraft(
        id=row["id"],
        version=row["version"],
        expires_at=row["expires_at"],
        receipt_id=row["receipt_id"],
        **content.model_dump(),
    )


def _answer(response: Response, row: dict[str, Any]) -> ReceiptDraft:
    response.headers["ETag"] = etag_de_version(row["version"])
    return _draft(row)


async def _read(cursor: Curseur, query: LiteralString, key: object) -> dict[str, Any] | None:
    await cursor.execute(query, (key,))
    return await cursor.fetchone()


async def _matched(cursor: Curseur, receipt: Receipt) -> DraftContent:
    """Le rapprochement, sous la RLS de la personne : le référentiel, et la liste de son foyer."""
    await cursor.execute(FOODS)
    index = FoodIndex(IndexedFood(row["id"], row["name"], row["state"]) for row in await cursor.fetchall())
    await cursor.execute(SHOPPING_LIST)
    row = await cursor.fetchone()
    shopping_list = None if row is None else row["list"]
    keys = frozenset(
        line["line_key"] for aisle in (shopping_list or {}).get("aisles", []) for line in aisle["lines"]
    )
    return draft_of(receipt, index, keys)


async def _call(base: Base, query: LiteralString, parameters: tuple[Any, ...]) -> dict[str, Any]:
    async with base.connexion() as cursor:
        await cursor.execute(query, parameters)
        row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    return result


def _stale(result: dict[str, Any]) -> Probleme:
    return Probleme(
        412,
        "precondition_echouee",
        "Le ticket lu a changé depuis que tu l'as relu : relis-le avant de réessayer.",
        headers={"ETag": etag_de_version(result["version"])},
    )


def _saved(result: dict[str, Any]) -> Probleme:
    return Probleme(
        409,
        "ticket_deja_enregistre",
        "Ce ticket est déjà enregistré.",
        extensions={"receipt_id": result["receipt_id"]},
    )


def _refused(result: dict[str, Any]) -> Probleme | RuntimeError:
    match result["status"]:
        case "brouillon_introuvable":
            return NOT_FOUND
        case "version_perimee":
            return _stale(result)
        case "deja_enregistre":
            return _saved(result)
    return RuntimeError(f"Statut inattendu de la base : {result['status']}.")


@reading_router.post(
    "/receipt-readings",
    operation_id="read_receipt",
    summary="Lire la photo d'un ticket de caisse",
    description=(
        "Un formulaire `multipart/form-data` : une partie `photo` (JPEG, PNG ou WEBP, 4 Mio au plus), "
        "jamais gardée. Rend le brouillon du ticket (`201`, avec `ETag`), à relire avant « Enregistrer » : "
        "libellés, quantités et prix seulement, sans aucun numéro de carte, de fidélité ni code-barres. "
        "Chaque ligne porte l'aliment reconnu avec assez de confiance (`food_id`) et la ligne de la liste "
        "qui l'attend (`line_key`) ; `needs_check` marque ce dont la lecture doute. La même photo relue "
        "dans les 7 jours rend le même brouillon (`200`), sans modèle ni quota. Chaque lecture neuve prend "
        "un usage du quota `ticket` du mois (`429 quota_cuisiner_epuise`, avec `Retry-After`), rendu si "
        "elle n'aboutit pas. Un autre type : `415 type_non_supporte` ; plus d'une photo : "
        "`422 photos_trop_nombreuses` ; une photo illisible : `422 lecture_illisible` ; aucun ticket "
        "lisible : `422 ticket_illisible`. Popote au repos : `409 popote_au_repos`, avec `back_at`. Les "
        "modèles de vision à leur limite : `429 limite_assistant`, avec `Retry-After` et `back_at`. "
        "L'assistant en pause ou sans modèle : `503 assistant_indisponible` ; aucun modèle admis pour les "
        "tickets : `503 pas_encore_possible` ; aucun ne répond : `503 lecture_indisponible`. "
        "`403 aucun_foyer` sans foyer."
    ),
    status_code=201,
    response_model=ReceiptDraft,
    responses={
        200: {"model": ReceiptDraft, "description": "La même photo, déjà lue.", "headers": ETAG},
        201: {"headers": ETAG},
        **reponses_erreur(400, 403, 409, 413, 415, 422, 429, 503),
    },
    openapi_extra=PHOTO_FORM,
)
async def read_receipt(request: Request, response: Response, person: PersonneDeLaSession) -> ReceiptDraft:
    base: Base = request.app.state.base
    async with base.personne(person.id) as cursor:
        await cursor.execute(PHOTO_READER)
        reader = await cursor.fetchone()
    if reader is None:
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    (photo,) = (await read_photo_form(request, frozenset(), max_photos=1)).photos
    async with base.personne(person.id) as cursor:
        known = await _read(cursor, DRAFT_OF_PHOTO, photo.fingerprint)
        if known is None:
            await require_popote_awake(cursor)
    if known is not None:
        response.status_code = 200
        return _answer(response, known)
    assistant: Assistant | None = request.app.state.assistant
    if assistant is None:
        raise Probleme(503, "assistant_indisponible", "L'assistant est en pause pour le moment.")
    household: UUID = reader["household_id"]

    async def read() -> DraftContent:
        outcome = await assistant.receipt_router(base).structure(
            lire_ticket.receipt_request(
                photo,
                household_id=household,
                person_id=person.id,
                reading_id=uuid4(),
                member_names=tuple(
                    name for name in (reader["name"], reader["other_name"]) if name is not None
                ),
            ),
            Receipt,
            lire_ticket.cache_input(photo),
        )
        if isinstance(outcome, routeur.Declined):
            raise UNREADABLE
        if not isinstance(outcome, routeur.Served):
            async with base.personne(person.id) as cursor:
                raise await not_served(cursor, outcome, "lecture_indisponible", CANNOT_READ)
        if not outcome.value.value.lines:
            raise UNREADABLE
        async with base.personne(person.id) as cursor:
            return await _matched(cursor, outcome.value.value)

    settings = request.app.state.settings
    content = await spend(
        base, household, CookKind.TICKET, monthly_limit(settings, CookKind.TICKET), datetime.now(UTC), read
    )
    result = await _call(base, KEEP, (person.id, photo.fingerprint, Jsonb(content.model_dump(mode="json"))))
    if result["status"] == "aucun_foyer":
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    async with base.personne(person.id) as cursor:
        kept = await _read(cursor, DRAFT, result["id"])
    if kept is None:
        raise NOT_FOUND
    if result["status"] == "deja_lu":
        response.status_code = 200
    return _answer(response, kept)


@unkeyed_router.get(
    "/receipt-drafts/{id}",
    operation_id="get_receipt_draft",
    summary="Relire un ticket lu",
    description=(
        "Le brouillon, avec son `ETag`. `404 brouillon_introuvable` : inconnu, échu, ou d'une autre personne."
    ),
    response_model=ReceiptDraft,
    responses={200: {"headers": ETAG}, **reponses_erreur(403, 404)},
)
async def get_receipt_draft(
    response: Response, member: PersonneDuFoyer, draft_id: Annotated[UUID, Path(alias="id")]
) -> ReceiptDraft:
    draft = await _read(member.personne.curseur, DRAFT, draft_id)
    if draft is None:
        raise NOT_FOUND
    return _answer(response, draft)


@router.patch(
    "/receipt-drafts/{id}",
    operation_id="change_receipt_draft",
    summary="Corriger un ticket lu",
    description=(
        "`application/merge-patch+json` : `store`, `total_cents` et `lines` (toutes les lignes, chacune "
        "`label`, `quantity`, `unit`, `price_cents`). Le ticket corrigé est nettoyé et rapproché comme à la "
        "lecture : une ligne qui porte un numéro de carte, de fidélité ou un code-barres disparaît, et "
        "`food_id`, `line_key` et `needs_check` se recalculent. "
        '`If-Match: "v<version>"` porte la version lue : `428` sans lui, `412` si elle est périmée. '
        "`409 ticket_deja_enregistre` (avec `receipt_id`) ; `404 brouillon_introuvable`."
    ),
    response_model=ReceiptDraft,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={200: {"headers": ETAG}, **reponses_erreur(400, 403, 404, 409, 412, 422, 428)},
)
async def change_receipt_draft(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    draft_id: Annotated[UUID, Path(alias="id")],
    change: ReceiptDraftChange,
) -> ReceiptDraft:
    version = exige_une_version(request)
    cursor = member.personne.curseur
    draft = await _read(cursor, DRAFT, draft_id)
    if draft is None:
        raise NOT_FOUND
    corrected = Receipt.model_validate(
        DraftContent.model_validate(draft["content"]).receipt().model_dump()
        | change.model_dump(include=change.model_fields_set)
    )
    content = await _matched(cursor, corrected)
    result = await _call(
        request.app.state.base,
        CORRECT,
        (member.personne.id, draft_id, version, Jsonb(content.model_dump(mode="json"))),
    )
    if result["status"] != "ok":
        raise _refused(result)
    changed = await _read(cursor, DRAFT, draft_id)
    if changed is None:
        raise NOT_FOUND
    return _answer(response, changed)


@router.post(
    "/receipts",
    operation_id="save_receipt",
    summary="Enregistrer un ticket lu",
    description=(
        "Écrit le ticket du brouillon relu à `version` (`201`) : ses lignes apprennent au foyer les prix "
        "qu'estime la liste de courses ; une remise ou une ligne sans prix n'en apprend aucun. Une seule "
        "fois par brouillon : renvoyé, depuis cet appareil ou un autre, il rend le même `receipt_id` "
        "(`200`). `412` (avec `ETag`) si le brouillon a changé depuis ; `404 brouillon_introuvable`."
    ),
    status_code=201,
    response_model=SavedReceipt,
    responses={
        200: {"model": SavedReceipt, "description": "Le brouillon était déjà enregistré."},
        **reponses_erreur(403, 404, 412, 422),
    },
)
async def save_receipt(
    request: Request, response: Response, member: PersonneDuFoyer, saving: ReceiptSaving
) -> SavedReceipt:
    result = await _call(request.app.state.base, SAVE, (member.personne.id, saving.draft_id, saving.version))
    match result["status"]:
        case "ok":
            return SavedReceipt(receipt_id=result["receipt_id"])
        case "deja_enregistre":
            response.status_code = 200
            return SavedReceipt(receipt_id=result["receipt_id"])
    raise _refused(result)
