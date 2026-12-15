"""Le graphe parent « fil » : un tour de l'assistant, de la demande à la réponse (plan 0.5 IA, I7b).

`ouvrir_tour` compare les copies de contrôle à la session ; `contexte` lit le foyer pendant que `aiguillage`
choisit la branche (des règles sans modèle d'abord, puis la tâche `aiguillage`) ; `brancher` attend les deux,
la branche répond, et `conclure_tour` ajoute le tour aux messages. Une exception imprévue, ou un nœud qui
dépasse son délai, devient `issue = "panne"` et un événement `erreur`, sans aucun texte du fournisseur : le
tour s'arrête là, sans conclure, et le pilote l'interrompt (`fil.interrupt_turn`).

Les messages qui sortent de la fenêtre des douze derniers passent dans `earlier`, que le modèle lit encore :
le début du fil ne bouge pas d'un tour à l'autre, et le cache des fournisseurs le garde. Au-delà de 6 000
jetons d'historique, `resumer` replie les plus anciens, une fois, dans `summary` (tâche `resumer`), pendant
que le tour lit le contexte et aiguille : le tour n'attend pas plus que son aiguillage. Le résumé est une
donnée non fiable, délimitée comme telle, sans marqueur ni prénom ni identifiant ; il vit dans l'état du fil
et expire avec lui. Un résumé en panne ne coûte que son repli, essayé au tour suivant.

Le contexte du foyer est un canal `UntrackedValue` : les branches le lisent, aucun point de contrôle ne le
garde. Le flux `updates` le porte : le pilote ne relaie au client que les événements `custom`.

Une branche qui propose un bloc (`noter_repas`) le pose dans `pending_block` : le tour conclut avec le bloc
dans son message, puis `valider` s'arrête (`interrupt`) jusqu'à ce que la personne valide ou abandonne. La
validation écrit en base (`public.ia_valide_le_bloc`) ; la reprise (`Command(resume=...)`) ne fait que relire
ce qui s'est écrit (`enregistrer_effet`) et le dire (`conclure_effet`, un gabarit, sans modèle). L'arrêt est
ici et non dans la branche : le récapitulatif est un tour fini, que `fil.finish_turn` ferme, et le fil passe
`attente_validation`. Un nouveau message pendant l'attente lance un tour neuf, sans toucher au bloc. Un
récapitulatif qui attend reste dans `awaited_recap` le temps de ce tour : un de ses boutons tapé au lieu
d'être touché (« Une poignée ») va à `noter_repas`, qui y renvoie et le laisse attendre.
"""

import logging
import math
import warnings
from collections.abc import Awaitable, Callable, Mapping
from datetime import date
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
from langgraph.types import Command, TimeoutPolicy, interrupt
from pydantic import BaseModel, ConfigDict, create_model

from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit, forbidden_kinds, without_markers
from popote_api.ia.gabarits_argent import conclude_money
from popote_api.ia.graphes.etat import (
    MAX_MESSAGES,
    Answer,
    Decision,
    Difficulty,
    HouseholdContext,
    NeededData,
    Route,
    ThreadMessage,
    ThreadState,
    TurnContext,
    plain_text,
)
from popote_api.ia.graphes.naviguer import (
    CONFIDENCE_FLOOR,
    SHOPPING_LIST,
    NavigationContext,
    NavigationState,
    edits_the_shopping_list,
)
from popote_api.ia.outils.ecrans import Catalogue, fold, gives_an_order
from popote_api.ia.prix import BYTES_PER_TOKEN
from popote_api.ia.rapprochement import recap_answer
from popote_api.ia.routeur import Request, Served, Structurer
from popote_api.ia.segments import Segment, thousands

logger = logging.getLogger(__name__)


class Branch(Protocol):
    """Une branche du fil, telle que LangGraph appelle un nœud qui lit le contexte du tour."""

    def __call__(self, state: ThreadState, *, runtime: Runtime[TurnContext]) -> Awaitable[ThreadState]: ...


type ContextReader = Callable[[UUID], Awaitable[HouseholdContext]]
# Ce que la validation d'un bloc a écrit (`ia_bloc.resultat`), nul s'il n'est pas validé.
type EffectReader = Callable[[TurnContext, UUID], Awaitable[Mapping[str, Any] | None]]

OPEN_TURN: Final = "ouvrir_tour"
READ_CONTEXT: Final = "contexte"
ROUTE: Final = "aiguillage"
DISPATCH: Final = "brancher"
CONCLUDE: Final = "conclure_tour"
SUMMARIZE: Final = "resumer"
VALIDATE: Final = "valider"
RECORD_EFFECT: Final = "enregistrer_effet"
CONCLUDE_EFFECT: Final = "conclure_effet"
# Le routeur borne déjà chaque appel (5 s par maillon) ; ces délais rattrapent ce qui lui échapperait, sous
# la minuterie de 70 s du tour.
ROUTING_TIMEOUT: Final = 20.0
BRANCH_TIMEOUT: Final = 60.0
# Le résumé se fait pendant l'aiguillage : sous le même délai, il n'allonge pas le pire tour.
SUMMARY_TIMEOUT: Final = ROUTING_TIMEOUT
# En jetons d'historique (résumé, messages à replier et fenêtre ; v3, réglé par nos jeux).
SUMMARY_THRESHOLD: Final = 6_000
# Ce qu'un résumé replie, en jetons : avec ses consignes et l'ancien résumé, il tient sous les 4 000 de la
# tâche. Le plus ancien message part toujours, même seul au-delà.
FOLD_TOKENS: Final = 2_000
# Quand aucun résumé ne se fait (maillons en panne, refus), les plus anciens tombent : l'historique reste
# borné.
MAX_EARLIER_MESSAGES: Final = 24
# Ce que devient un marqueur de prénom dans le résumé, qui survit au tour qui l'a posé.
MEMBER: Final = "un membre du foyer"
FALLBACK: Final[Route] = "repondre"
ROUTE_SUMMARIES: Final[Mapping[Route, str]] = {
    "repondre": (
        "une question sur ses repas, sa journée, son frigo, ses courses ou ses recettes ; ce qu'elle "
        "voudrait que Popote fasse à sa place (annuler un repas noté, ranger au frigo, changer la liste de "
        "courses) ; une dépense qu'elle a payée, en liquide, ou une charge du foyer payée de son compte au "
        "lieu du compte joint ; ce qu'elle veut que Popote retienne d'elle (un goût, une habitude de repas, "
        "son matériel, son rythme de cuisine), ou un de ses réglages (objectifs, notifications, repas à "
        "remplir, couleur)"
    ),
    "naviguer": "aller sur un écran de l'appli",
    "noter_repas": "noter ce qu'elle a mangé ou bu, jamais annuler ni changer un repas déjà noté",
    "aider": "comment se servir de l'appli : comment y faire quelque chose, si elle sait le faire",
    "declarer_charges": (
        "poser les charges du budget du foyer (loyer, crédits…) et leur montant, "
        "jamais une dépense déjà payée"
    ),
}
PROMPT_PATH = Path(__file__).parents[1] / "prompts" / "fil" / "aiguillage.v2.md"
SUMMARY_PROMPT_PATH = Path(__file__).parents[1] / "prompts" / "resume" / "fil.v1.md"
# Des commandes qui ne disent qu'aller quelque part ; « montre-moi » ou « voir » peuvent aussi poser une
# question (« montre-moi ce que j'ai mangé ») et passent par le modèle.
_NAVIGATION_COMMANDS: Final = ("ouvre", "ouvrir", "emmene moi", "amene moi", "mene moi")
_MEAL_STATEMENTS: Final = ("j ai mange", "j ai bu", "j ai pris")
# Un appel à l'aide sans autre mot : « comment je… » reste au modèle, qui sait qu'on demande aussi comment
# cuire le riz.
_HELP_CALLS: Final = frozenset({"aide", "a l aide", "au secours", "besoin d aide", "j ai besoin d aide"})
# Pendant une déclaration de charges, une réponse courte à la question du thème ; une question (« ? ») reste
# au modèle.
_NOTHING_TO_DECLARE: Final = frozenset(
    {
        "rien",
        "non",
        "non rien",
        "aucun",
        "aucune",
        "rien d autre",
        "c est tout",
        "c est bon",
        "suivant",
        "on passe",
    }
)
_NOT_FOUND: Final = "Je ne trouve pas cet écran. Tu peux le chercher dans le menu."
_TAKING_YOU: Final = "Je t'emmène sur l'écran "
_SHOPPING_BY_HAND: Final = "Je ne sais pas encore modifier ta liste de courses. Tu peux le faire sur l'écran "
_ABANDONED: Final = "D'accord, je ne note rien."

# Un sous-graphe sans saver reçoit `durability` exprès (`navigation_branch`) : l'avertissement n'en dit rien.
warnings.filterwarnings(
    "ignore",
    message="`durability` has no effect when no checkpointer is present",
    category=UserWarning,
    module=r"langgraph\.pregel\.main",
)


class ControlCopyMismatchError(Exception):
    """Le fil gardé n'est pas celui de la session : un tour ne s'y joue pas."""


class UnexpectedBlockError(Exception):
    """La reprise parle d'un autre bloc que celui qui attend, ou d'un bloc qui n'a rien écrit."""


class BlockDecision(BaseModel):
    """Ce que la reprise d'un fil en attente apporte : la validation est déjà écrite en base."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Decision
    block_id: UUID


def _starts_with(demand: str, phrases: tuple[str, ...]) -> bool:
    words = f"{fold(demand)} "
    return any(words.startswith(f"{phrase} ") for phrase in phrases)


class RouteChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: Route
    confidence: float
    difficulty: Difficulty
    data_needed: list[NeededData]


class ThreadSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str


def _tokens(message: ThreadMessage) -> int:
    return math.ceil(len(plain_text(message["segments"]).encode()) / BYTES_PER_TOKEN)


def _history_tokens(state: ThreadState) -> int:
    summary = math.ceil(len((state.get("summary") or "").encode()) / BYTES_PER_TOKEN)
    return summary + sum(map(_tokens, [*state.get("earlier", []), *state.get("messages", [])]))


def _to_fold(earlier: list[ThreadMessage]) -> list[ThreadMessage]:
    """Les plus anciens, jusqu'à `FOLD_TOKENS`."""
    total = 0
    for count, message in enumerate(earlier):
        total += _tokens(message)
        if count and total > FOLD_TOKENS:
            return earlier[:count]
    return earlier


def summary_message(previous: str | None, folded: list[ThreadMessage], pseudonyms: Pseudonyms) -> Message:
    """L'ancien résumé puis les messages à replier, chacun sous sa provenance, les prénoms masqués."""
    blocks = [Text(delimit(Provenance.SUMMARY, previous))] if previous else []
    for message in folded:
        origin = Provenance.MINE if message["role"] == "person" else Provenance.SYSTEM
        blocks.append(Text(delimit(origin, pseudonyms.mask(plain_text(message["segments"])))))
    return Message(Role.USER, tuple(blocks))


def kept_summary(summary: str, member_names: tuple[str, ...]) -> tuple[str, frozenset[str]]:
    """Le résumé sans marqueur, et ce qui l'écarte : il repart vers un modèle à chaque tour, ce que le
    pare-feu refuserait n'est pas gardé."""
    summary = without_markers(summary, MEMBER).strip()
    return summary, forbidden_kinds([summary], member_names)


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


def rule_route(
    demand: str, catalogue: Catalogue, *, declaring: bool = False, recap_waiting: bool = False
) -> Route | None:
    """La route que des règles sans modèle tranchent : un écran nommé, un ordre d'y aller, un repas dit,
    un appel à l'aide ; pendant une déclaration de charges (`declaring`), un montant ou « rien » ; pendant
    qu'un récapitulatif attend (`recap_waiting`), le libellé d'un de ses boutons."""
    if recap_waiting and recap_answer(demand) is not None:
        return "noter_repas"
    if declaring and _continues_the_declaration(demand):
        return "declarer_charges"
    if catalogue.by_keyword(demand) or _names_a_screen(demand, catalogue):
        return "naviguer"
    if _starts_with(demand, _NAVIGATION_COMMANDS):
        return "naviguer"
    if _starts_with(demand, _MEAL_STATEMENTS):
        return "noter_repas"
    if edits_the_shopping_list(demand):
        return "naviguer"
    if calls_for_help(demand):
        return "aider"
    return None


def _names_a_screen(demand: str, catalogue: Catalogue) -> bool:
    """« Frigo » ou « Montre-moi le budget ? » mènent à l'écran ; « Le budget ? », un raccourci de la feuille
    de Popote, demande ce qu'il contient."""
    return catalogue.exact(demand) is not None and ("?" not in demand or gives_an_order(demand))


def calls_for_help(demand: str) -> bool:
    return fold(demand) in _HELP_CALLS


def _continues_the_declaration(demand: str) -> bool:
    if "?" in demand or _starts_with(demand, (*_MEAL_STATEMENTS, *_NAVIGATION_COMMANDS)):
        return False
    return any(character.isdigit() for character in demand) or fold(demand) in _NOTHING_TO_DECLARE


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


def _appended(state: ThreadState, messages: list[ThreadMessage]) -> ThreadState:
    """Les messages du tour, et ceux que la fenêtre laisse sortir : `keep_latest` garde les mêmes douze."""
    left = [*state.get("messages", []), *messages][:-MAX_MESSAGES]
    earlier = [*state.get("earlier", []), *left][-MAX_EARLIER_MESSAGES:]
    return {"messages": messages, "earlier": earlier}


def _effect_segments(effect: Mapping[str, Any], today: date, person: UUID) -> list[Segment]:
    """Ce que la validation a écrit, dit par un gabarit : un fait, « C'est retenu. » ; un réglage, « C'est
    réglé. » ; une dépense ou une avance, ce que le joint doit et d'où il se retire (`gabarits_argent.py`) ;
    des charges ou un repas, « Tout est noté. », combien de choses, et ce qui reste de la journée quand le
    repas est celui de `person` (un repas noté avant `person_id` l'est), d'aujourd'hui, et qu'un objectif
    est posé."""
    if "avance" in effect:
        return conclude_money(effect)
    if "fait" in effect:
        return [Segment(t="gras", v="C'est retenu.")]
    if "reglage" in effect:
        return [Segment(t="gras", v="C'est réglé.")]
    segments = [Segment(t="gras", v="Tout est noté.")]
    match effect.get("charges"):
        case [_]:
            return [*segments, Segment(t="txt", v=" Une charge dans ton budget.")]
        case list(charges):
            return [*segments, Segment(t="txt", v=f" {len(charges)} charges dans ton budget.")]
    match effect.get("lines"):
        case list(lines) if len(lines) > 1:
            segments.append(Segment(t="txt", v=f" {len(lines)} choses d'un coup."))
    match effect:
        case {
            "entry": {"day": str(day)},
            "today": {"journey": {"goals_set": True, "energy": {"value": int(value), "goal": int(goal)}}},
        } if (
            day == today.isoformat() and goal > value and effect.get("person_id", str(person)) == str(person)
        ):
            segments.append(Segment(t="txt", v=f" Il te reste {thousands(goal - value)} kcal aujourd'hui."))
    return segments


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
            case {"type": "go", "screen": screen, "title": title}:
                by_hand = screen == SHOPPING_LIST and edits_the_shopping_list(state["demand"])
                lead = _SHOPPING_BY_HAND if by_hand else _TAKING_YOU
                segments = [Segment(t="txt", v=lead), Segment(t="gras", v=title)]
            case {"type": "ask", "question": question}:
                segments = _text(question)
            case _:
                segments = _text(_NOT_FOUND)
        # Le bouton vient du catalogue, sans modèle pour le dire : la réponse est complète.
        return {
            "answer": Answer(
                segments=segments,
                action=action,
                mode="normal",
                back_at=None,
                served_by=None,
                reduced_reason=None,
                remaining_today=None,
            )
        }

    return navigate


def build_thread_graph(
    *,
    router: Structurer,
    catalogue: Catalogue,
    read_context: ContextReader,
    read_effect: EffectReader,
    branches: Mapping[Route, Branch],
    checkpointer: BaseCheckpointSaver[Any] | None,
    routing_timeout: float = ROUTING_TIMEOUT,
    branch_timeout: float = BRANCH_TIMEOUT,
    summary_timeout: float = SUMMARY_TIMEOUT,
) -> CompiledStateGraph[ThreadState, TurnContext, ThreadState, ThreadState]:
    """`branches` : celles qui sont prêtes ; le modèle ne choisit que parmi elles, et une route sans branche
    revient à `repondre`, qui doit donc y être."""
    if FALLBACK not in branches:
        raise ValueError("le graphe parent répond toujours : la branche `repondre` est requise")
    routes = tuple(route for route in get_args(Route) if route in branches)
    schema = route_schema(routes)
    system = routing_prompt(routes)
    summary_system = SUMMARY_PROMPT_PATH.read_text(encoding="utf-8")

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
            "pending_block": None,
            "awaited_recap": state.get("pending_block") if state.get("route") == "noter_repas" else None,
            "decision": None,
            "effect": None,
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
        route = rule_route(
            demand,
            catalogue,
            declaring=state.get("charges") is not None,
            recap_waiting=state.get("awaited_recap") is not None,
        )
        if route is None:
            # Le schéma ne propose au modèle que les routes prêtes.
            return model_routing(await by_model(demand, runtime.context))
        return {"route": route if route in branches else FALLBACK, "difficulty": "directe", "data_needed": []}

    def needs_summary(state: ThreadState) -> str:
        if state.get("earlier") and _history_tokens(state) > SUMMARY_THRESHOLD:
            return SUMMARIZE
        return END

    async def summarize(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        turn = runtime.context
        earlier = state["earlier"]
        folded = _to_fold(earlier)
        request = Request(
            graph="fil",
            node=SUMMARIZE,
            task="resumer",
            household_id=turn.household,
            person_id=turn.person,
            turn_id=turn.turn,
            system=summary_system,
            messages=(summary_message(state.get("summary"), folded, Pseudonyms(turn.member_names)),),
            member_names=turn.member_names,
        )
        outcome = await router.structure(request, ThreadSummary)
        if not isinstance(outcome, Served):
            return {}
        summary, refused = kept_summary(outcome.value.value.summary, turn.member_names)
        if refused or not summary:
            logger.warning("Résumé du fil écarté : %s", ", ".join(sorted(refused)) or "vide")
            return {}
        return {"summary": summary, "earlier": earlier[len(folded) :]}

    def summary_failed(state: ThreadState, error: NodeError) -> ThreadState:
        # Le tour continue sans résumé ; le message d'une exception peut porter le texte d'un fournisseur.
        logger.warning("Résumé du fil en panne : %s", type(error.error).__name__)
        return {}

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
        block = state.get("pending_block")
        # Le récapitulatif qui attend encore est déjà dans le message qui l'a posé.
        posed = None if block == state.get("awaited_recap") else block
        messages = [
            *(
                ThreadMessage(
                    role="person", at=at, segments=_text(text), block_ref=None, turn_id=None, action=None
                )
                for text in [*said, state["demand"]]
            ),
            ThreadMessage(
                role="assistant",
                at=at,
                segments=answer["segments"],
                block_ref=posed,
                turn_id=str(runtime.context.turn),
                action=answer["action"],
            ),
        ]
        return _appended(state, messages) | {"issue": "repondu"}

    def awaits_validation(state: ThreadState) -> str:
        return VALIDATE if state.get("pending_block") else END

    def validate(state: ThreadState) -> ThreadState:
        block = state["pending_block"]
        assert block is not None  # noqa: S101  # `conclure_tour` ne vient ici qu'avec un bloc
        # Rien avant l'arrêt : LangGraph rejoue ce nœud depuis son début à la reprise.
        decision = BlockDecision.model_validate(interrupt(block))
        if str(decision.block_id) != block["id"]:
            raise UnexpectedBlockError
        return {"decision": decision.action}

    def after_validation(state: ThreadState) -> str:
        return CONCLUDE_EFFECT if state["decision"] == "abandonner" else RECORD_EFFECT

    async def record_effect(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        block = state["pending_block"]
        assert block is not None  # noqa: S101  # `valider` ne vient ici qu'avec un bloc
        effect = await read_effect(runtime.context, UUID(block["id"]))
        if effect is None:
            raise UnexpectedBlockError
        return {"effect": dict(effect)}

    def conclude_effect(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        turn = runtime.context
        effect = state.get("effect")
        segments = _text(_ABANDONED) if effect is None else _effect_segments(effect, turn.today, turn.person)
        message = ThreadMessage(
            role="assistant",
            at=turn.started_at.isoformat(),
            segments=segments,
            block_ref=None,
            turn_id=None,
            action=None,
        )
        answer = Answer(
            segments=segments,
            action=None,
            mode="normal",
            back_at=None,
            served_by=None,
            reduced_reason=None,
            remaining_today=None,
        )
        update = _appended(state, [message]) | {"answer": answer, "pending_block": None, "issue": "repondu"}
        block = state.get("pending_block")
        if effect is None and block is not None:
            update["abandoned_block"] = block["id"]
        return update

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
    graph.add_node(
        SUMMARIZE,
        summarize,
        timeout=TimeoutPolicy(run_timeout=summary_timeout),
        error_handler=summary_failed,
    )
    graph.add_node(DISPATCH, dispatch)
    for route, branch in branches.items():
        graph.add_node(route, branch, timeout=TimeoutPolicy(run_timeout=branch_timeout))
        graph.add_edge(route, CONCLUDE)
    graph.add_node(CONCLUDE, conclude)
    graph.add_node(VALIDATE, validate)
    graph.add_node(RECORD_EFFECT, record_effect)
    graph.add_node(CONCLUDE_EFFECT, conclude_effect)
    graph.add_edge(START, OPEN_TURN)
    graph.add_edge(OPEN_TURN, READ_CONTEXT)
    graph.add_edge(OPEN_TURN, ROUTE)
    # Hors de la jointure, mais dans le même pas : LangGraph ne lance `brancher` qu'au pas suivant, résumé
    # fait.
    graph.add_conditional_edges(OPEN_TURN, needs_summary, [SUMMARIZE, END])
    # La branche lit le contexte : elle attend la lecture autant que l'aiguillage, et une panne de l'un des
    # deux ne la lance jamais.
    graph.add_edge([READ_CONTEXT, ROUTE], DISPATCH)
    graph.add_conditional_edges(DISPATCH, to_branch, list(branches))
    graph.add_conditional_edges(CONCLUDE, awaits_validation, [VALIDATE, END])
    graph.add_conditional_edges(VALIDATE, after_validation, [RECORD_EFFECT, CONCLUDE_EFFECT])
    graph.add_edge(RECORD_EFFECT, CONCLUDE_EFFECT)
    graph.add_edge(CONCLUDE_EFFECT, END)
    return graph.compile(checkpointer=checkpointer, name="fil")
