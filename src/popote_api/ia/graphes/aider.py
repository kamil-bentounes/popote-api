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
from popote_api.ia.graphes.etat import ANSWER_MODES, Answer, ThreadState, TurnContext
from popote_api.ia.graphes.naviguer import Go, Structurer
from popote_api.ia.graphes.parent import Branch
from popote_api.ia.manuel import SECTION_SEPARATOR, Manual, Section
from popote_api.ia.outils.ecrans import Catalogue, Screen, Viewer
from popote_api.ia.outils.ecrans_ids import ScreenId
from popote_api.ia.retenue_chiffres import NumberGuard, allowed_numbers
from popote_api.ia.routeur import Request, Served, Unavailable, UnavailableReason
from popote_api.ia.segments import Segment, SegmentParser, merge

NOT_IN_APP: Final = "Ça n'existe pas dans l'appli pour l'instant."
NOT_FOUND: Final = "Je ne trouve rien là-dessus dans l'appli."
PROMPT_PATH = Path(__file__).parents[1] / "prompts" / "aider" / "aider.v1.md"
HOME: Final = "/"


class HelpReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exists: bool
    answer: str = Field(max_length=1_000)
    screen: ScreenId | None


def _proposable(screen: Screen | None, viewer: Viewer) -> bool:
    return screen is not None and screen.opens_for(viewer) and not screen.sensitive


def _destination(screen_id: str | None, catalogue: Catalogue, viewer: Viewer, today: date) -> Go:
    """L'écran nommé, sinon le plus proche en remontant son chemin qui s'ouvre à la personne sans geste
    lourd ; l'accueil en dernier recours."""
    screens = {screen.id: screen for screen in catalogue.screens}
    path = screen_id or HOME
    while path != HOME and not _proposable(screens.get(path), viewer):
        path = path.rsplit("/", 1)[0] or HOME
    screen = screens[path]
    return Go(type="go", screen=screen.id, title=screen.title, params=screen.settle_params({}, viewer, today))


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
        manual_text = SECTION_SEPARATOR.join(section.rendered for section in manual.relevant(demand))
        outcome = await router.structure(
            Request(
                graph="aider",
                node="aider",
                task="aider",
                household_id=turn.household,
                person_id=turn.person,
                turn_id=turn.turn,
                system=prompt.substitute(manual=manual_text),
                messages=(Message(Role.USER, (Text(delimit(Provenance.MINE, pseudonyms.mask(demand))),)),),
                member_names=turn.member_names,
            ),
            HelpReply,
        )
        best = manual.best(demand)
        fallback_screen = None if best is None else best.screen
        match outcome:
            case Served(value=structured, mode=mode):
                reply = structured.value
                screen = reply.screen or fallback_screen
                if not reply.exists:
                    segments = [Segment(t="txt", v=NOT_IN_APP)]
                elif reply.answer.strip():
                    guard = NumberGuard(allowed_numbers([manual_text, demand]))
                    segments = _parsed(pseudonyms.unmask(guard.feed(reply.answer) + guard.close()))
                else:
                    segments = _from_manual(best)
                answer_mode, back_at = ANSWER_MODES[mode], None
            case Unavailable(reason=UnavailableReason.LIMIT, back_at=limit_back_at):
                segments, screen = _from_manual(best), fallback_screen
                answer_mode = "rest"
                back_at = None if limit_back_at is None else limit_back_at.isoformat()
            case _:
                segments, screen = _from_manual(best), fallback_screen
                answer_mode, back_at = "normal", None
        action = _destination(screen, catalogue, turn.viewer, turn.today)
        return {"answer": Answer(segments=segments, action=action, mode=answer_mode, back_at=back_at)}

    return help_with_app
