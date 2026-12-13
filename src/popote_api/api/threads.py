"""`/api/v1/threads` : les fils de l'assistant de la personne (plan socle 0.5 IA, I9a).

Un fil est à une personne et à son foyer : un autre membre, un autre foyer ou un fil échu le voient
introuvable (`404`), jamais interdit. La création et l'effacement passent par les fonctions de la base
(`ia/fil.py`), qui tiennent le foyer puis la personne ; les lectures se font sous la RLS de la personne. Les
messages viennent du dernier tour complet : un tour en cours ou coupé n'y laisse rien, et seuls les champs du
contrat sortent de l'état du graphe.
"""

from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from psycopg import sql

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import Probleme, reponses_erreur
from popote_api.ia import fil
from popote_api.ia.memoire import Generation, Memory
from popote_api.infra.db import Curseur
from popote_api.pagination import (
    Page,
    Parametres,
    Position,
    Tri,
    clause_apres,
    construit_page,
    lire_curseur,
    ordre,
    parametres_de_page,
)
from popote_api.schemas.assistant import (
    CreatedThread,
    LastTurn,
    PendingBlock,
    Thread,
    ThreadMessage,
    ThreadSummary,
    TurnState,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/threads", tags=["assistant"], route_class=RouteIdempotente)

THREAD_ORDER: Final = Tri(nom="fils", cle="derniere_activite", type_cle="instant", descendant=True)

_TURN_STATES: Final[dict[str, TurnState]] = {
    "en_cours": "running",
    "fini": "finished",
    "interrompu": "interrupted",
}

_ETAG_RESPONSE: Final[dict[int | str, dict[str, Any]]] = {
    200: {"headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}},
    304: REPONSE_304,
}


@router.post(
    "",
    operation_id="create_thread",
    summary="Commencer un fil",
    description=(
        "Un fil vit 30 jours après son dernier tour. Une personne a 50 fils non échus au plus : au-delà, "
        "`409 trop_de_fils`. L'assistant coupé : `503 assistant_indisponible`, aucun fil n'est créé."
    ),
    status_code=201,
    response_model=CreatedThread,
    responses=reponses_erreur(403, 409, 503),
)
async def create_thread(request: Request, member: PersonneDuFoyer) -> CreatedThread:
    await member.personne.curseur.execute(
        "select coalesce((select (value->>'enabled')::boolean from public.instance_setting"
        " where key = 'assistant_actif'), false) as enabled"
    )
    setting = await member.personne.curseur.fetchone()
    if setting is None or not setting["enabled"]:
        raise Probleme(503, "assistant_indisponible", "L'assistant est en pause pour le moment.")
    thread = await fil.create_thread(
        request.app.state.base, household=member.foyer, person=member.personne.id
    )
    return CreatedThread(id=thread)


@router.get(
    "",
    operation_id="list_threads",
    summary="Les fils de la personne",
    description=(
        "Les fils non échus de la personne dans son foyer, le dernier actif d'abord. Non mis en cache ; "
        "`ETag` pour les lectures conditionnelles."
    ),
    response_model=Page[ThreadSummary],
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**_ETAG_RESPONSE, **reponses_erreur(400, 403, 412, 422)},
)
async def list_threads(
    request: Request, member: PersonneDuFoyer, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Response:
    after, parameters = clause_apres(THREAD_ORDER, lire_curseur(THREAD_ORDER, page.cursor))
    query = sql.SQL(
        "select id, derniere_activite, expire_a,"
        " exists (select from public.ia_bloc b where b.fil_id = f.id and b.etat = 'attente'"
        "   and b.expire_a > public.maintenant()) as has_pending_block"
        " from public.ia_fil f where household_id = %s and expire_a > public.maintenant() and {after}"
        " order by {order} limit %s"
    ).format(after=after, order=ordre(THREAD_ORDER))
    await member.personne.curseur.execute(query, (member.foyer, *parameters, page.limit + 1))
    rows = await member.personne.curseur.fetchall()
    summaries = [
        ThreadSummary(
            id=row["id"],
            last_activity_at=row["derniere_activite"],
            expires_at=row["expire_a"],
            has_pending_block=row["has_pending_block"],
        )
        for row in rows
    ]
    positions = {row["id"]: Position(row["derniere_activite"], row["id"]) for row in rows}
    body = construit_page(summaries, page.limit, THREAD_ORDER, lambda summary: positions[summary.id])
    content = body.model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(content).body)), content)


async def _read_thread(cursor: Curseur, household: UUID, thread: UUID) -> dict[str, Any]:
    await cursor.execute(
        "select dernier_point_complet, dernier_point_generation from public.ia_fil"
        " where id = %s and household_id = %s and expire_a > public.maintenant()",
        (thread, household),
    )
    row = await cursor.fetchone()
    if row is None:
        raise fil.thread_not_found()
    return row


async def _messages(request: Request, cursor: Curseur, household: UUID, thread: UUID) -> list[ThreadMessage]:
    """Les messages du dernier point complet. Un tour qui finit entre la lecture du fil et celle de son point
    peut élaguer ce point : le fil est alors relu une fois, son nouveau point est complet."""
    row = await _read_thread(cursor, household, thread)
    if row["dernier_point_complet"] is None:
        return []
    memory = Memory.of(request.app.state.base)
    try:
        values = await memory.values_at(
            Generation(thread, row["dernier_point_generation"]), row["dernier_point_complet"]
        )
    except LookupError:
        row = await _read_thread(cursor, household, thread)
        values = await memory.values_at(
            Generation(thread, row["dernier_point_generation"]), row["dernier_point_complet"]
        )
    return [ThreadMessage.model_validate(message) for message in values.get("messages", ())]


@router.get(
    "/{id}",
    operation_id="get_thread",
    summary="Un fil : ses messages, son bloc en attente, son dernier tour",
    description=(
        "Les messages sont ceux du dernier tour complet. `last_turn` dit si un tour tourne encore ou a été "
        "coupé. Un fil d'un autre, d'un autre foyer ou échu : `404 fil_introuvable`."
    ),
    response_model=Thread,
    responses=reponses_erreur(403, 404, 422),
)
async def get_thread(request: Request, member: PersonneDuFoyer, id: UUID) -> Thread:
    cursor = member.personne.curseur
    messages = await _messages(request, cursor, member.foyer, id)
    await cursor.execute(
        "select id, version, genre, jour_bloc, expire_a, charge, valide_possible from public.ia_bloc"
        " where fil_id = %s and etat = 'attente' and expire_a > public.maintenant()",
        (id,),
    )
    block = await cursor.fetchone()
    await cursor.execute(
        "select etat, issue from public.ia_tour where fil_id = %s order by cree_le desc, id desc limit 1",
        (id,),
    )
    turn = await cursor.fetchone()
    return Thread(
        id=id,
        messages=messages,
        pending_block=None
        if block is None
        else PendingBlock(
            id=block["id"],
            version=block["version"],
            kind=block["genre"],
            day=block["jour_bloc"],
            expires_at=block["expire_a"],
            can_validate=block["valide_possible"],
            content=block["charge"],
        ),
        last_turn=None if turn is None else LastTurn(state=_TURN_STATES[turn["etat"]], issue=turn["issue"]),
    )


@router.delete(
    "/{id}",
    operation_id="delete_thread",
    summary="Effacer un fil",
    description=(
        "Efface le fil, ses tours, son bloc et tout ce que l'assistant en gardait. Un tour en cours sur ce "
        "fil s'arrête sans rien écrire. Un fil d'un autre, d'un autre foyer ou échu : `404 fil_introuvable`."
    ),
    status_code=204,
    response_class=Response,
    responses=reponses_erreur(403, 404, 422),
)
async def delete_thread(request: Request, member: PersonneDuFoyer, id: UUID) -> Response:
    await fil.delete_thread(
        request.app.state.base, household=member.foyer, person=member.personne.id, thread=id
    )
    return Response(status_code=204)
