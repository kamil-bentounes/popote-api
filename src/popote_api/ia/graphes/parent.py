"""Le graphe parent « fil » : un tour de l'assistant, de la demande à la réponse (plan 0.5 IA, I7b).

`ouvrir_tour` compare les copies de contrôle à la session ; `contexte` lit le foyer pendant que `aiguillage`
choisit la branche (des règles sans modèle d'abord, puis la tâche `aiguillage`) ; `brancher` attend les deux,
la branche répond, et `conclure_tour` ajoute le tour aux messages. Une exception imprévue, ou un nœud qui
dépasse son délai, devient `issue = "panne"` et un événement `erreur`, sans aucun texte du fournisseur : le
tour s'arrête là, sans conclure, et le pilote l'interrompt (`fil.interrupt_turn`).

Le contexte du foyer est un canal `UntrackedValue` : les branches le lisent, aucun point de contrôle ne le
garde. Le flux `updates` le porte : le pilote ne relaie au client que les événements `custom`.
"""

import logging
import warnings
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from string import Template
from typing import Any, Final, Literal, Protocol, get_args
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.config import get_stream_writer
from langgraph.errors import NodeError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, TimeoutPolicy
from pydantic import BaseModel, ConfigDict, create_model

from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit
from popote_api.ia.graphes.etat import (
    Answer,
    Difficulty,
    NeededData,
    Route,
    ThreadMessage,
    ThreadState,
    TurnContext,
)
from popote_api.ia.graphes.naviguer import (
    CONFIDENCE_FLOOR,
    NavigationContext,
    NavigationState,
    Structurer,
)
from popote_api.ia.outils.ecrans import Catalogue, fold
from popote_api.ia.routeur import Request, Served
from popote_api.ia.segments import Segment

logger = logging.getLogger(__name__)


class Branch(Protocol):
    """Une branche du fil, telle que LangGraph appelle un nœud qui lit le contexte du tour."""

    def __call__(self, state: ThreadState, *, runtime: Runtime[TurnContext]) -> Awaitable[ThreadState]: ...


type ContextReader = Callable[[UUID], Awaitable[str]]

OPEN_TURN: Final = "ouvrir_tour"
READ_CONTEXT: Final = "contexte"
ROUTE: Final = "aiguillage"
DISPATCH: Final = "brancher"
CONCLUDE: Final = "conclure_tour"
# Le routeur borne déjà chaque appel (5 s par maillon) ; ces délais rattrapent ce qui lui échapperait, sous
# la minuterie de 70 s du tour.
ROUTING_TIMEOUT: Final = 20.0
BRANCH_TIMEOUT: Final = 60.0
FALLBACK: Final[Route] = "repondre"
ROUTE_SUMMARIES: Final[Mapping[Route, str]] = {
    "repondre": "une question sur ses repas, sa journée, son frigo, ses courses ou ses recettes",
    "naviguer": "aller sur un écran de l'appli",
    "noter_repas": "noter ce qu'elle a mangé ou bu",
}
PROMPT_PATH = Path(__file__).parents[1] / "prompts" / "fil" / "aiguillage.v2.md"
# Des commandes qui ne disent qu'aller quelque part ; « montre-moi » ou « voir » peuvent aussi poser une
# question (« montre-moi ce que j'ai mangé ») et passent par le modèle.
_NAVIGATION_COMMANDS: Final = ("ouvre", "ouvrir", "emmene moi", "amene moi", "mene moi")
_MEAL_STATEMENTS: Final = ("j ai mange", "j ai bu", "j ai pris")
_NOT_FOUND: Final = "Je ne trouve pas cet écran. Tu peux le chercher dans le menu."

# Un sous-graphe sans saver reçoit `durability` exprès (`navigation_branch`) : l'avertissement n'en dit rien.
warnings.filterwarnings(
    "ignore",
    message="`durability` has no effect when no checkpointer is present",
    category=UserWarning,
    module=r"langgraph\.pregel\.main",
)


class ControlCopyMismatchError(Exception):
    """Le fil gardé n'est pas celui de la session : un tour ne s'y joue pas."""


def _starts_with(demand: str, phrases: tuple[str, ...]) -> bool:
    words = f"{fold(demand)} "
    return any(words.startswith(f"{phrase} ") for phrase in phrases)


class RouteChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: Route
    confidence: float
    difficulty: Difficulty
    data_needed: list[NeededData]


def route_schema(routes: tuple[Route, ...]) -> type[RouteChoice]:
    """Le modèle ne voit que les routes dont la branche est prête."""
    return create_model(
        "RouteChoice",
        __base__=RouteChoice,
        route=(Literal[routes], ...),  # type: ignore[arg-type]  # un `Literal` construit à l'exécution
    )


def routing_prompt(routes: tuple[Route, ...], path: Path = PROMPT_PATH) -> str:
    return Template(path.read_text(encoding="utf-8")).substitute(
        routes="\n".join(f"- `{route}` : {ROUTE_SUMMARIES[route]}" for route in routes)
    )


def routing_message(demand: str, member_names: tuple[str, ...]) -> Message:
    return Message(Role.USER, (Text(delimit(Provenance.MINE, Pseudonyms(member_names).mask(demand))),))


def rule_route(demand: str, catalogue: Catalogue) -> Route | None:
    """La route que des règles sans modèle tranchent : un écran nommé, un ordre d'y aller, un repas dit."""
    if catalogue.by_keyword(demand) or catalogue.exact(demand):
        return "naviguer"
    if _starts_with(demand, _NAVIGATION_COMMANDS):
        return "naviguer"
    if _starts_with(demand, _MEAL_STATEMENTS):
        return "noter_repas"
    return None


def model_routing(choice: RouteChoice | None) -> ThreadState:
    """Ce que le tour retient du choix du modèle : sous le plancher de confiance, `repondre`."""
    route = choice.route if choice is not None and choice.confidence >= CONFIDENCE_FLOOR else FALLBACK
    # Le niveau et les données ne valent que pour la route que le modèle a dite ; sans eux, `repondre`
    # part en `directe` sans rien lire d'avance, et son escalade rattrape un besoin d'outils.
    if choice is None or choice.route != route:
        return {"route": route, "difficulty": "directe", "data_needed": []}
    return {
        "route": route,
        "difficulty": choice.difficulty,
        "data_needed": list(dict.fromkeys(choice.data_needed)),
    }


def _text(value: str) -> list[Segment]:
    return [Segment(t="txt", v=value)]


def navigation_branch(
    graph: CompiledStateGraph[NavigationState, NavigationContext, NavigationState, NavigationState],
) -> Branch:
    """Le sous-graphe `naviguer` comme branche : il n'écrit rien, son action est un bouton."""

    async def navigate(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        turn = runtime.context
        result = await graph.ainvoke(
            {"demand": state["demand"]},
            context=NavigationContext(
                person=turn.person,
                turn=turn.turn,
                viewer=turn.viewer,
                member_names=turn.member_names,
                today=turn.today,
            ),
            # Sans saver, rien à écrire ; LangGraph 1.2 ferait sinon attendre au sous-graphe, qui hérite du
            # `durability="sync"` du parent, l'écriture d'un point qui n'existe pas.
            durability="exit",
        )
        action = result.get("action")
        match action:
            case {"type": "go", "title": title}:
                segments = [Segment(t="txt", v="Je t'emmène sur "), Segment(t="gras", v=title)]
            case {"type": "ask", "question": question}:
                segments = _text(question)
            case _:
                segments = _text(_NOT_FOUND)
        # Le bouton vient du catalogue, sans modèle pour le dire : la réponse est complète.
        return {"answer": Answer(segments=segments, action=action, mode="normal", back_at=None)}

    return navigate


def build_thread_graph(
    *,
    router: Structurer,
    catalogue: Catalogue,
    read_context: ContextReader,
    branches: Mapping[Route, Branch],
    checkpointer: BaseCheckpointSaver[Any] | None,
    routing_timeout: float = ROUTING_TIMEOUT,
    branch_timeout: float = BRANCH_TIMEOUT,
) -> CompiledStateGraph[ThreadState, TurnContext, ThreadState, ThreadState]:
    """`branches` : celles qui sont prêtes ; le modèle ne choisit que parmi elles, et une route sans branche
    revient à `repondre`, qui doit donc y être."""
    if FALLBACK not in branches:
        raise ValueError("le graphe parent répond toujours : la branche `repondre` est requise")
    routes = tuple(route for route in get_args(Route) if route in branches)
    schema = route_schema(routes)
    system = routing_prompt(routes)

    def open_turn(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        turn = runtime.context
        held = (state.get("thread_id"), state.get("person_id"))
        expected = (str(turn.thread), str(turn.person))
        if held != (None, None) and held != expected:
            # Ni l'un ni l'autre identifiant dans le journal : l'alerte dit le fait, la trace dit le fil.
            logger.critical("Copie de contrôle du fil différente", extra={"ia_alert": "copie_de_controle"})
            raise ControlCopyMismatchError
        return {
            "thread_id": expected[0],
            "person_id": expected[1],
            "route": None,
            "difficulty": None,
            "data_needed": [],
            "answer": None,
            "issue": None,
        }

    async def household_context(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        return {"household_context": await read_context(runtime.context.person)}

    async def by_model(demand: str, turn: TurnContext) -> RouteChoice | None:
        request = Request(
            graph="fil",
            node=ROUTE,
            task="aiguillage",
            household_id=turn.household,
            person_id=turn.person,
            turn_id=turn.turn,
            system=system,
            messages=(routing_message(demand, turn.member_names),),
            member_names=turn.member_names,
        )
        outcome = await router.structure(request, schema)
        return outcome.value.value if isinstance(outcome, Served) else None

    async def route_turn(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        demand = state["demand"]
        route = rule_route(demand, catalogue)
        if route is None:
            # Le schéma ne propose au modèle que les routes prêtes.
            return model_routing(await by_model(demand, runtime.context))
        return {"route": route if route in branches else FALLBACK, "difficulty": "directe", "data_needed": []}

    def dispatch(state: ThreadState) -> ThreadState:
        return {}

    def to_branch(state: ThreadState) -> Route:
        route = state["route"]
        assert route is not None  # noqa: S101  # `aiguillage` écrit la route avant `brancher`
        return route

    def conclude(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        at = runtime.context.started_at.isoformat()
        resumed = state.get("resumed")
        said = [resumed] if resumed else []
        answer = state["answer"]
        assert answer is not None  # noqa: S101  # la branche écrit la réponse avant `conclure_tour`
        messages = [
            *(
                ThreadMessage(role="person", at=at, segments=_text(text), block_ref=None)
                for text in [*said, state["demand"]]
            ),
            ThreadMessage(role="assistant", at=at, segments=answer["segments"], block_ref=None),
        ]
        return {"messages": messages, "issue": "repondu"}

    def fail(state: ThreadState, error: NodeError) -> Command[Any]:
        # Le message d'une exception peut porter le texte d'un fournisseur : seuls son type et le nœud
        # sortent.
        logger.error("Panne d'un nœud de l'assistant : %s (%s)", error.node, type(error.error).__name__)
        get_stream_writer()({"event": "erreur", "issue": "panne"})
        return Command(update={"issue": "panne"}, goto=END)

    graph = StateGraph(ThreadState, context_schema=TurnContext)
    # LangGraph passe la `NodeError` au paramètre que son annotation désigne.
    graph.set_node_defaults(error_handler=fail)
    graph.add_node(OPEN_TURN, open_turn)
    graph.add_node(READ_CONTEXT, household_context)
    graph.add_node(ROUTE, route_turn, timeout=TimeoutPolicy(run_timeout=routing_timeout))
    graph.add_node(DISPATCH, dispatch)
    for route, branch in branches.items():
        graph.add_node(route, branch, timeout=TimeoutPolicy(run_timeout=branch_timeout))
        graph.add_edge(route, CONCLUDE)
    graph.add_node(CONCLUDE, conclude)
    graph.add_edge(START, OPEN_TURN)
    graph.add_edge(OPEN_TURN, READ_CONTEXT)
    graph.add_edge(OPEN_TURN, ROUTE)
    # La branche lit le contexte : elle attend la lecture autant que l'aiguillage, et une panne de l'un des
    # deux ne la lance jamais.
    graph.add_edge([READ_CONTEXT, ROUTE], DISPATCH)
    graph.add_conditional_edges(DISPATCH, to_branch, list(branches))
    graph.add_edge(CONCLUDE, END)
    return graph.compile(checkpointer=checkpointer, name="fil")
