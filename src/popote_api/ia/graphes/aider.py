"""La branche `aider` du fil : expliquer comment se servir de l'appli (plan 0.5 IA, I19).

Le modèle (tâche `aider`) ne lit que le manuel, notre texte, en consigne, et la question de la personne, en
donnée. Une fonction que le manuel ne dit pas est dite absente, dans un texte fixe. Chaque réponse porte un
bouton vers l'écran qui répond, ou vers le plus proche qui s'ouvre à la personne sans geste lourd :
l'assistant ne propose jamais de lui-même un écran sensible (`ecrans.yaml`). Sans modèle, la section la plus
proche répond telle quelle. La branche n'écrit rien.
"""

from datetime import date
from pathlib import Path
from string import Template
from typing import Final

from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field

from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit
from popote_api.ia.graphes.etat import ANSWER_MODES, Answer, AnswerMode, ThreadState, TurnContext
from popote_api.ia.graphes.naviguer import Go
from popote_api.ia.graphes.parent import Branch, calls_for_help
from popote_api.ia.manuel import SECTION_SEPARATOR, Manual, Section
from popote_api.ia.outils.ecrans import Catalogue, Screen, Viewer
from popote_api.ia.outils.ecrans_ids import ScreenId
from popote_api.ia.retenue_chiffres import NumberGuard, allowed_numbers
from popote_api.ia.routeur import Request, Served, Structurer, Unavailable, UnavailableReason
from popote_api.ia.segments import Segment, SegmentParser, merge

NOT_IN_APP: Final = "Ça n'existe pas dans l'appli pour l'instant."
CALLED_FOR_HELP: Final = (
    "Je suis là. Dis-moi ce que tu cherches à faire dans l'appli, ou signale ce qui ne marche pas."
)
BUG_SCREEN: Final = ScreenId.REGLAGES_AIDE_BUG
NOT_FOUND: Final = "Je ne trouve rien là-dessus dans l'appli."
PROMPT_PATH = Path(__file__).parents[1] / "prompts" / "aider" / "aider.v1.md"
HOME: Final = "/"


class HelpReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exists: bool
    answer: str = Field(max_length=1_000)
    screen: ScreenId | None


def proposable(screen: Screen | None, viewer: Viewer) -> bool:
    return screen is not None and screen.opens_for(viewer) and not screen.sensitive


def destination(screen_id: str | None, catalogue: Catalogue, viewer: Viewer, today: date) -> Go:
    """L'écran nommé, sinon le plus proche en remontant son chemin qui s'ouvre à la personne sans geste
    lourd ; l'accueil en dernier recours."""
    screens = {screen.id: screen for screen in catalogue.screens}
    path = screen_id or HOME
    while path != HOME and not proposable(screens.get(path), viewer):
        path = path.rsplit("/", 1)[0] or HOME
    screen = screens[path]
    return Go(type="go", screen=screen.id, title=screen.title, params=screen.settle_params({}, viewer, today))


def help_system(prompt: Template, manual: Manual, demand: str) -> str:
    return prompt.substitute(
        manual=SECTION_SEPARATOR.join(section.rendered for section in manual.relevant(demand))
    )


def help_message(demand: str, pseudonyms: Pseudonyms) -> Message:
    return Message(Role.USER, (Text(delimit(Provenance.MINE, pseudonyms.mask(demand))),))


def without_model(demand: str) -> list[Segment] | None:
    """Un appel à l'aide sans autre mot ne dit pas ce qu'on cherche : le manuel n'a rien à en dire, et « ça
    n'existe pas » serait faux. Popote demande, et offre de signaler un bug (BUG_SCREEN)."""
    if not calls_for_help(demand):
        return None
    return [Segment(t="txt", v=CALLED_FOR_HELP)]


def explained(
    reply: HelpReply | None, demand: str, system: str, manual: Manual, pseudonyms: Pseudonyms
) -> tuple[list[Segment], str | None]:
    """Ce que dit la réponse, et l'écran qu'elle désigne avant qu'on le règle sur la personne. Sans réponse du
    modèle, la section la plus proche."""
    best = manual.best(demand)
    fallback = None if best is None else best.screen
    if reply is None:
        return _from_manual(best), fallback
    screen = reply.screen or fallback
    if not reply.exists:
        return [Segment(t="txt", v=NOT_IN_APP)], screen
    if not reply.answer.strip():
        return _from_manual(best), screen
    guard = NumberGuard(allowed_numbers([system, demand]))
    return _parsed(pseudonyms.unmask(guard.feed(reply.answer) + guard.close())), screen


def _parsed(text: str) -> list[Segment]:
    parser = SegmentParser()
    return merge([*parser.feed(text), *parser.close()])


def _from_manual(section: Section | None) -> list[Segment]:
    if section is None:
        return [Segment(t="txt", v=NOT_FOUND)]
    return [Segment(t="gras", v=section.title), Segment(t="txt", v=f"\n{section.text}")]


def build_help_branch(router: Structurer, catalogue: Catalogue, manual: Manual) -> Branch:
    prompt = Template(PROMPT_PATH.read_text(encoding="utf-8"))

    async def help_with_app(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        turn = runtime.context
        demand = state["demand"]
        pseudonyms = Pseudonyms(turn.member_names, turn.other_member_name)
        if (asked := without_model(demand)) is not None:
            return {
                "answer": Answer(
                    segments=asked,
                    action=destination(BUG_SCREEN, catalogue, turn.viewer, turn.today),
                    mode="normal",
                    back_at=None,
                    served_by=None,
                    reduced_reason=None,
                    remaining_today=None,
                )
            }
        system = help_system(prompt, manual, demand)
        outcome = await router.structure(
            Request(
                graph="aider",
                node="aider",
                task="aider",
                household_id=turn.household,
                person_id=turn.person,
                turn_id=turn.turn,
                system=system,
                messages=(help_message(demand, pseudonyms),),
                member_names=turn.member_names,
            ),
            HelpReply,
        )
        reply: HelpReply | None = None
        back_at: str | None = None
        mode: AnswerMode = "normal"
        match outcome:
            case Served(value=structured, mode=served_mode):
                reply, mode = structured.value, ANSWER_MODES[served_mode]
            case Unavailable(reason=UnavailableReason.LIMIT, back_at=limit_back_at):
                mode = "rest"
                back_at = None if limit_back_at is None else limit_back_at.isoformat()
        segments, screen = explained(reply, demand, system, manual, pseudonyms)
        action = destination(screen, catalogue, turn.viewer, turn.today)
        answer = Answer(
            segments=segments,
            action=action,
            mode=mode,
            back_at=back_at,
            served_by=None,
            reduced_reason=None,
            remaining_today=None,
        )
        return {"answer": answer}

    return help_with_app
