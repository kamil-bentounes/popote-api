"""`/api/v1/threads` : les fils de l'assistant de la personne (plan socle 0.5 IA, I9a), et leurs tours (I9b).
Les blocs d'un fil se valident et se corrigent dans `thread_blocks.py` (I13b).

Un fil est à une personne et à son foyer : un autre membre, un autre foyer ou un fil échu le voient
introuvable (`404`), jamais interdit. La création et l'effacement passent par les fonctions de la base
(`ia/fil.py`), qui tiennent le foyer puis la personne ; les lectures se font sous la RLS de la personne. Les
messages viennent du dernier tour complet : un tour en cours ou coupé n'y laisse rien, et seuls les champs du
contrat sortent de l'état du graphe. Un bloc en attente que le repas a dépassé (`a_recomposer`) est
recomposé avant d'être lu : la personne ne voit jamais un récapitulatif qu'elle ne peut plus valider.

Un tour (`POST /threads/{id}/messages`) répond en flux SSE (`ia/sse.py`) ; son `turn_id` le rend idempotent
par la base (`ia_tour`), d'où un routeur sans `RouteIdempotente`.
"""

import hashlib
import json
from collections.abc import Mapping
from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from psycopg import sql

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import Probleme, reponses_erreur
from popote_api.ia import fil, limite, recomposition, sse
from popote_api.ia.assistant import Assistant
from popote_api.ia.graphes.etat import MealTarget, TurnContext
from popote_api.ia.memoire import Generation, Memory
from popote_api.ia.outils.ecrans import Viewer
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
    MAX_MESSAGE_LENGTH,
    CreatedThread,
    LastTurn,
    Thread,
    ThreadMessage,
    ThreadSummary,
    TurnReply,
    TurnRequest,
    TurnState,
    block_from_row,
)
from popote_api.security.debit import limite_des_tours
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/threads", tags=["assistant"], route_class=RouteIdempotente)
turn_router = APIRouter(prefix="/threads", tags=["assistant"])

THREAD_ORDER: Final = Tri(nom="fils", cle="derniere_activite", type_cle="instant", descendant=True)

_TURN_STATES: Final[dict[str, TurnState]] = {
    "en_cours": "running",
    "fini": "finished",
    "interrompu": "interrupted",
}

# Les colonnes que `block_from_row` lit, nommées comme `to_jsonb(ia_bloc)` les rend ; une attente dont
# minuit est passé se lit échue, comme la base la passera.
BLOCK_COLUMNS: Final = sql.SQL(
    "id, fil_id, version, genre, jour_bloc, expire_a, charge, valide_possible, a_recomposer,"
    " case when etat = 'attente' and expire_a <= public.maintenant() then 'expire' else etat end as etat"
)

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
    responses={
        201: {
            "description": "Le fil est créé.",
            "headers": {"Location": {"description": "Le fil, à lire.", "schema": {"type": "string"}}},
        },
        **reponses_erreur(403, 409, 503),
    },
)
async def create_thread(request: Request, member: PersonneDuFoyer, response: Response) -> CreatedThread:
    await _require_the_assistant_on(member.personne.curseur)
    thread = await fil.create_thread(
        request.app.state.base, household=member.foyer, person=member.personne.id
    )
    response.headers["Location"] = request.url_for("get_thread", id=thread).path
    return CreatedThread(id=thread)


async def _require_the_assistant_on(cursor: Curseur) -> None:
    await cursor.execute(
        "select coalesce((select (value->>'enabled')::boolean from public.instance_setting"
        " where key = 'assistant_actif'), false) as enabled"
    )
    setting = await cursor.fetchone()
    if setting is None or not setting["enabled"]:
        raise _assistant_unavailable()


async def _require_popote_available(cursor: Curseur) -> None:
    """Le verdict de P9 avant tout tour : la chaîne de réponse entière fermée, le kill switch compris."""
    reading = await limite.read(cursor)
    if reading.limit.available:
        return
    if reading.seconds_to_back is None:
        raise _assistant_unavailable()
    raise Probleme(
        429,
        "limite_assistant",
        "Popote se repose ; elle revient à l'heure dite.",
        headers={"Retry-After": str(reading.seconds_to_back)},
        extensions=reading.limit.model_dump(mode="json", include={"cause", "back_at"}),
    )


def _assistant_unavailable() -> Probleme:
    return Probleme(503, "assistant_indisponible", "L'assistant est en pause pour le moment.")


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
    return [ThreadMessage.kept(message) for message in values.get("messages", ())]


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
    block = await _last_block(cursor, id)
    if block is not None and block["etat"] == "attente" and block["a_recomposer"] is not None:
        await recomposition.recompose_block(
            request.app.state.base, household=member.foyer, person=member.personne.id, block=block
        )
        # Recomposé ici ou par une autre lecture, il est relu tel que la base le garde.
        block = await _last_block(cursor, id)
    await cursor.execute(
        "select etat, issue from public.ia_tour where fil_id = %s order by cree_le desc, id desc limit 1",
        (id,),
    )
    turn = await cursor.fetchone()
    last_block = None if block is None else block_from_row(block)
    return Thread(
        id=id,
        messages=messages,
        pending_block=last_block if last_block is not None and last_block.state == "pending" else None,
        last_block=last_block,
        last_turn=None if turn is None else LastTurn(state=_TURN_STATES[turn["etat"]], issue=turn["issue"]),
    )


async def _last_block(cursor: Curseur, thread: UUID) -> dict[str, Any] | None:
    """Le dernier bloc du fil : celui qui attend, s'il y en a un, puisqu'un bloc neuf abandonne l'ancien."""
    await cursor.execute(
        sql.SQL(
            "select {columns} from public.ia_bloc where fil_id = %s order by cree_le desc, id desc limit 1"
        ).format(columns=BLOCK_COLUMNS),
        (thread,),
    )
    return await cursor.fetchone()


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


async def _turn_limit(request: Request, member: PersonneDuFoyer) -> MembreDuFoyer:
    await limite_des_tours(request, str(member.personne.id))
    return member


async def session_facts(member: MembreDuFoyer) -> Mapping[str, Any]:
    """Les prénoms et le jour, lus sous la RLS de la personne avant d'ouvrir le tour. Un prénom vide n'est
    pas un prénom."""
    await member.personne.curseur.execute(
        "select nullif(btrim(p.display_name), '') as name, o.id as other_member,"
        " nullif(btrim(o.display_name), '') as other_name, public.aujourdhui() as today"
        " from public.user_profile p"
        " left join public.user_profile o on o.household_id = p.household_id and o.id <> p.id"
        " where p.id = auth.uid() and p.household_id = %s",
        (member.foyer,),
    )
    row = await member.personne.curseur.fetchone()
    if row is None:
        raise RuntimeError("la personne d'une session du foyer a toujours son profil")
    return row


def turn_context(
    request: Request,
    member: MembreDuFoyer,
    facts: Mapping[str, Any],
    *,
    thread: UUID,
    turn: UUID,
    token: UUID,
    target: MealTarget | None,
    target_person: UUID | None = None,
) -> TurnContext:
    return TurnContext(
        thread=thread,
        turn=turn,
        person=member.personne.id,
        household=member.foyer,
        viewer=Viewer(
            household=member.foyer, is_owner=member.role == "owner", other_member=facts["other_member"]
        ),
        member_names=tuple(name for name in (facts["name"], facts["other_name"]) if name is not None),
        other_member_name=facts["other_name"],
        today=facts["today"],
        started_at=request.app.state.horloge(),
        token=token,
        target=target,
        target_person=target_person,
    )


def _target_person(person: UUID | None, member: MembreDuFoyer, facts: Mapping[str, Any]) -> UUID | None:
    """L'autre membre du foyer que l'écran vise, nul pour la personne elle-même ; tout autre : introuvable,
    comme `POST /members/{person_id}/meal-entries`."""
    if person is None or person == member.personne.id:
        return None
    if person != facts["other_member"]:
        raise Probleme(404, "introuvable", "Cette personne n'est pas de ton foyer.")
    return person


def _fingerprint(body: TurnRequest) -> str:
    """Le corps sans `turn_id`, en JSON canonique : le même tour renvoyé autrement est refusé. Une cible sans
    `person_id` garde l'empreinte d'avant ce champ : un tour renvoyé à travers la mise en ligne se reprend."""
    content = body.model_dump(mode="json", exclude={"turn_id"})
    if body.target is not None and body.target.person_id is None:
        del content["target"]["person_id"]
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@turn_router.post(
    "/{id}/messages",
    operation_id="send_thread_message",
    summary="Un tour de l'assistant, en flux",
    description=(
        "Rend `text/event-stream` : `fil` (`turn_id`), `etat` (`pense`, puis `outil` avec les noms des "
        "outils lus), `texte` (les segments de la réponse), `limite` (`back_at`) quand l'assistant se "
        "repose, puis `fin`, le `TurnReply`. `erreur` (`issue` : `panne`, `delai`, `fil_perdu`) clôt un "
        "tour sans réponse ; le tour suivant reprend son message. Un commentaire `: battement` passe "
        "toutes les 15 s. Le même `turn_id` avec le même corps rend la réponse gardée en JSON (`200`), "
        "sans rappeler de modèle ; avec un autre corps : `422 cle_idempotence_reutilisee`. Un tour en "
        f"cours sur le fil : `409 fil_occupe`. Un message de plus de {MAX_MESSAGE_LENGTH} caractères : "
        "`422 message_trop_long`. 8 tours par minute et par personne : au-delà, `429 trop_de_requetes`. "
        "Toute la chaîne de réponse au repos (`GET /assistant/limite` en `rest`) : `429 limite_assistant`, "
        "avec `Retry-After`, `cause` et `back_at`. L'assistant en pause, sans modèle ou sans heure de retour "
        "connue : `503 assistant_indisponible`. Un fil d'un autre, d'un autre foyer ou échu : "
        "`404 fil_introuvable` ; une cible pour une personne hors du foyer (`target.person_id`) : "
        "`404 introuvable`, sans ouvrir de tour."
    ),
    response_model=None,
    responses={
        200: {
            "model": TurnReply,
            "description": "Le flux du tour, ou la réponse gardée d'un tour déjà fini.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **reponses_erreur(403, 404, 409, 413, 422, 429, 503),
    },
)
async def send_message(
    request: Request,
    member: Annotated[MembreDuFoyer, Depends(_turn_limit, scope="function")],
    id: UUID,
    body: TurnRequest,
) -> Response:
    if len(body.text) > MAX_MESSAGE_LENGTH:
        raise Probleme(
            422, "message_trop_long", f"Un message tient en {MAX_MESSAGE_LENGTH} caractères au plus."
        )
    await _require_popote_available(member.personne.curseur)
    assistant: Assistant | None = request.app.state.assistant
    if assistant is None:
        raise _assistant_unavailable()
    facts = await session_facts(member)
    target = body.target
    target_person = None if target is None else _target_person(target.person_id, member, facts)
    base = request.app.state.base
    memory = Memory.of(base)
    opened = await fil.open_turn(
        base,
        memory,
        household=member.foyer,
        person=member.personne.id,
        thread=id,
        turn=body.turn_id,
        fingerprint=_fingerprint(body),
        text=body.text,
    )
    if isinstance(opened, fil.Replay):
        return JSONResponse(opened.response)
    # Le repas de l'écran, dit par le client : la lecture du plat prévu et la validation le vérifient.
    context = turn_context(
        request,
        member,
        facts,
        thread=id,
        turn=opened.turn,
        token=opened.token,
        target=None
        if target is None
        else MealTarget(day=target.day, meal=target.meal, portion_id=target.portion_id),
        target_person=target_person,
    )
    return sse.TurnStream(
        sse.TurnRun(
            base=base,
            memory=memory,
            turn=opened,
            graph=assistant.thread_graph(base, memory),
            graph_input={"demand": body.text, "resumed": opened.resumed_text},
            context=context,
        )
    )
