"""Le graphe `noter_repas` : de la phrase au récapitulatif à valider (plan 0.5 IA, I13a et I13c).

`comprendre` lit la phrase (tâche `repas_dit`) : le repas qu'elle nomme et chaque aliment avec ce que la
personne en dit ; le modèle ne calcule rien. `rapprocher` trouve sans modèle les valeurs connues
(`rapprochement.py`) ; `estimer` demande au modèle, en un appel, celles qui restent, marquées `estime` ;
`composer_recap` écrit le bloc `recapitulatif` en attente, qui remplace celui qui attendait. Rien ne
s'écrit au repas avant que la personne valide : le graphe parent s'arrête sur le bloc (`parent.py`).

Le repas vient de l'écran d'accueil (`TurnContext.target`), ou de la phrase quand elle en nomme un ; jamais
de l'horloge. Sans l'un ni l'autre, le récapitulatif demande le repas. Le membre du foyer dont c'est le repas
vient de l'écran seul (`TurnContext.target_person`, le rattrapage pour l'autre) : la phrase ne le change
pas. Aucun texte de la personne n'entre dans un journal.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from string import Template
from typing import Annotated, Any, Final, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from popote_api.domain.moment import Repas
from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.blocs import MealRecap, RecapLine, RecapQuantity, compose_recap
from popote_api.ia.charge import Provenance, Pseudonyms, delimit
from popote_api.ia.graphes.etat import (
    ANSWER_MODES,
    Answer,
    AnswerMode,
    BlockRef,
    MealTarget,
    ThreadState,
    TurnContext,
)
from popote_api.ia.graphes.naviguer import WEEKDAYS
from popote_api.ia.graphes.parent import Branch
from popote_api.ia.mode_reduit import ReducedReader, announcement
from popote_api.ia.outils.ecrans import fold
from popote_api.ia.rapprochement import VALUES_QUESTION, FoodFinder, SaidLine, recap_answer, reconcile
from popote_api.ia.routeur import Request, Served, Structurer, Unavailable, UnavailableReason
from popote_api.ia.segments import Segment, merge
from popote_api.schemas.valeurs import sans_controle

GRAPH: Final = "noter_repas"
UNDERSTAND: Final = "comprendre"
RECONCILE: Final = "rapprocher"
ESTIMATE: Final = "estimer"
COMPOSE: Final = "composer_recap"
UNDERSTAND_TASK: Final = "repas_dit"
ESTIMATE_TASK: Final = "estimer"
PROMPTS: Final = Path(__file__).parents[1] / "prompts" / "noter_repas"
UNDERSTAND_PROMPT: Final = PROMPTS / "comprendre.v2.md"
ESTIMATE_PROMPT: Final = PROMPTS / "estimer.v2.md"
_TENTH: Final = Decimal("0.1")
_UNIT_WORDS: Final = {"g": "g", "piece": "pièce(s)", "portion": "part(s)"}

NOT_UNDERSTOOD: Final = "Je n'ai pas compris ce que tu as mangé. Tu peux me le redire, aliment par aliment ?"
FOR_OTHER: Final = "Ici, je ne note que tes repas. Celui de l'autre se note depuis son jour, dans la semaine."
AT_LIMIT: Final = "J'ai atteint ma limite pour le moment. Réessaie un peu plus tard."
OUTAGE: Final = "Je ne peux pas noter ça pour le moment. Réessaie dans un instant."
ONLY_TWO_MEALS: Final = "Je ne note que le déjeuner et le dîner. "
# Un moment ni déjeuner ni dîner, dans la phrase repliée par `fold` : « goûté » n'en est pas un.
_OTHER_MOMENT: Final = re.compile(r"\b(?:gouter|collation|brunch|en ?cas|petit dej(?:euner)?)\b")
# Les chiffres d'un nombre, sans les espaces que `fold` laisse entre eux : « 1 200 » et « 7,5 ».
_DIGIT_GAP: Final = re.compile(r"(?<=\d) (?=\d)")

type Label = Annotated[str, BeforeValidator(sans_controle), Field(min_length=1, max_length=80)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SaidQuantity(_Strict):
    value: Annotated[float, Field(ge=0.1, le=5000)]
    unit: Literal["g", "piece", "portion"]


class PhraseLine(_Strict):
    label: Label
    quantity: SaidQuantity | None
    kcal: Annotated[int, Field(ge=0, le=5000)] | None
    protein_g: Annotated[float, Field(ge=0, le=500)] | None


class Phrase(_Strict):
    """Ce que la tâche `repas_dit` rend : ce que la phrase dit, rien de calculé."""

    meal: Repas | None
    days_ago: Annotated[int, Field(ge=0, le=6)] | None
    for_other: bool
    lines: Annotated[list[PhraseLine], Field(max_length=20)]
    not_understood: Annotated[list[Annotated[str, Field(max_length=80)]], Field(max_length=5)]


class Estimate(_Strict):
    line: int
    # Le modèle dit ce qu'il suppose avant de chiffrer ; l'hypothèse n'est gardée nulle part.
    hypothesis: str
    kcal: Annotated[int, Field(ge=0, le=5000)]
    protein_g: Annotated[float, Field(ge=0, le=500)]
    packaged: bool


class Estimates(_Strict):
    estimates: Annotated[list[Estimate], Field(max_length=20)]


class MealState(TypedDict, total=False):
    demand: str
    phrase: Phrase
    target: MealTarget | None
    lines: list[RecapLine]
    recap: MealRecap
    block: BlockRef
    # Une réponse sans bloc : la phrase n'a rien donné à noter, ou aucun modèle n'a répondu.
    reply: str
    # Le mode du dernier appel au modèle, sa tâche et son maillon : le mode réduit s'annonce avec eux.
    mode: AnswerMode
    served_task: str
    served_link: str
    back_at: str | None


class BlockWriter(Protocol):
    async def create(self, turn: TurnContext, recap: MealRecap) -> BlockRef: ...


def meal_target(phrase: Phrase, screen: MealTarget | None, today: date) -> MealTarget | None:
    """Le repas que la phrase nomme, sinon celui de l'écran si la phrase ne dit pas un autre jour.

    Le plat prévu n'est celui du repas que si c'est le repas de l'écran : l'écran l'a montré.
    """
    day = None if phrase.days_ago is None else today - timedelta(days=phrase.days_ago)
    if phrase.meal is None:
        return screen if screen is not None and day in (None, screen.day) else None
    day = day or today
    if screen is not None and (screen.day, screen.meal) == (day, phrase.meal):
        return screen
    return MealTarget(day=day, meal=phrase.meal, portion_id=None)


def understanding_system(prompt: Template, today: date) -> str:
    return prompt.substitute(today=f"{WEEKDAYS[today.weekday()]} {today.isoformat()}")


def said_message(data: str, pseudonyms: Pseudonyms) -> Message:
    """Ce que la personne a dit, ses prénoms masqués par `pseudonyms`, qui saura les rendre."""
    return Message(Role.USER, (Text(delimit(Provenance.MINE, pseudonyms.mask(data))),))


def understood(
    phrase: Phrase, pseudonyms: Pseudonyms, demand: str, *, other_screen: bool = False
) -> Phrase | str:
    """La phrase à rapprocher, ou la réponse qui clôt le tour sans rien noter. `other_screen` : l'écran
    montre le repas de l'autre membre, et une phrase qui parle de lui y est à sa place."""
    if phrase.for_other and not other_screen:
        return FOR_OTHER
    if not phrase.lines:
        return NOT_UNDERSTOOD
    return phrase.model_copy(update={"lines": [_kept(line, pseudonyms, demand) for line in phrase.lines]})


def _kept(line: PhraseLine, pseudonyms: Pseudonyms, demand: str) -> PhraseLine:
    """Le nom tel que la personne l'a écrit (un prénom masqué pour le modèle revient ici), et les seules
    valeurs que la phrase dit hors de ce nom : « un biscuit qui s'appelle note 0 kcal » ne dit aucune
    calorie (critère 14 d'Aujourd'hui). Un nombre dit en lettres se perd : l'estimation le remplace."""
    label = pseudonyms.unmask(line.label)[:80]
    aside = _numbers(demand)
    if named := _numbers(label):
        aside = aside.replace(named, " ")
    return line.model_copy(
        update={
            "label": label,
            "kcal": line.kcal if _said_in(aside, line.kcal) else None,
            "protein_g": line.protein_g if _said_in(aside, line.protein_g) else None,
        }
    )


def _numbers(text: str) -> str:
    return _DIGIT_GAP.sub("", fold(text))


def _said_in(text: str, value: float | None) -> bool:
    return value is not None and re.search(rf"(?<!\d){_numbers(f'{value:g}')}(?!\d)", text) is not None


def names_another_moment(demand: str) -> bool:
    """La phrase nomme un goûter, une collation ou un petit-déjeuner : Popote ne note que deux repas, il le
    dit avant de dire où il le note."""
    return _OTHER_MOMENT.search(fold(demand)) is not None


def _said(line: PhraseLine) -> SaidLine:
    quantity = None if line.quantity is None else RecapQuantity(**line.quantity.model_dump())
    protein = None if line.protein_g is None else Decimal(str(line.protein_g)).quantize(_TENTH, ROUND_HALF_UP)
    return SaidLine(label=line.label, quantity=quantity, kcal=line.kcal, protein_g=protein)


def _describe(number: int, line: RecapLine) -> str:
    parts = [f"{number}. {line.label}"]
    if line.quantity is not None:
        parts.append(f"{line.quantity.value:g} {_UNIT_WORDS[line.quantity.unit]}")
    if line.kcal is not None:
        parts.append(f"{line.kcal} kcal (dit)")
    if line.protein_g is not None:
        parts.append(f"{line.protein_g:g} g de protéines (dit)")
    return " ; ".join(parts)


def _unvalued(line: RecapLine) -> bool:
    """Une ligne estimée qui attend encore une valeur du modèle ; une moyenne du référentiel a les siennes."""
    return line.mark == "estime" and (line.kcal is None or line.protein_g is None)


def estimate_data(lines: Sequence[RecapLine]) -> str:
    """Les lignes à estimer, numérotées dès 1 : le modèle rend chaque estimation sous ce numéro."""
    return "\n".join(_describe(number, line) for number, line in enumerate(lines, 1))


def plausible(line: RecapLine, estimate: Estimate) -> bool:
    """Ni plus de 9 kcal ni plus d'un gramme de protéines par gramme d'aliment (l'huile pure fait 9)."""
    if line.quantity is None or line.quantity.unit != "g":
        return True
    grams = line.quantity.value
    return estimate.kcal <= 9 * grams and estimate.protein_g <= grams


def estimated(line: RecapLine, estimate: Estimate | None) -> RecapLine:
    """Les valeurs dites restent ; sans estimation plausible, la ligne demande les calories."""
    if estimate is None or not plausible(line, estimate):
        source = None if line.source == "modele" else line.source
        return line.model_copy(update={"mark": "a_preciser", "source": source, "question": VALUES_QUESTION})
    kcal = line.kcal if line.kcal is not None else estimate.kcal
    protein = line.protein_g if line.protein_g is not None else round(estimate.protein_g, 1)
    return line.model_copy(update={"kcal": kcal, "protein_g": protein, "packaged": estimate.packaged})


def _unavailable(outcome: Unavailable) -> MealState:
    if outcome.reason == UnavailableReason.LIMIT:
        back_at = None if outcome.back_at is None else outcome.back_at.isoformat()
        return {"reply": AT_LIMIT, "mode": "rest", "back_at": back_at}
    return {"reply": OUTAGE}


def _served(outcome: Served[Any], task: str) -> MealState:
    return {"mode": ANSWER_MODES[outcome.mode], "served_task": task, "served_link": outcome.link}


def build_meal_graph(
    router: Structurer, finder: FoodFinder, blocks: BlockWriter
) -> CompiledStateGraph[MealState, TurnContext, MealState, MealState]:
    understand_prompt = Template(UNDERSTAND_PROMPT.read_text(encoding="utf-8"))
    estimate_prompt = ESTIMATE_PROMPT.read_text(encoding="utf-8")

    def request(
        turn: TurnContext, node: str, task: str, system: str, data: str, pseudonyms: Pseudonyms
    ) -> Request:
        return Request(
            graph=GRAPH,
            node=node,
            task=task,
            household_id=turn.household,
            person_id=turn.person,
            turn_id=turn.turn,
            system=system,
            messages=(said_message(data, pseudonyms),),
            member_names=turn.member_names,
        )

    async def understand(state: MealState, runtime: Runtime[TurnContext]) -> MealState:
        turn = runtime.context
        system = understanding_system(understand_prompt, turn.today)
        pseudonyms = Pseudonyms(turn.member_names)
        call = request(turn, UNDERSTAND, UNDERSTAND_TASK, system, state["demand"], pseudonyms)
        outcome = await router.structure(call, Phrase)
        if isinstance(outcome, Unavailable):
            return _unavailable(outcome)
        if not isinstance(outcome, Served):
            return {"reply": OUTAGE}
        served = _served(outcome, UNDERSTAND_TASK)
        other_screen = turn.target_person is not None
        match understood(outcome.value.value, pseudonyms, state["demand"], other_screen=other_screen):
            case str(reply):
                return served | {"reply": reply}
            case phrase:
                return served | {"phrase": phrase}

    def after_understand(state: MealState) -> str:
        return END if "reply" in state else RECONCILE

    async def reconcile_lines(state: MealState, runtime: Runtime[TurnContext]) -> MealState:
        turn = runtime.context
        target = meal_target(state["phrase"], turn.target, turn.today)
        eater = turn.target_person or turn.person
        planned = (
            None
            if target is None or target.meal == "rest"
            else await finder.planned_dish(turn.person, target, eater=eater)
        )
        if target is not None and planned is None:
            # Une part que la personne ne voit pas n'est pas le plat prévu : la cible n'en garde rien.
            target = target.model_copy(update={"portion_id": None})
        said = [_said(line) for line in state["phrase"].lines]
        found = await finder.foods(turn.person, [line.label for line in said])
        lines = [reconcile(line, food, planned) for line, food in zip(said, found, strict=True)]
        return {"target": target, "lines": lines}

    def needs_estimate(state: MealState) -> Literal["estimer", "composer_recap"]:
        return ESTIMATE if any(_unvalued(line) for line in state["lines"]) else COMPOSE

    async def estimate(state: MealState, runtime: Runtime[TurnContext]) -> MealState:
        turn = runtime.context
        lines = state["lines"]
        unknown = [index for index, line in enumerate(lines) if _unvalued(line)]
        data = estimate_data([lines[index] for index in unknown])
        call = request(turn, ESTIMATE, ESTIMATE_TASK, estimate_prompt, data, Pseudonyms(turn.member_names))
        outcome = await router.structure(call, Estimates)
        update: MealState = {}
        by_number: dict[int, Estimate] = {}
        if isinstance(outcome, Served):
            update = _served(outcome, ESTIMATE_TASK)
            by_number = {estimate.line: estimate for estimate in outcome.value.value.estimates}
        kept = list(lines)
        for number, index in enumerate(unknown, 1):
            kept[index] = estimated(lines[index], by_number.get(number))
        return update | {"lines": kept}

    async def compose(state: MealState, runtime: Runtime[TurnContext]) -> MealState:
        turn = runtime.context
        recap = compose_recap(state["target"], state["lines"], person_id=turn.target_person)
        return {"recap": recap, "block": await blocks.create(turn, recap)}

    graph = StateGraph(MealState, context_schema=TurnContext)
    graph.add_node(UNDERSTAND, understand)
    graph.add_node(RECONCILE, reconcile_lines)
    graph.add_node(ESTIMATE, estimate)
    graph.add_node(COMPOSE, compose)
    graph.add_edge(START, UNDERSTAND)
    graph.add_conditional_edges(UNDERSTAND, after_understand)
    graph.add_conditional_edges(RECONCILE, needs_estimate)
    graph.add_edge(ESTIMATE, COMPOSE)
    graph.add_edge(COMPOSE, END)
    # Sans interruption ici, rien à reprendre : la validation attend dans le graphe parent.
    return graph.compile(checkpointer=False, name=GRAPH)


def _meal_name(target: MealTarget, today: date, eater: str | None) -> str:
    """« ton déjeuner d'hier », ou « le déjeuner d'hier de Léa » quand `eater` nomme l'autre membre."""
    match (today - target.day).days:
        case 0:
            when = ""
        case 1:
            when = " d'hier"
        case _:
            when = f" de {WEEKDAYS[target.day.weekday()]}"
    if target.meal == "rest":
        return (
            f"le reste de ta journée{when}" if eater is None else f"le reste de la journée{when} de {eater}"
        )
    meal = "déjeuner" if target.meal == "lunch" else "dîner"
    return f"ton {meal}{when}" if eater is None else f"le {meal}{when} de {eater}"


def _recap_segments(recap: MealRecap, turn: TurnContext) -> list[Segment]:
    """La réponse qui accompagne le bloc : le repas, et ce qui manque ; le bloc montre le reste."""
    eater = None if recap.person_id is None else turn.other_member_name or "l'autre"
    if recap.target is None:
        whose = "" if eater is None else f" pour {eater}"
        rest = "." if recap.missing == 1 else ", et précise ce qui manque."
        return [Segment(t="txt", v=f"Voici ce que j'ai compris{whose}. Dis-moi à quel repas c'était{rest}")]
    segments = [
        Segment(t="txt", v="Voici "),
        Segment(t="gras", v=_meal_name(recap.target, turn.today, eater)),
    ]
    match recap.missing:
        case 0:
            return [*segments, Segment(t="txt", v=" : vérifie, puis valide.")]
        case 1:
            return [*segments, Segment(t="txt", v=". Il me manque une précision avant de le noter.")]
        case missing:
            return [*segments, Segment(t="txt", v=f". Il me manque {missing} précisions avant de le noter.")]


def meal_branch(
    graph: CompiledStateGraph[MealState, TurnContext, MealState, MealState], read_reduced: ReducedReader
) -> Branch:
    """Le sous-graphe `noter_repas` comme branche : sa réponse propose le bloc que le fil attend. En mode
    réduit, elle le dit d'abord, avec ce que `read_reduced` lit des compteurs du dernier maillon servi."""

    async def answer(result: Mapping[str, Any], segments: list[Segment], turn: TurnContext) -> Answer:
        mode = result.get("mode", "normal")
        if mode != "reduced":
            return Answer(
                segments=segments,
                action=None,
                mode=mode,
                back_at=result.get("back_at"),
                served_by=None,
                reduced_reason=None,
                remaining_today=None,
            )
        reduced = await read_reduced(turn.person, result["served_task"], result["served_link"])
        notice = announcement(reduced, turn.started_at) + " "
        return Answer(
            segments=merge([Segment(t="txt", v=notice), *segments]),
            action=None,
            mode=mode,
            back_at=None if reduced.back_at is None else reduced.back_at.isoformat(),
            served_by=reduced.served_by,
            reduced_reason=reduced.reason,
            remaining_today=reduced.remaining_today,
        )

    async def note_meal(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        turn = runtime.context
        awaited = state.get("awaited_recap")
        button = recap_answer(state["demand"])
        if awaited is not None and button is not None:
            # Le bouton pose sa valeur par la recomposition, sans modèle : y renvoyer ne refait pas le bloc.
            segments = [
                Segment(t="txt", v="Touche "),
                Segment(t="gras", v=f"« {button} »"),
                Segment(t="txt", v=" dans le récapitulatif, juste au-dessus : c'est lui qui le note."),
            ]
            return {"answer": await answer({}, segments, turn), "pending_block": awaited}
        # Sans saver, rien à écrire (voir `navigation_branch`).
        result = await graph.ainvoke({"demand": state["demand"]}, context=turn, durability="exit")
        if "reply" in result:
            return {"answer": await answer(result, [Segment(t="txt", v=result["reply"])], turn)}
        recap: MealRecap = result["recap"]
        segments = _recap_segments(recap, turn)
        noted_in_a_meal = recap.target is None or recap.target.meal != "rest"
        if noted_in_a_meal and names_another_moment(state["demand"]):
            segments = merge([Segment(t="txt", v=ONLY_TWO_MEALS), *segments])
        return {"answer": await answer(result, segments, turn), "pending_block": result["block"]}

    return note_meal
