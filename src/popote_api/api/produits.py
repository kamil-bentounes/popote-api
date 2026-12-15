"""Ranger des produits ; la feuille d'un produit (« Semaine et Frigo », W16a, W16b, S10 à S12 ; § 4.7, § 11).

`POST /stock-batches` écrit un lot validé, tout ou rien, par `public.range_des_produits` (0452) : des plats
tout prêts (des parts achetées), des produits, et des changements de stock dont la base recalcule l'avant et
l'après. C'est la même route pour « Ranger » à la main (S10), après une photo (S11) et pour le bloc
`rangement` de Popote (S13). Un produit y porte l'aliment que son nom nomme sûrement (0860), que la liste de
courses compte.

Le lot se rejoue à trois niveaux : la même `Idempotency-Key` rend la même réponse (`RouteIdempotente`), le
même `id` ne range rien de plus (`already_done`), un plat ou un produit dont l'identifiant existe déjà refuse
le lot. Un produit d'un autre foyer se lit comme un produit changé, sans rien en révéler.

La feuille d'un produit le lit (`public.produit_detail`, 0453), le change à la version lue
(`public.change_un_produit`, `If-Match`), le dit « Fini » (`public.fini_un_produit` : il quitte le stock,
gardé 24 h dans `product_finish`) et annule ce « Fini » dans les 30 s (`public.annule_un_fini` : il revient
avec son identifiant). Le produit ou le « Fini » d'un autre foyer se lit comme un inconnu : `404`, sans rien
révéler.
"""

from collections.abc import Collection, Mapping
from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from popote_api.api.food_index import FOOD_INDEXES
from popote_api.api.frigo import ETAG_200
from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    etag_de_contenu,
    etag_de_version,
    exige_une_version,
    repond_ou_304,
)
from popote_api.domain.recipes.food_recognition import FoodIndex, recognize
from popote_api.domain.recipes.quantity import SURE_CONFIDENCE
from popote_api.errors import AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.frigo import Places
from popote_api.schemas.produits import (
    Item,
    NewProduct,
    ProblemeDeProduitPerime,
    ProblemeDeStock,
    ProductChange,
    ProductChanged,
    ProductDetail,
    ProductFinish,
    ProductFinishCancelled,
    ProductFinished,
    StockBatch,
    StockBatchDone,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(tags=["frigo"], route_class=RouteIdempotente)

WRITE_BATCH: Final[LiteralString] = "select public.range_des_produits(%s, %s) as result"
READ_PRODUCT: Final[LiteralString] = "select public.produit_detail(%s) as result"
WRITE_CHANGE: Final[LiteralString] = "select public.change_un_produit(%s, %s, %s) as result"
WRITE_FINISH: Final[LiteralString] = "select public.fini_un_produit(%s, %s) as result"
WRITE_CANCEL: Final[LiteralString] = "select public.annule_un_fini(%s) as result"
UNKNOWN_PRODUCT: Final = "Ce produit n'existe pas."
# Le statut rendu par la base : le statut HTTP, le texte. Le code est le statut.
REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    "aucun_foyer": (403, AUCUN_FOYER),
    "donnees_invalides": (422, "Certaines données ne sont pas valides."),
    "identifiant_deja_utilise": (409, "Cet identifiant est déjà pris."),
    "produit_change": (409, "Un produit a changé entre-temps. Voici le frigo à jour."),
    "produit_introuvable": (404, UNKNOWN_PRODUCT),
    "recongelation_interdite": (409, "Un produit décongelé ne retourne pas au congélateur."),
    "reglement_introuvable": (404, "Ce « Fini » n'existe pas."),
    "annulation_trop_tard": (409, "Il est trop tard pour annuler."),
}


@router.post(
    "/stock-batches",
    operation_id="store_stock_batch",
    summary="Ranger un lot : des plats tout prêts, des produits, des changements de stock",
    description=(
        "Tout ou rien, 1 à 50 lignes. Un plat tout prêt devient ses parts achetées ; un produit est rangé "
        "au frigo, au congélateur ou au placard ; un changement de stock porte la version lue du produit, "
        "et la base recalcule l'avant et l'après (`changes`). Un produit tombé à zéro quitte le stock et "
        "revient dans `shopping_offers`. La réponse porte les trois lieux et la porte relus. Le même `id` "
        "renvoyé ne range rien de plus (`200`, `already_done`)."
    ),
    status_code=201,
    response_model=StockBatchDone,
    responses={
        201: {"description": "Le lot est rangé."},
        200: {"model": StockBatchDone, "description": "Déjà fait : rien n'a changé."},
        409: {
            "model": ProblemeDeStock,
            "description": (
                "Un produit a changé depuis la lecture, ou n'est pas du foyer (`produit_change`, avec les "
                "lieux relus) ; identifiant pris (`identifiant_deja_utilise`) ; ou un envoi en cours "
                "(`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def store_stock_batch(body: StockBatch, response: Response, member: PersonneDuFoyer) -> StockBatchDone:
    foods = None
    if any(isinstance(item, NewProduct) for item in body.items):
        foods = await FOOD_INDEXES.current(member.personne.curseur)
    items = Jsonb([_stored(item, foods) for item in body.items])
    result = await _call(member, WRITE_BATCH, (body.id, items))
    if result["outcome"] == "already_done":
        response.status_code = 200
    return StockBatchDone.model_validate(result)


def _stored(item: Item, foods: FoodIndex | None) -> dict[str, Any]:
    """Un produit porte l'aliment que son nom nomme sûrement, ou aucun : la liste de courses compte le stock
    par aliment, et un produit sans aliment n'y couvre jamais rien."""
    stored = item.model_dump(mode="json")
    if isinstance(item, NewProduct) and foods is not None:
        found = recognize(item.label, foods)
        stored["food_id"] = None
        if found is not None and found.confidence >= SURE_CONFIDENCE:
            stored["food_id"] = str(found.food_id)
    return stored


@router.get(
    "/products/{product_id}",
    operation_id="get_product",
    summary="La feuille d'un produit",
    description=(
        "Le produit du frigo, du congélateur ou du placard : quantité, unité, date, « à vérifier » "
        "(`to_check` : sa date est passée, jamais « à jeter ») et s'il peut aller au congélateur "
        "(`freezable`). `version` est celle que `PATCH` demande dans `If-Match`. `404` pour un produit "
        "inconnu ou d'un autre foyer."
    ),
    response_model=ProductDetail,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**ETAG_200, **reponses_erreur(400, 403, 404, 412, 422)},
)
async def read_product(request: Request, member: PersonneDuFoyer, product_id: UUID) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_PRODUCT, (product_id,))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if row["result"] is None:
        raise Probleme(404, "produit_introuvable", UNKNOWN_PRODUCT)
    # `to_check` change avec le jour, pas la version : l'étiquette est celle du contenu.
    body = ProductDetail.model_validate(row["result"]).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.patch(
    "/products/{product_id}",
    operation_id="update_product",
    summary="Changer le nom, la quantité, l'unité, le lieu ou la date d'un produit",
    description=(
        "Seuls les champs donnés changent ; `null` efface la quantité, l'unité ou la date, jamais le nom. "
        '`If-Match: "v<version>"` (la `version` de la feuille ou du frigo) ; version périmée : `412` avec '
        "le produit à jour (`current`). Un produit décongelé ne retourne pas au congélateur "
        "(`409 recongelation_interdite`) ; une unité sans quantité : `422 donnees_invalides`. La réponse "
        "porte la feuille, les trois lieux et la porte relus."
    ),
    response_model=ProductChanged,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        412: {"model": ProblemeDeProduitPerime, "description": "Le produit a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def update_product(
    product_id: UUID, body: ProductChange, request: Request, response: Response, member: PersonneDuFoyer
) -> ProductChanged:
    version = exige_une_version(request)
    changes = Jsonb(body.model_dump(mode="json", include=body.model_fields_set))
    result = await _call(member, WRITE_CHANGE, (product_id, version, changes), answered={"version_perimee"})
    if result["status"] == "version_perimee":
        current = ProductDetail.model_validate(result["product"])
        raise Probleme(
            412,
            "precondition_echouee",
            "Ce produit a changé depuis que tu l'as lu : relis-le avant de réessayer.",
            headers={"ETag": etag_de_version(current.version)},
            extensions={"current": current.model_dump(mode="json")},
        )
    changed = ProductChanged.model_validate(result)
    response.headers["ETag"] = etag_de_version(changed.product.version)
    return changed


@router.post(
    "/products/{product_id}/finishes",
    operation_id="finish_product",
    summary="« Fini » : le produit quitte le stock",
    description=(
        "Le produit quitte le frigo, le congélateur ou le placard ; « Annuler » le remet jusqu'à "
        "`undo_until` (30 s). La réponse propose la liste de courses (`shopping_offer`) et porte les trois "
        "lieux et la porte relus. Le même `id` renvoyé ne refait rien (`200`, `already_done`) ; pris pour "
        "un autre produit : `409 identifiant_deja_utilise`."
    ),
    status_code=201,
    response_model=ProductFinished,
    responses={
        201: {"description": "Le produit est fini."},
        200: {"model": ProductFinished, "description": "Déjà fait : rien n'a changé."},
        **reponses_erreur(403, 404, 409, 422),
    },
)
async def finish_product(
    product_id: UUID, body: ProductFinish, response: Response, member: PersonneDuFoyer
) -> ProductFinished:
    result = await _call(member, WRITE_FINISH, (body.id, product_id))
    if result["outcome"] == "already_done":
        response.status_code = 200
    return ProductFinished.model_validate(result)


@router.post(
    "/product-finishes/{finish_id}/cancellations",
    operation_id="cancel_product_finish",
    summary="Annuler un « Fini »",
    description=(
        "Jusqu'à son `undo_until` (30 s à l'heure de la base), le produit revient tel qu'il était, avec son "
        "identifiant et une version de plus. Rejouée : la même réponse. Au-delà : "
        "`409 annulation_trop_tard` ; le « Fini » d'un autre foyer : `404 reglement_introuvable`."
    ),
    response_model=ProductFinishCancelled,
    responses=reponses_erreur(403, 404, 409),
)
async def cancel_product_finish(finish_id: UUID, member: PersonneDuFoyer) -> ProductFinishCancelled:
    return ProductFinishCancelled.model_validate(await _call(member, WRITE_CANCEL, (finish_id,)))


async def _call(
    member: MembreDuFoyer,
    query: LiteralString,
    params: tuple[object, ...],
    *,
    answered: Collection[str] = (),
) -> dict[str, Any]:
    """Le résultat de la fonction ; un refus est levé, sauf ceux que la route rend elle-même (`answered`)."""
    cursor = member.personne.curseur
    await cursor.execute(query, params)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] != "ok" and result["status"] not in answered:
        raise _refusal(result)
    return result


def _refusal(result: Mapping[str, object]) -> Probleme:
    status = str(result["status"])
    if status not in REFUSALS:
        msg = f"Statut inattendu de la base : {status}."
        raise RuntimeError(msg)
    http, detail = REFUSALS[status]
    extensions = None
    if "places" in result:
        extensions = {"places": Places.model_validate(result["places"]).model_dump(mode="json")}
    return Probleme(http, status, detail, extensions=extensions)
