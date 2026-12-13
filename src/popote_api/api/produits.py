"""Ranger des produits (plan « Semaine et Frigo », W16a, S10 à S12 ; spec § 4.7, § 11).

`POST /stock-batches` écrit un lot validé, tout ou rien, par `public.range_des_produits` (0452) : des plats
tout prêts (des parts achetées), des produits, et des changements de stock dont la base recalcule l'avant et
l'après. C'est la même route pour « Ranger » à la main (S10), après une photo (S11) et pour le bloc
`rangement` de Popote (S13).

Le lot se rejoue à trois niveaux : la même `Idempotency-Key` rend la même réponse (`RouteIdempotente`), le
même `id` ne range rien de plus (`already_done`), un plat ou un produit dont l'identifiant existe déjà refuse
le lot. Un produit d'un autre foyer se lit comme un produit changé, sans rien en révéler.
"""

from collections.abc import Mapping
from typing import Final, LiteralString

from fastapi import APIRouter, Response
from psycopg.types.json import Jsonb

from popote_api.errors import AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.frigo import Places
from popote_api.schemas.produits import ProblemeDeStock, StockBatch, StockBatchDone
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(tags=["frigo"], route_class=RouteIdempotente)

WRITE_BATCH: Final[LiteralString] = "select public.range_des_produits(%s, %s) as result"
# Le statut rendu par la base : le statut HTTP, le texte. Le code est le statut.
REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    "aucun_foyer": (403, AUCUN_FOYER),
    "donnees_invalides": (422, "Certaines données ne sont pas valides."),
    "identifiant_deja_utilise": (409, "Cet identifiant est déjà pris."),
    "produit_change": (409, "Un produit a changé entre-temps. Voici le frigo à jour."),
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
    items = Jsonb([item.model_dump(mode="json") for item in body.items])
    cursor = member.personne.curseur
    await cursor.execute(WRITE_BATCH, (body.id, items))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result = row["result"]
    if result["status"] != "ok":
        raise _refusal(result)
    if result["outcome"] == "already_done":
        response.status_code = 200
    return StockBatchDone.model_validate(result)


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
