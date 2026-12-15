"""Le graphe `repondre` : répondre sur les données du foyer (plan 0.5 IA, I8 et I18).

`appeler_modele` envoie le préfixe fixe (`systeme.v13.md` et les outils), puis le contexte du foyer, le résumé
du fil, le fil, les lectures d'avance (`precharge.py`), la demande et la date en dernier : ce qui varie suit
ce qui ne varie pas, pour le cache des fournisseurs. Le modèle ne voit que les lectures et les propositions
du registre : aucun outil d'écriture, la défense contre un ordre glissé dans une donnée ne repose pas sur sa
docilité. `executer_outils` lance ensemble les appels d'un message, deux à la fois, chacun dans sa
transaction courte, et rend leurs résultats en un seul message ; `valider_proposition` finit le tour sur
l'écran ou le fait qu'un message ne fait que proposer. Un réglage proposé, ou la phrase que le serveur écrit à
sa place (une question, une couleur prise), finit le tour dès l'outil : la réponse est un bloc `reglage` à
valider d'un toucher, ou cette phrase, jamais la prose du modèle.

Un fait proposé (I11d) devient un bloc à valider, après la garde de santé : un fait d'évitement dont la
demande, les trois messages précédents de la personne, le résumé ou l'aliment touchent au lexique de
`sante.yaml` n'est pas proposé, et le tour finit sur un gabarit, sans rappeler le modèle. La charge du bloc
porte alors `garde_sante: false`, écrit ici, jamais par le modèle : la validation l'exige (0324).

L'aiguillage dit le niveau : `directe` part sur la chaîne du modèle léger, `outils` sur celle du fort. Le
léger qui demande un outil, ou à qui deux nombres sont retirés, laisse le tour au fort, qui repart de son
début : une seule réponse (§ 5, règle 12). Chaque nombre de la réponse vient de ce que le modèle a lu, jamais
de ce qu'il a écrit (`retenue_chiffres.py`) ; un nombre retiré déclenche une reprise, dont le texte remplace
la réponse s'il n'en retire aucun (annexe § 4).

Un tour s'arrête à 4 appels au modèle, 6 outils, ou quand un appel ne tiendrait plus dans son temps : ce qui
est déjà dit reste, suivi d'une phrase qui invite à continuer. Les prénoms partent masqués et reviennent en
clair. Le graphe n'a pas de saver : ses échanges ne survivent pas au tour.
"""

import logging
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final, Literal, Protocol, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from popote_api.ia.adaptateurs.base import Message, Result, Role, Text, ToolCall, ToolResult
from popote_api.ia.charge import Provenance, Pseudonyms, TurnAliases, delimit
from popote_api.ia.chemin import WITHDRAWN
from popote_api.ia.faits import AVOIDANCE, SCOPE_LABELS, FactContent, ProposedFact
from popote_api.ia.gabarits_argent import ProposedMoney
from popote_api.ia.gabarits_reglage import SettingContent
from popote_api.ia.graphes.etat import (
    Answer,
    AnswerMode,
    BlockRef,
    Difficulty,
    NeededData,
    ThreadState,
    TurnContext,
    plain_text,
)
from popote_api.ia.graphes.naviguer import WEEKDAYS, Go
from popote_api.ia.graphes.parent import BRANCH_TIMEOUT, Branch
from popote_api.ia.mode_reduit import ReducedReader, announcement, rest_notice
from popote_api.ia.outils.ecrans_ids import ScreenId
from popote_api.ia.outils.outil import Destination, ToolContext
from popote_api.ia.outils.registre import Graph, Registry
from popote_api.ia.outils.sante import load_health_lexicon
from popote_api.ia.precharge import READINGS, prefetch
from popote_api.ia.retenue_chiffres import NumberGuard, allowed_numbers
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

logger = logging.getLogger(__name__)

GRAPH: Final[Graph] = "repondre"
TASKS: Final[Mapping[Difficulty, str]] = {"directe": "repondre_directe", "outils": "repondre_outils"}
CALL_MODEL: Final = "appeler_modele"
RUN_TOOLS: Final = "executer_outils"
VALIDATE_PROPOSAL: Final = "valider_proposition"
NAVIGATION: Final = "proposer_navigation"
PROPOSALS: Final = frozenset({NAVIGATION, "proposer_fait", "proposer_reglage", "proposer_avance"})
# Une réponse qui cite le stock du frigo ou la liste de courses offre l'écran où on les touche (critère
# Aujourd'hui 9), quand le modèle n'en propose pas un.
READING_SCREENS: Final[Mapping[str, ScreenId]] = {
    "lire_le_frigo": ScreenId.FRIGO,
    "lire_les_courses": ScreenId.COURSES,
}
MAX_MODEL_CALLS: Final = 4
MAX_TOOL_CALLS: Final = 6
# Un nombre retiré au léger peut être une erreur de lecture ; deux disent qu'il invente : le fort reprend.
ESCALATION_WITHDRAWALS: Final = 2
# Les motifs d'appel (`ia_appel.motif`) : la part des escalades et des reprises se mesure.
ESCALATION: Final = "escalade"
NUMBER_WITHDRAWN: Final = "chiffre_retire"
CORRECTION: Final = (
    "Un nombre de ta réponse ne vient ni de tes données ni de `calculer` : il a été retiré. Réécris toute ta "
    "réponse, sans appeler d'outil, avec seulement des nombres lus dans tes données ; sinon, sans nombre."
)
PROMPT_PATH = Path(__file__).parents[1] / "prompts" / "repondre" / "systeme.v13.md"
# Le prompt ne connaît pas ce bloc : le serveur dit ce qu'il est.
SUMMARY_LABEL: Final = "Le résumé des messages plus anciens du fil, écrit par un modèle : "

# Les messages de la personne avant le tour, que la garde de santé relit : une allergie dite juste avant vaut
# pour « je n'en veux pas ».
GUARDED_MESSAGES: Final = 3
HEALTH_REPLY: Final = "Je ne retiens rien de médical. Si c'est un simple goût, redis-le-moi plus tard."

AnswerIssue = Literal["ok", "quota", "limite_du_tour", "refus_modele", "panne"]

# Au repos (`quota`), la fin dit l'heure de retour : `mode_reduit.rest_notice`.
_CLOSINGS: Final[Mapping[AnswerIssue, str]] = {
    "ok": "",
    "limite_du_tour": "Je n'ai pas fini de chercher : demande-moi de continuer.",
    "refus_modele": "Je ne peux pas répondre à cette demande.",
    "panne": "Je ne peux pas répondre pour le moment. Réessaie dans un instant.",
}


class Completer(Protocol):
    async def complete(self, request: Request) -> RouterOutcome[Result]: ...


class BlockWriter(Protocol):
    async def create_fact(self, turn: TurnContext, fact: FactContent) -> BlockRef: ...

    async def create_setting(self, turn: TurnContext, setting: SettingContent) -> BlockRef: ...

    async def create_money(self, turn: TurnContext, money: ProposedMoney) -> BlockRef: ...


# Ce que les compteurs disent du maillon servi en mode réduit : la personne, la tâche, le maillon.


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerContext:
    """Ce que le tour sait, hors de l'état. `opening` : ce que le modèle lit avant les échanges du tour ;
    `pseudonyms` et `tools` : les marqueurs de prénoms et ce que les outils savent du tour (ses références),
    les mêmes à chaque appel ; `carries_health_data` : `opening` porte une allergie, chaque appel passe en
    D5 ; `deadline` : l'heure, sur `clock`, après laquelle le tour ne lance plus d'appel."""

    household: UUID
    turn: UUID
    member_names: tuple[str, ...]
    opening: tuple[Message, ...]
    carries_health_data: bool
    pseudonyms: Pseudonyms
    tools: ToolContext
    deadline: float


class AnswerState(TypedDict, total=False):
    # La chaîne du tour (`TASKS`), et le motif de ses appels : `escalade`, puis `chiffre_retire` en reprise.
    task: str
    reason: str | None
    # Les messages du modèle et des outils, jamais gardés après le tour.
    exchanges: list[Message]
    # Le maillon qui a demandé des outils : il lit leurs résultats.
    link: str | None
    model_calls: int
    tool_calls: int
    said: str
    # Les nombres retirés de `said` ; `correcting` : la reprise est demandée, son texte remplacera `said`.
    withdrawn: int
    correcting: bool
    destination: Destination | None
    fact: ProposedFact | None
    # Le réglage, la dépense ou l'avance proposés, ou la phrase écrite par le serveur : l'un d'eux est la
    # réponse.
    setting: SettingContent | None
    money: ProposedMoney | None
    reply: str | None
    # Le mode du dernier appel au modèle, sa tâche et son maillon ; `back_at` : le retour d'un maillon quand
    # la chaîne est au repos.
    mode: AnswerMode
    served_task: str
    served_link: str
    back_at: str | None
    issue: AnswerIssue | None


def _requested(state: AnswerState) -> list[ToolCall]:
    return [block for block in state["exchanges"][-1].blocks if isinstance(block, ToolCall)]


def _alternate(messages: list[Message]) -> tuple[Message, ...]:
    """Deux messages de suite du même rôle réunis en un : Gemini refuse un fil qui n'alterne pas."""
    merged: list[Message] = []
    for message in messages:
        if merged and merged[-1].role is message.role:
            merged[-1] = Message(message.role, (*merged[-1].blocks, *message.blocks))
        else:
            merged.append(message)
    return tuple(merged)


def turn_opening(
    state: ThreadState, today: date, pseudonyms: Pseudonyms, read_ahead: Sequence[Text]
) -> tuple[Message, ...]:
    """Le contexte du foyer, le fil, les lectures d'avance, puis la demande et la date : ce qui change le plus
    vient en dernier. Ce que la personne a écrit est une donnée délimitée, jamais une consigne."""

    def mine(text: str) -> Text:
        return Text(delimit(Provenance.MINE, pseudonyms.mask(text)))

    opening = [Text(pseudonyms.mask(state["household_context"].content))]
    if summary := state.get("summary"):
        opening.append(Text(f"{SUMMARY_LABEL}{delimit(Provenance.SUMMARY, pseudonyms.mask(summary))}"))
    messages = [Message(Role.USER, tuple(opening))]
    for message in [*state.get("earlier", []), *state.get("messages", [])]:
        text = plain_text(message["segments"])
        if message["role"] == "person":
            messages.append(Message(Role.USER, (mine(text),)))
        else:
            messages.append(Message(Role.MODEL, (Text(pseudonyms.mask(text)),)))
    demands = [mine(demand) for demand in [*filter(None, [state.get("resumed")]), state["demand"]]]
    situation = Text(f"Nous sommes le {WEEKDAYS[today.weekday()]} {today.isoformat()}.")
    messages.append(Message(Role.USER, (*read_ahead, *demands, *_other_member(pseudonyms), situation)))
    return _alternate(messages)


def _other_member(pseudonyms: Pseudonyms) -> tuple[Text, ...]:
    """Un prénom masqué ne dit pas qui il est : sans cela, « ⟦n1⟧ a mangé quoi ? » se lit comme une question
    sur soi."""
    markers = pseudonyms.other_member_markers()
    if not markers:
        return ()
    verb = "est" if len(markers) == 1 else "désignent"
    return (
        Text(f"{' et '.join(markers)} {verb} l'autre membre du foyer : lis ses données avec qui = l_autre."),
    )


def number_sources(opening: tuple[Message, ...], exchanges: list[Message]) -> Iterator[str]:
    """Ce dont un nombre de la réponse peut venir : ce que le modèle a lu (contexte, fil, lectures d'avance,
    demande, date) et les résultats de ses outils, `calculer` compris ; jamais ce qu'il écrit dans ce tour."""
    for message in opening:
        yield from (block.text for block in message.blocks if isinstance(block, Text))
    for message in exchanges:
        yield from (block.content for block in message.blocks if isinstance(block, ToolResult))


def _segments(said: str, closing: str, destination: Destination | None) -> list[Segment]:
    if not said and not closing and destination is not None:
        return [
            Segment(t="txt", v="Je te propose d'ouvrir "),
            Segment(t="gras", v=destination.title),
            Segment(t="txt", v="."),
        ]
    parser = SegmentParser()
    text = " ".join(part for part in (said, closing) if part)
    return merge([*parser.feed(text), *parser.close()])


async def _answer(
    segments: list[Segment],
    action: Go | None,
    result: Mapping[str, Any],
    turn: TurnContext,
    read_reduced: ReducedReader,
) -> Answer:
    """Servie en mode réduit, la réponse le dit d'abord : le modèle qui a répondu, ce qu'il lui reste, l'heure
    du retour à la normale."""
    mode = result.get("mode", "normal")
    if mode != "reduced":
        return Answer(
            segments=segments,
            action=action,
            mode=mode,
            back_at=result.get("back_at"),
            served_by=None,
            reduced_reason=None,
            remaining_today=None,
        )
    reduced = await read_reduced(turn.person, result["served_task"], result["served_link"])
    notice = announcement(reduced, turn.started_at) + (" " if segments else "")
    return Answer(
        segments=merge([Segment(t="txt", v=notice), *segments]),
        action=action,
        mode=mode,
        back_at=None if reduced.back_at is None else reduced.back_at.isoformat(),
        served_by=reduced.served_by,
        reduced_reason=reduced.reason,
        remaining_today=reduced.remaining_today,
    )


def _guarded_texts(state: ThreadState, fact: ProposedFact) -> Iterator[str]:
    """Ce que la garde de santé lit : la demande, les messages de la personne juste avant, le message d'un
    tour coupé, le résumé du fil et le nom de l'aliment."""
    yield state["demand"]
    thread = [*state.get("earlier", []), *state.get("messages", [])]
    person = [message for message in thread if message["role"] == "person"]
    yield from (plain_text(message["segments"]) for message in person[-GUARDED_MESSAGES:])
    yield from filter(None, [state.get("resumed"), state.get("summary"), fact.food_name])


def _screen_read(needed: Sequence[NeededData], exchanges: Sequence[Message]) -> ScreenId | None:
    """L'écran de la seule lecture qui en a un, faite d'avance ou par le modèle ; deux lectures n'en
    désignent aucun."""
    read = {READINGS[kind] for kind in needed if kind in READINGS} | {
        block.name for message in exchanges for block in message.blocks if isinstance(block, ToolCall)
    }
    screens = {READING_SCREENS[name] for name in read if name in READING_SCREENS}
    return screens.pop() if len(screens) == 1 else None


def _fact_segments(said: str, fact: ProposedFact) -> list[Segment]:
    parser = SegmentParser()
    return merge(
        [
            *parser.feed(said),
            *parser.close(),
            Segment(t="txt", v=f"{' ' if said else ''}Je peux retenir : "),
            Segment(t="gras", v=fact.label),
            Segment(t="txt", v=f" ({SCOPE_LABELS[fact.content.portee]})."),
        ]
    )


def build_answer_branch(
    *,
    router: Completer,
    registry: Registry,
    base: Base,
    blocks: BlockWriter,
    read_reduced: ReducedReader,
    clock: Callable[[], float] = time.monotonic,
    time_limit: float = BRANCH_TIMEOUT,
    prompt: Path = PROMPT_PATH,
) -> Branch:
    """La branche `repondre` du fil. `time_limit` : le temps du tour, depuis l'entrée dans la branche ; un
    appel au modèle ne part que si son échéance (`DEADLINE_SECONDS`) y tient, pour que le fil, qui coupe la
    branche à `BRANCH_TIMEOUT`, ne la coupe jamais au milieu d'un appel. Servie en mode réduit, la réponse
    le dit d'abord, avec ce que `read_reduced` lit des compteurs. `prompt` : la consigne, qu'une évaluation
    compare à une autre."""
    system = prompt.read_text(encoding="utf-8")
    lexicon = load_health_lexicon()
    tools = registry.tools_for(GRAPH)
    tool_names = frozenset(tool.name for tool in tools)

    def served(state: AnswerState, runtime: Runtime[AnswerContext], result: Result, link: str) -> AnswerState:
        turn = runtime.context
        message = result.as_message()
        requested = [block for block in message.blocks if isinstance(block, ToolCall)]
        guard = NumberGuard(allowed_numbers(number_sources(turn.opening, state["exchanges"])))
        text = guard.feed(result.text.strip()) + guard.close()
        if guard.withdrawn:
            logger.info(
                "Nombre sans source retiré de la réponse",
                extra={"ia_task": state["task"], "ia_outcome": NUMBER_WITHDRAWN},
            )
            runtime.stream_writer({"event": WITHDRAWN, "count": guard.withdrawn})
        withdrawn = state.get("withdrawn", 0) + guard.withdrawn
        light = state["task"] == TASKS["directe"]
        if light and (
            withdrawn >= ESCALATION_WITHDRAWALS or any(call.name not in PROPOSALS for call in requested)
        ):
            # Le fort repart du début du tour : rien du léger ne reste, la personne n'a qu'une réponse.
            return {
                "task": TASKS["outils"],
                "reason": ESCALATION,
                "exchanges": [],
                "link": None,
                "said": "",
                "withdrawn": 0,
                "correcting": False,
                "destination": None,
                "fact": None,
                "setting": None,
                "money": None,
                "reply": None,
            }
        if state.get("correcting"):
            # Une reprise qui demande un outil ou invente encore ne remplace rien : la réponse reste filtrée.
            if not requested and not guard.withdrawn:
                return {"said": text, "issue": "ok"}
            return {"issue": "ok"}
        update: AnswerState = {
            "exchanges": [*state["exchanges"], message],
            "link": link,
            "said": " ".join(part for part in (state.get("said", ""), text) if part),
            "withdrawn": withdrawn,
        }
        if requested:
            return update
        if withdrawn:
            update["exchanges"] = [*update["exchanges"], Message(Role.USER, (Text(CORRECTION),))]
            return update | {"correcting": True, "reason": NUMBER_WITHDRAWN}
        return update | {"issue": "ok"}

    async def call_model(state: AnswerState, runtime: Runtime[AnswerContext]) -> AnswerState:
        turn = runtime.context
        model_calls = state.get("model_calls", 0)
        correcting = state.get("correcting", False)
        if model_calls == MAX_MODEL_CALLS or clock() + DEADLINE_SECONDS > turn.deadline:
            # Sans place pour la reprise, la réponse est finie : elle reste sans le nombre retiré.
            return {"issue": "ok" if correcting else "limite_du_tour"}
        outcome = await router.complete(
            Request(
                graph=GRAPH,
                node=CALL_MODEL,
                task=state["task"],
                household_id=turn.household,
                person_id=turn.tools.person,
                turn_id=turn.turn,
                system=system,
                messages=(*turn.opening, *state["exchanges"]),
                tools=tools,
                member_names=turn.member_names,
                carries_health_data=turn.carries_health_data,
                keep_link=state.get("link"),
                reason=state.get("reason"),
            )
        )
        model_calls += 1
        match outcome:
            case Served(value=result, link=link, mode=mode):
                return served(state, runtime, result, link) | {
                    "model_calls": model_calls,
                    "mode": mode.value,
                    "served_task": state["task"],
                    "served_link": link,
                }
            case Unavailable(reason=UnavailableReason.LIMIT, back_at=back_at):
                rest: AnswerState = {
                    "model_calls": model_calls,
                    "mode": "rest",
                    "back_at": None if back_at is None else back_at.isoformat(),
                }
                return rest | {"issue": "ok" if correcting else "quota"}
            case _ if correcting:
                return {"model_calls": model_calls, "issue": "ok"}
            case Restart():
                # Le maillon gardé n'a pas répondu : le tour repart sur toute la chaîne, sans ses échanges.
                return {
                    "model_calls": model_calls,
                    "exchanges": [],
                    "link": None,
                    "said": "",
                    "withdrawn": 0,
                    "destination": None,
                    "fact": None,
                    "setting": None,
                    "money": None,
                    "reply": None,
                }
            case Declined():
                return {"model_calls": model_calls, "issue": "refus_modele"}
            case Unavailable():
                return {"model_calls": model_calls, "issue": "panne"}

    async def run_tools(state: AnswerState, runtime: Runtime[AnswerContext]) -> AnswerState:
        requested = _requested(state)
        tool_calls = state.get("tool_calls", 0) + len(requested)
        if tool_calls > MAX_TOOL_CALLS:
            return {"issue": "limite_du_tour"}
        turn = runtime.context
        # Le nom d'un outil du registre, jamais un texte du modèle : le front en fait son libellé.
        runtime.stream_writer(
            {
                "event": "etat",
                "etat": "outil",
                "outils": [call.name for call in requested if call.name in tool_names],
            }
        )
        outcomes = await registry.run_all(GRAPH, requested, turn.tools)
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
        facts = [outcome.fact for outcome in outcomes if outcome.fact is not None]
        if facts:
            update["fact"] = facts[-1]
        for outcome in outcomes:
            if outcome.setting is not None or outcome.money is not None or outcome.reply is not None:
                update |= {
                    "setting": outcome.setting,
                    "money": outcome.money,
                    "reply": outcome.reply,
                    "issue": "ok",
                }
        return update

    async def validate_proposal(state: AnswerState, runtime: Runtime[AnswerContext]) -> AnswerState:
        """Le message ne fait que proposer un écran, un fait, un réglage, une dépense ou une avance : le
        serveur le valide, et le tour finit sans rappeler le modèle ; refusé, le refus retourne au modèle, qui
        l'explique."""
        update = await run_tools(state, runtime)
        if "issue" not in update and ("destination" in update or "fact" in update):
            update["issue"] = "ok"
        return update

    def after_model(state: AnswerState) -> str:
        if state.get("issue") is not None:
            return END
        if state.get("correcting") or not state["exchanges"]:
            return CALL_MODEL
        if all(call.name in PROPOSALS for call in _requested(state)):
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
        # L'échéance compte aussi les lectures d'avance.
        deadline = clock() + time_limit
        pseudonyms = Pseudonyms(turn.member_names, turn.other_member_name)
        tool_context = ToolContext(
            base=base, person=turn.person, viewer=turn.viewer, today=turn.today, aliases=TurnAliases()
        )
        read_ahead = await prefetch(registry, state.get("data_needed", []), tool_context, pseudonyms)
        result = await compiled.ainvoke(
            {"task": TASKS[state.get("difficulty") or "directe"], "exchanges": []},
            context=AnswerContext(
                household=turn.household,
                turn=turn.turn,
                member_names=turn.member_names,
                opening=turn_opening(state, turn.today, pseudonyms, read_ahead),
                carries_health_data=state["household_context"].carries_health_data,
                pseudonyms=pseudonyms,
                tools=tool_context,
                deadline=deadline,
            ),
            # Sans saver, rien à écrire (voir `navigation_branch`).
            durability="exit",
        )
        issue = result["issue"]
        assert issue is not None  # noqa: S101  # chaque fin du graphe pose son issue
        said = pseudonyms.unmask(result.get("said", ""))
        # Un réglage, une dépense, une avance ou la phrase du serveur est toute la réponse : ni la prose du
        # modèle, ni un fait, ni un écran.
        setting, money, server_reply = result.get("setting"), result.get("money"), result.get("reply")
        if setting is not None:
            block = await blocks.create_setting(turn, setting)
            answer = await _answer(list(setting.summary), None, result, turn, read_reduced)
            return {"answer": answer, "pending_block": block}
        if money is not None:
            block = await blocks.create_money(turn, money)
            answer = await _answer(list(money.content.summary), None, result, turn, read_reduced)
            return {"answer": answer, "pending_block": block}
        if server_reply is not None:
            segments = [Segment(t="txt", v=pseudonyms.unmask(server_reply))]
            return {"answer": await _answer(segments, None, result, turn, read_reduced)}
        fact = result.get("fact")
        if fact is not None and issue == "ok":
            # Un bloc en attente par fil : le fait l'emporte sur un écran proposé dans le même tour.
            content = fact.content
            if content.categorie in AVOIDANCE:
                if lexicon.mentioned_in(_guarded_texts(state, fact)):
                    segments = [Segment(t="txt", v=HEALTH_REPLY)]
                    return {"answer": await _answer(segments, None, result, turn, read_reduced)}
                content = content.model_copy(update={"garde_sante": False})
            block = await blocks.create_fact(turn, content)
            answer = await _answer(_fact_segments(said, fact), None, result, turn, read_reduced)
            return {"answer": answer, "pending_block": block}
        destination = result.get("destination")
        if destination is None and issue == "ok":
            screen = _screen_read(state.get("data_needed", []), result.get("exchanges", []))
            if screen is not None:
                offer = ToolCall(NAVIGATION, {"ecran": screen.value})
                destination = (await registry.run(GRAPH, offer, tool_context)).destination
        action = (
            None
            if destination is None
            else Go(
                type="go", screen=destination.screen, title=destination.title, params=dict(destination.params)
            )
        )
        if issue == "quota":
            back_at = result.get("back_at")
            closing = rest_notice(
                None if back_at is None else datetime.fromisoformat(back_at), turn.started_at
            )
        else:
            closing = _CLOSINGS[issue]
        return {
            "answer": await _answer(_segments(said, closing, destination), action, result, turn, read_reduced)
        }

    return answer
