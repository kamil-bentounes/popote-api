"""Le graphe `naviguer` : emmener la personne au bon écran (plan 0.5 IA, I10).

`resolve` trouve sans modèle ce qui se trouve sans lui : un mot de bug (la demande ne part alors jamais à un
modèle, spec Foyer § 10.1) ou un nom exact. `choose` demande le reste au modèle (tâche `aiguillage`) sur la
seule demande de la personne, sans aucune donnée d'autrui ; sans modèle, ou sans foyer pour en compter le
quota, la recherche dans le catalogue répond. `validate` ne garde qu'un écran ouvert à la personne et des
paramètres valides, jamais devinés.

Le graphe n'écrit rien : son action est un bouton que le front exécute au tap.
"""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from string import Template
from typing import Any, Final, Literal, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field, create_model

from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit
from popote_api.ia.outils.ecrans import Catalogue, DateParam, IntegerParam, ModelParam, Screen, Viewer, fold
from popote_api.ia.outils.ecrans_ids import ScreenId
from popote_api.ia.routeur import Request, Served, Structurer

# En dessous, le modèle hésite : deux boutons plutôt qu'une supposition.
CONFIDENCE_FLOOR: Final = 0.6
QUESTION: Final = "Tu veux aller où ?"
PROMPT_PATH = Path(__file__).parents[1] / "prompts" / "naviguer" / "choisir.v1.md"
WEEKDAYS: Final = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
# Les nœuds portent le nom que l'appel au modèle trace : le chemin d'un tour range chaque appel dans son pas.
RESOLVE: Final = "resoudre"
CHOOSE: Final = "choisir"
VALIDATE: Final = "valider"
SHOPPING_LIST: Final = ScreenId.COURSES
# Retoucher la liste (« ajoute du lait aux courses ») : aucun plan ne donne à Popote d'écrire la liste. La
# demande commence par le verbe, au plus après une politesse, puis nomme la liste derrière une préposition :
# « j'ai fait les courses », « qu'est-ce qui reste sur la liste ? » ou « il reste des œufs ? sinon ajoute-les
# aux courses » restent au modèle, qui répond à la question.
_SHOPPING_EDIT: Final = re.compile(
    r"(?:(?:tu peux|tu pourrais|peux tu|pourrais tu|est ce que tu peux|s il te plait|stp|merci de) )?"
    r"(?:(?:r?ajout|enlev|retir|supprim|(?:de)?coch)\w*|(?:re)?mets|(?:re)?mettre)\b"
    r".*\b(?:aux|a la|a ma|sur la|sur ma|dans la|dans ma|dans les|dans mes|de la|de ma|des|de mes)"
    r" (?:courses|liste(?: de| des)? courses|liste(?! de?s? ))\b"
)


@dataclass(frozen=True, slots=True, kw_only=True)
class NavigationContext:
    """Ce que le tour sait de la personne : hors de l'état, donc jamais dans un point de contrôle."""

    person: UUID
    turn: UUID
    viewer: Viewer
    member_names: tuple[str, ...]
    today: date


class Go(TypedDict):
    type: Literal["go"]
    screen: str
    title: str
    params: dict[str, str | int]


class Ask(TypedDict):
    type: Literal["ask"]
    question: str
    choices: list[Go]


class Choice(TypedDict):
    """Un ou deux écrans, le premier d'abord ; `sure` : le premier sans hésiter."""

    screens: list[str]
    sure: bool
    params: dict[str, Any]


class NavigationState(TypedDict, total=False):
    demand: str
    choice: Choice | None
    action: Go | Ask | None


def _describe(param: ModelParam) -> str:
    match param:
        case DateParam():
            return f"`{param.name}` (une date AAAA-MM-JJ, d'aujourd'hui à {param.max_days_ahead} jours)"
        case IntegerParam():
            return f"`{param.name}` (un entier de {param.minimum} à {param.maximum})"


def choice_schema(catalogue: Catalogue) -> type[BaseModel]:
    """La sortie stricte : l'écran dans l'énumération générée, chaque paramètre présent et nul s'il manque."""
    params: dict[str, Any] = {
        param.name: (
            str | None if isinstance(param, DateParam) else int | None,
            Field(description=_describe(param)),
        )
        for param in catalogue.model_params
    }
    closed = ConfigDict(extra="forbid")
    return create_model(
        "ScreenChoice",
        __config__=closed,
        screen=(ScreenId | None, ...),
        alternative=(ScreenId | None, ...),
        confidence=(float, ...),
        params=(create_model("ScreenParams", __config__=closed, **params), ...),
    )


def navigation_system(prompt: Template, catalogue: Catalogue, viewer: Viewer, today: date) -> str:
    """Les consignes et les seuls écrans ouverts à la personne : le modèle ne voit pas les autres."""
    lines: list[str] = []
    for screen in catalogue.screens:
        if not screen.opens_for(viewer):
            continue
        line = f"- `{screen.id}` « {screen.title} » : {screen.summary}"
        if screen.intents:
            line += " Par exemple : " + ", ".join(f"« {intent} »" for intent in screen.intents) + "."
        if screen.model_params:
            line += " Paramètres : " + ", ".join(map(_describe, screen.model_params)) + "."
        lines.append(line)
    return prompt.substitute(
        today=f"{WEEKDAYS[today.weekday()]} {today.isoformat()}", screens="\n".join(lines)
    )


def model_choice(output: BaseModel) -> Choice | None:
    data = output.model_dump(mode="json")
    if data["screen"] is None:
        return None
    screens = list(
        dict.fromkeys(screen for screen in (data["screen"], data["alternative"]) if screen is not None)
    )
    return Choice(screens=screens, sure=data["confidence"] >= CONFIDENCE_FLOOR, params=data["params"])


def search_choice(catalogue: Catalogue, demand: str, viewer: Viewer) -> Choice | None:
    """Sans modèle : les écrans du catalogue dont la demande porte le nom."""
    found = catalogue.search(demand, viewer)
    if not found:
        return None
    return Choice(screens=[screen.id for screen in found[:2]], sure=len(found) == 1, params={})


def edits_the_shopping_list(demand: str) -> bool:
    return _SHOPPING_EDIT.match(fold(demand)) is not None


def rule_choice(catalogue: Catalogue, demand: str) -> Choice | None:
    """Ce qui se trouve sans modèle : un mot de bug, un nom exact, ou la liste qu'on voudrait retoucher."""
    screen = catalogue.by_keyword(demand) or catalogue.exact(demand)
    if screen is not None:
        return Choice(screens=[screen.id], sure=True, params={})
    if edits_the_shopping_list(demand):
        return Choice(screens=[SHOPPING_LIST], sure=True, params={})
    return None


def navigation_message(demand: str, member_names: tuple[str, ...]) -> Message:
    return Message(Role.USER, (Text(delimit(Provenance.MINE, Pseudonyms(member_names).mask(demand))),))


def settle(choice: Choice | None, catalogue: Catalogue, viewer: Viewer, today: date) -> Go | Ask | None:
    """Un écran ouvert à la personne et des paramètres valides, jamais devinés ; deux écrans sans certitude
    sont une question."""
    if choice is None:
        return None
    screens = [catalogue.screen(screen_id) for screen_id in choice["screens"]]
    if choice["sure"] and screens[0].opens_for(viewer):
        return _go(screens[0], choice["params"], viewer, today)
    reachable = [screen for screen in screens if screen.opens_for(viewer)]
    if len(reachable) == 2:
        choices = [_go(screen, choice["params"], viewer, today) for screen in reachable]
        return Ask(type="ask", question=QUESTION, choices=choices)
    return None


def _go(screen: Screen, proposed: dict[str, Any], viewer: Viewer, today: date) -> Go:
    params = screen.settle_params(proposed, viewer, today)
    return Go(type="go", screen=screen.id, title=screen.title, params=params)


def build_navigate_graph(
    router: Structurer, catalogue: Catalogue
) -> CompiledStateGraph[NavigationState, NavigationContext, NavigationState, NavigationState]:
    schema = choice_schema(catalogue)
    prompt = Template(PROMPT_PATH.read_text(encoding="utf-8"))

    def resolve(state: NavigationState) -> NavigationState:
        return {"choice": rule_choice(catalogue, state["demand"])}

    def after_resolve(state: NavigationState) -> Literal["choisir", "valider"]:
        return CHOOSE if state["choice"] is None else VALIDATE

    async def choose(state: NavigationState, runtime: Runtime[NavigationContext]) -> NavigationState:
        context = runtime.context
        household = context.viewer.household
        if household is not None:
            request = Request(
                graph="naviguer",
                node=CHOOSE,
                task="aiguillage",
                household_id=household,
                person_id=context.person,
                turn_id=context.turn,
                system=navigation_system(prompt, catalogue, context.viewer, context.today),
                messages=(navigation_message(state["demand"], context.member_names),),
                member_names=context.member_names,
            )
            outcome = await router.structure(request, schema)
            if isinstance(outcome, Served):
                return {"choice": model_choice(outcome.value.value)}
        return {"choice": search_choice(catalogue, state["demand"], context.viewer)}

    def validate(state: NavigationState, runtime: Runtime[NavigationContext]) -> NavigationState:
        context = runtime.context
        return {"action": settle(state["choice"], catalogue, context.viewer, context.today)}

    graph = StateGraph(NavigationState, context_schema=NavigationContext)
    graph.add_node(RESOLVE, resolve)
    graph.add_node(CHOOSE, choose)
    graph.add_node(VALIDATE, validate)
    graph.add_edge(START, RESOLVE)
    graph.add_conditional_edges(RESOLVE, after_resolve)
    graph.add_edge(CHOOSE, VALIDATE)
    graph.add_edge(VALIDATE, END)
    # Sans interruption, rien à reprendre : appelé depuis le graphe parent, il hériterait sinon de son saver.
    return graph.compile(checkpointer=False, name="naviguer")
