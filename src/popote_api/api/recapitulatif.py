"""`POST /api/v1/stock-recaps` : « Ranger » en une phrase (S10, W18b).

Popote lit la phrase et en tire un brouillon ; le serveur y rapproche « Nos produits » et le stock du foyer,
puis rend le récapitulatif (`schemas.recapitulatif`). Rien n'est écrit : la personne corrige le récapitulatif,
puis l'envoie à `POST /stock-batches`, qui recalcule et borne tout. Le modèle se lit hors de toute
transaction (`RouteSansTransaction`) : la base n'est tenue que le temps de dire si Popote est disponible, puis
de rapprocher les noms.
"""

from datetime import datetime
from typing import Any, Final, LiteralString, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import TypeAdapter

from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Base
from popote_api.schemas.habitudes import PopoteResting
from popote_api.schemas.recapitulatif import (
    RECAP_ITEMS_MAX,
    KnownProduct,
    Matches,
    RecapDraft,
    StockLine,
    StockRecap,
    StockRecapRequest,
    recap_of,
)
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

router = APIRouter(tags=["frigo"], route_class=RouteSansTransaction)

AVAILABILITY: Final[LiteralString] = "select public.popote_disponible_pour_moi() as result"
MATCH: Final[LiteralString] = "select public.rapproche_un_rangement(%s) as result"
INSTANT: Final = TypeAdapter(datetime | None)

CANNOT_READ: Final = "Je ne peux pas lire ta phrase pour le moment : réessaie plus tard."
RESTING: Final = "Popote se repose : elle ne peut pas lire ta phrase pour l'instant."


class StockRecapReader(Protocol):
    async def read(
        self, text: str, *, household_id: UUID, person_id: UUID, recap_id: UUID
    ) -> RecapDraft | None:
        """Le brouillon que le modèle tire de `text`, ou rien s'il n'a pas pu le lire (panne, délai, sortie
        refusée). Le lecteur tient son échéance sous le délai de la requête."""
        ...


@router.post(
    "/stock-recaps",
    operation_id="create_stock_recap",
    summary="Ranger : lire une phrase",
    description=(
        "Ce que Popote comprend d'une phrase (« j'ai rangé 4 yaourts et il reste 200 g de café ») : "
        "des plats tout prêts, des produits et des changements de stock, sans rien écrire. Le serveur "
        "dit seul ce qui est « connu » (le nom est dans Nos produits, dont un plat prend alors les "
        "valeurs) et, pour un changement de stock, quel produit du lieu et ce qu'il en reste "
        "(`before`), lus dans le foyer ; une quantité hors bornes revient nulle (« Combien ? »). "
        "Au-delà de 30 lignes, les 30 premières et `truncated`. `id` est tiré par le client ; une "
        "même phrase envoyée deux fois est lue deux fois. `409 popote_au_repos` (avec `back_at`) "
        "quand Popote se repose ; `503 lecture_indisponible` quand elle ne peut pas lire la phrase."
    ),
    response_model=StockRecap,
    responses={
        409: {"model": PopoteResting, "description": "Popote se repose (`popote_au_repos`)."},
        **reponses_erreur(403, 422, 503),
    },
)
async def create_stock_recap(
    body: StockRecapRequest, request: Request, person: PersonneDeLaSession
) -> StockRecap:
    reader: StockRecapReader | None = request.app.state.stock_recap_reader
    if reader is None:
        raise Probleme(503, "lecture_indisponible", CANNOT_READ)
    base: Base = request.app.state.base
    household_id = await _available_household(base, person.id)
    draft = await reader.read(body.text, household_id=household_id, person_id=person.id, recap_id=body.id)
    if draft is None:
        raise Probleme(503, "lecture_indisponible", CANNOT_READ)
    return recap_of(draft, await _matches(base, person.id, draft))


async def _available_household(base: Base, person_id: UUID) -> UUID:
    result = await _call(base, person_id, AVAILABILITY)
    match result["status"]:
        case "ok":
            return UUID(result["household_id"])
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case "popote_au_repos":
            # Le même instant que `popote.back_at` de `/me/today`, écrit de la même façon.
            back_at = INSTANT.dump_python(INSTANT.validate_python(result["back_at"]), mode="json")
            raise Probleme(409, "popote_au_repos", RESTING, extensions={"back_at": back_at})
        case status:
            msg = f"Statut inattendu de la base : {status}."
            raise RuntimeError(msg)


async def _matches(base: Base, person_id: UUID, draft: RecapDraft) -> Matches:
    names = sorted(
        {item.label if item.type == "dish" else item.name for item in draft.items[:RECAP_ITEMS_MAX]}
    )
    result = await _call(base, person_id, MATCH, names)
    return Matches(
        products={
            row["name"]: KnownProduct(kcal=row["kcal"], protein=row["protein"]) for row in result["products"]
        },
        stock={
            (row["name"], row["place"]): StockLine(
                product_id=UUID(row["product_id"]),
                version=row["version"],
                quantity=row["quantity"],
                unit=row["unit"],
            )
            for row in result["stock"]
        },
    )


async def _call(base: Base, person_id: UUID, query: LiteralString, *parameters: object) -> dict[str, Any]:
    async with base.personne(person_id) as cursor:
        await cursor.execute(query, parameters)
        row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    return result
