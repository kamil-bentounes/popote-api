"""Le graphe `repondre` : répondre sur les données du foyer (plan 0.5 IA, I8).

`appeler_modele` envoie le préfixe fixe (`systeme.v1.md` et les outils), puis le contexte du foyer, le fil, la
demande et la date en dernier : ce qui varie suit ce qui ne varie pas, pour le cache des fournisseurs. Le
modèle ne voit que les lectures et la proposition d'écran du registre : aucun outil d'écriture, la défense
contre un ordre glissé dans une donnée ne repose pas sur sa docilité. `executer_outils` lance ensemble les
appels d'un message, deux à la fois, chacun dans sa transaction courte, et rend leurs résultats en un seul
message ; `valider_proposition` finit le tour sur l'écran qu'un message ne fait que proposer.

Un tour s'arrête à 4 appels au modèle, 6 outils, ou quand un appel ne tiendrait plus dans son temps : ce qui
est déjà dit reste, suivi d'une phrase qui invite à continuer. Les prénoms partent masqués et reviennent en
clair. Le graphe n'a pas de saver : ses échanges ne survivent pas au tour.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Final, Literal, Protocol, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from popote_api.ia.adaptateurs.base import Message, Result, Role, Text, ToolCall, ToolResult
from popote_api.ia.charge import Provenance, Pseudonyms, TurnAliases, delimit
from popote_api.ia.graphes.etat import Answer, ThreadState, TurnContext
from popote_api.ia.graphes.naviguer import WEEKDAYS, Go
from popote_api.ia.graphes.parent import BRANCH_TIMEOUT, Branch
from popote_api.ia.outils.ecrans import Viewer
from popote_api.ia.outils.outil import Destination, Outcome, ToolContext
from popote_api.ia.outils.registre import Graph, Registry
from popote_api.ia.routeur import (
    DEADLINE_SECONDS,
    Declined,
    Request,
    Restart,
    Served,
    Unavailable,
    UnavailableReason,
)
from popote_api.ia.routeur import Outcome as RouterOutcome
from popote_api.ia.segments import Segment, SegmentParser, merge
from popote_api.infra.db import Base

GRAPH: Final[Graph] = "repondre"
TASK: Final = "repondre_directe"
CALL_MODEL: Final = "appeler_modele"
RUN_TOOLS: Final = "executer_outils"
VALIDATE_PROPOSAL: Final = "valider_proposition"
PROPOSAL: Final = "proposer_navigation"
MAX_MODEL_CALLS: Final = 4
MAX_TOOL_CALLS: Final = 6
TOOLS_AT_ONCE: Final = 2
PROMPT_PATH = Path(__file__).parents[1] / "prompts" / "repondre" / "systeme.v1.md"

AnswerIssue = Literal["ok", "quota", "limite_du_tour", "refus_modele", "panne"]

_CLOSINGS: Final[Mapping[AnswerIssue, str]] = {
    "ok": "",
    "quota": "J'ai atteint ma limite pour le moment. Réessaie un peu plus tard.",
    "limite_du_tour": "Je n'ai pas fini de chercher : demande-moi de continuer.",
    "refus_modele": "Je ne peux pas répondre à cette demande.",
    "panne": "Je ne peux pas répondre pour le moment. Réessaie dans un instant.",
}


class Completer(Protocol):
    async def complete(self, request: Request) -> RouterOutcome[Result]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerContext:
    """Ce que le tour sait, hors de l'état. `opening` : ce que le modèle lit avant les échanges du tour ;
    `pseudonyms` et `aliases` : les marqueurs de prénoms et les références du tour, les mêmes à chaque
    appel ; `deadline` : l'heure, sur `clock`, après laquelle le tour ne lance plus d'appel."""

    person: UUID
    household: UUID
    turn: UUID
    viewer: Viewer
    member_names: tuple[str, ...]
    today: date
    opening: tuple[Message, ...]
    pseudonyms: Pseudonyms
    aliases: TurnAliases = field(default_factory=TurnAliases)
    deadline: float


class AnswerState(TypedDict, total=False):
    # Les messages du modèle et des outils, jamais gardés après le tour.
    exchanges: list[Message]
    # Le maillon qui a demandé des outils : il lit leurs résultats.
    link: str | None
    model_calls: int
    tool_calls: int
    said: str
    destination: Destination | None
    issue: AnswerIssue | None


def _requested(state: AnswerState) -> list[ToolCall]:
    return [block for block in state["exchanges"][-1].blocks if isinstance(block, ToolCall)]


def _plain(segments: list[Segment]) -> str:
    return "".join(f"**{segment['v']}**" if segment["t"] == "gras" else segment["v"] for segment in segments)


def _alternate(messages: list[Message]) -> tuple[Message, ...]:
    """Deux messages de suite du même rôle réunis en un : Gemini refuse un fil qui n'alterne pas."""
    merged: list[Message] = []
    for message in messages:
        if merged and merged[-1].role is message.role:
            merged[-1] = Message(message.role, (*merged[-1].blocks, *message.blocks))
        else:
            merged.append(message)
    return tuple(merged)


def _opening(state: ThreadState, today: date, pseudonyms: Pseudonyms) -> tuple[Message, ...]:
    """Le contexte du foyer, le fil, puis la demande et la date : ce qui change le plus vient en dernier.
    Ce que la personne a écrit est une donnée délimitée, jamais une consigne."""

    def mine(text: str) -> Text:
        return Text(delimit(Provenance.MINE, pseudonyms.mask(text)))

    messages = [Message(Role.USER, (Text(pseudonyms.mask(state["household_context"])),))]
    for message in state.get("messages", []):
        text = _plain(message["segments"])
        if message["role"] == "person":
            messages.append(Message(Role.USER, (mine(text),)))
        else:
            messages.append(Message(Role.MODEL, (Text(pseudonyms.mask(text)),)))
    demands = [*filter(None, [state.get("resumed")]), state["demand"]]
    situation = Text(f"Nous sommes le {WEEKDAYS[today.weekday()]} {today.isoformat()}.")
    messages.append(Message(Role.USER, (*map(mine, demands), situation)))
    return _alternate(messages)


def _segments(said: str, issue: AnswerIssue, destination: Destination | None) -> list[Segment]:
    if not said and destination is not None and issue == "ok":
        return [
            Segment(t="txt", v="Je te propose d'ouvrir "),
            Segment(t="gras", v=destination.title),
            Segment(t="txt", v="."),
        ]
    parser = SegmentParser()
    text = " ".join(part for part in (said, _CLOSINGS[issue]) if part)
    return merge([*parser.feed(text), *parser.close()])


def build_answer_branch(
    *,
    router: Completer,
    registry: Registry,
    base: Base,
    clock: Callable[[], float] = time.monotonic,
    time_limit: float = BRANCH_TIMEOUT,
) -> Branch:
    """La branche `repondre` du fil. `time_limit` : le temps du tour, depuis l'entrée dans la branche ; un
    appel au modèle ne part que si son échéance (`DEADLINE_SECONDS`) y tient, pour que le fil, qui coupe la
    branche à `BRANCH_TIMEOUT`, ne la coupe jamais au milieu d'un appel."""
    system = PROMPT_PATH.read_text(encoding="utf-8")
    tools = registry.tools_for(GRAPH)

    async def call_model(state: AnswerState, runtime: Runtime[AnswerContext]) -> AnswerState:
        turn = runtime.context
        model_calls = state.get("model_calls", 0)
        if model_calls == MAX_MODEL_CALLS or clock() + DEADLINE_SECONDS > turn.deadline:
            return {"issue": "limite_du_tour"}
        outcome = await router.complete(
            Request(
                graph=GRAPH,
                node=CALL_MODEL,
                task=TASK,
                household_id=turn.household,
                person_id=turn.person,
                turn_id=turn.turn,
                system=system,
                messages=(*turn.opening, *state["exchanges"]),
                tools=tools,
                member_names=turn.member_names,
                keep_link=state.get("link"),
            )
        )
        model_calls += 1
        match outcome:
            case Served(value=result, link=link):
                message = result.as_message()
                said = " ".join(part for part in (state.get("said", ""), result.text.strip()) if part)
                wants_tools = any(isinstance(block, ToolCall) for block in message.blocks)
                return {
                    "model_calls": model_calls,
                    "exchanges": [*state["exchanges"], message],
                    "link": link,
                    "said": said,
                    "issue": None if wants_tools else "ok",
                }
            case Restart():
                # Le maillon gardé n'a pas répondu : le tour repart sur toute la chaîne, sans ses échanges.
                return {
                    "model_calls": model_calls,
                    "exchanges": [],
                    "link": None,
                    "said": "",
                    "destination": None,
                }
            case Declined():
                return {"model_calls": model_calls, "issue": "refus_modele"}
            case Unavailable(reason=UnavailableReason.LIMIT):
                return {"model_calls": model_calls, "issue": "quota"}
            case Unavailable():
                return {"model_calls": model_calls, "issue": "panne"}

    async def run_tools(state: AnswerState, runtime: Runtime[AnswerContext]) -> AnswerState:
        requested = _requested(state)
        tool_calls = state.get("tool_calls", 0) + len(requested)
        if tool_calls > MAX_TOOL_CALLS:
            return {"issue": "limite_du_tour"}
        turn = runtime.context
        context = ToolContext(
            base=base, person=turn.person, viewer=turn.viewer, today=turn.today, aliases=turn.aliases
        )
        # Chaque outil ouvre sa transaction : deux à la fois au plus, pour ne pas tenir le pool.
        slots = asyncio.Semaphore(TOOLS_AT_ONCE)

        async def run(call: ToolCall) -> Outcome:
            async with slots:
                return await registry.run(GRAPH, call, context)

        outcomes = await asyncio.gather(*map(run, requested))
        results = Message(
            Role.USER,
            tuple(
                ToolResult(call.name, turn.pseudonyms.mask(outcome.content))
                for call, outcome in zip(requested, outcomes, strict=True)
            ),
        )
        update: AnswerState = {"exchanges": [*state["exchanges"], results], "tool_calls": tool_calls}
        destinations = [outcome.destination for outcome in outcomes if outcome.destination is not None]
        if destinations:
            update["destination"] = destinations[-1]
        return update

    async def validate_proposal(state: AnswerState, runtime: Runtime[AnswerContext]) -> AnswerState:
        """Le message ne fait que proposer un écran : le serveur le valide, et le tour finit sans rappeler le
        modèle ; refusé, le refus retourne au modèle, qui l'explique."""
        update = await run_tools(state, runtime)
        if "issue" not in update and "destination" in update:
            update["issue"] = "ok"
        return update

    def after_model(state: AnswerState) -> str:
        if state.get("issue") is not None:
            return END
        if not state["exchanges"]:
            return CALL_MODEL
        if all(call.name == PROPOSAL for call in _requested(state)):
            return VALIDATE_PROPOSAL
        return RUN_TOOLS

    def after_tools(state: AnswerState) -> str:
        return END if state.get("issue") is not None else CALL_MODEL

    graph = StateGraph(AnswerState, context_schema=AnswerContext)
    graph.add_node(CALL_MODEL, call_model)
    graph.add_node(RUN_TOOLS, run_tools)
    graph.add_node(VALIDATE_PROPOSAL, validate_proposal)
    graph.add_edge(START, CALL_MODEL)
    graph.add_conditional_edges(CALL_MODEL, after_model, [CALL_MODEL, RUN_TOOLS, VALIDATE_PROPOSAL, END])
    graph.add_conditional_edges(RUN_TOOLS, after_tools, [CALL_MODEL, END])
    graph.add_conditional_edges(VALIDATE_PROPOSAL, after_tools, [CALL_MODEL, END])
    compiled: CompiledStateGraph[AnswerState, AnswerContext, AnswerState, AnswerState] = graph.compile(
        checkpointer=False, name=GRAPH
    )

    async def answer(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        turn = runtime.context
        pseudonyms = Pseudonyms(turn.member_names)
        result = await compiled.ainvoke(
            {"exchanges": []},
            context=AnswerContext(
                person=turn.person,
                household=turn.household,
                turn=turn.turn,
                viewer=turn.viewer,
                member_names=turn.member_names,
                today=turn.today,
                opening=_opening(state, turn.today, pseudonyms),
                pseudonyms=pseudonyms,
                deadline=clock() + time_limit,
            ),
            # Sans saver, rien à écrire (voir `navigation_branch`).
            durability="exit",
        )
        issue = result["issue"]
        assert issue is not None  # noqa: S101  # chaque fin du graphe pose son issue
        destination = result.get("destination")
        action = (
            None
            if destination is None
            else Go(
                type="go", screen=destination.screen, title=destination.title, params=dict(destination.params)
            )
        )
        said = pseudonyms.unmask(result.get("said", ""))
        return {"answer": Answer(segments=_segments(said, issue, destination), action=action)}

    return answer
