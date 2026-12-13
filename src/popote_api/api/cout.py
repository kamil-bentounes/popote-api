"""Le coût d'une session par la banque (spec Cuisiner § 13 ; K15).

Après les courses, la liste demande pour chaque opération rangée « Courses » par le Budget (trois au plus) si
c'étaient ces courses-là : `GET /api/v1/cooking-sessions/{id}/cost-candidates` les rend, « Oui » les rattache
(`POST …/cost-links`), « Non » les sort de la question de cette session (`POST …/cost-links/refusals`) ;
`GET …/cost` rend les courses par part. Les fonctions de la migration 0384 décident de tout ; ces routes ne
font que traduire leurs statuts. Le poste « Courses » du Budget n'est jamais écrit ici.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Response

from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.cout import (
    CostCandidates,
    CostLinkRequest,
    CostRefusal,
    LinkedOperation,
    SessionCost,
    SessionsToChoose,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

CANDIDATES: Final[LiteralString] = "select public.cuisiner_candidats_au_cout(%s) as result"
COST: Final[LiteralString] = "select public.cuisiner_cout_de_la_session(%s) as result"
LINK: Final[LiteralString] = "select public.cuisiner_rattache_une_operation(%s, %s, %s) as result"
REFUSE: Final[LiteralString] = "select public.cuisiner_refuse_une_operation(%s, %s) as result"

SessionId = Annotated[UUID, Path(alias="id")]

REFUSALS: Final[dict[str, tuple[int, str]]] = {
    "session_introuvable": (404, "Cette session n'existe pas."),
    "operation_introuvable": (404, "Cette opération n'est pas une course proposée à cette session."),
    "operation_deja_rattachee": (409, "Cette opération est déjà rattachée à une autre session."),
    "session_etat_incompatible": (409, "Cette session est annulée : elle n'a pas de coût."),
    "session_a_preciser": (409, "D'autres sessions couraient le jour de cet achat : laquelle était-ce ?"),
}


async def _call(
    member: PersonneDuFoyer, query: LiteralString, parameters: tuple[object, ...]
) -> dict[str, Any]:
    """Le résultat de la fonction s'il est `ok` ; sinon le refus qu'il nomme."""
    cursor = member.personne.curseur
    await cursor.execute(query, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    status = result.pop("status")
    if status == "ok":
        return result
    if status == "aucun_foyer":
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    if status not in REFUSALS:
        msg = f"Statut inattendu de la base : {status}."
        raise RuntimeError(msg)
    http_status, detail = REFUSALS[status]
    raise Probleme(http_status, status, detail, extensions=result or None)


@router.get(
    "/{id}/cost-candidates",
    operation_id="list_cost_candidates",
    summary="Lire les opérations « Courses » à rattacher à une session",
    description=(
        "Les opérations que le Budget range « Courses », depuis le menu validé de la session, sans celles "
        "déjà rattachées ni celles que la session a refusées : trois au plus, les plus récentes d'abord. "
        "Vide tant que le Budget n'est pas branché, et pour une session annulée. Une session d'un autre "
        "foyer est un `404`."
    ),
    response_model=CostCandidates,
    responses=reponses_erreur(403, 404, 422),
)
async def list_cost_candidates(member: PersonneDuFoyer, session_id: SessionId) -> CostCandidates:
    return CostCandidates.model_validate(await _call(member, CANDIDATES, (session_id,)))


@router.post(
    "/{id}/cost-links",
    operation_id="link_cost_operation",
    summary="Dire « Oui » : rattacher une opération à une session",
    description=(
        "L'opération doit être proposée à la session de l'URL. Une opération n'est rattachée qu'à une "
        "session : `409 operation_deja_rattachee` si elle l'est à une autre (la même : `200`, rien de plus "
        "n'est écrit). Si d'autres sessions couraient le jour de l'achat, `409 session_a_preciser` les liste "
        "avec `sessions` ; l'écran demande laquelle et rappelle avec `session_id`. Rend les courses par part "
        "de la session retenue. Une opération inconnue ou hors des propositions : `404 "
        "operation_introuvable` ; une session annulée : `409 session_etat_incompatible`."
    ),
    response_model=LinkedOperation,
    responses={
        409: {
            "model": SessionsToChoose,
            "description": "Déjà rattachée (`operation_deja_rattachee`), session annulée "
            "(`session_etat_incompatible`) ou à préciser (`session_a_preciser`, avec `sessions`).",
        },
        **reponses_erreur(400, 403, 404, 422, 428),
    },
)
async def link_cost_operation(
    member: PersonneDuFoyer, session_id: SessionId, link: CostLinkRequest
) -> LinkedOperation:
    result = await _call(member, LINK, (session_id, link.operation_id, link.session_id))
    linked_to = result.pop("session_id")
    return LinkedOperation(session_id=linked_to, cost=SessionCost.model_validate(result))


@router.post(
    "/{id}/cost-links/refusals",
    operation_id="refuse_cost_operation",
    summary="Dire « Non » : ce n'étaient pas les courses de cette session",
    description=(
        "L'opération sort de la question de cette session seulement ; dite deux fois, rien de plus. Une "
        "opération inconnue du Budget : `404 operation_introuvable`."
    ),
    status_code=204,
    response_class=Response,
    responses={
        204: {"description": "L'opération n'est plus proposée à cette session."},
        **reponses_erreur(400, 403, 404, 422, 428),
    },
)
async def refuse_cost_operation(
    member: PersonneDuFoyer, session_id: SessionId, refusal: CostRefusal
) -> Response:
    await _call(member, REFUSE, (session_id, refusal.operation_id))
    return Response(status_code=204)


@router.get(
    "/{id}/cost",
    operation_id="read_session_cost",
    summary="Lire les courses par part d'une session",
    description=(
        "Ce qui a été payé (les opérations rattachées) ÷ les parts retenues des recettes gardées, arrondi au "
        "centime. Sans opération rattachée, `cents_per_part` est nul. Une session d'un autre foyer est un "
        "`404`."
    ),
    response_model=SessionCost,
    responses=reponses_erreur(403, 404, 422),
)
async def read_session_cost(member: PersonneDuFoyer, session_id: SessionId) -> SessionCost:
    return SessionCost.model_validate(await _call(member, COST, (session_id,)))
