"""L'état du graphe parent « fil » et le contexte d'un tour (plan 0.5 IA, I7b).

L'état est gardé dans les points de contrôle : il ne porte que des types simples (la sérialisation est
stricte, `memoire.py`) et rien que le modèle ou le client puisse écrire n'y décide de l'identité. Le
contexte du tour (`TurnContext`) entre par `context=` : hors de l'état, il n'est dans aucun point de contrôle.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Final, Literal, TypedDict
from uuid import UUID

from langgraph.channels.untracked_value import UntrackedValue

from popote_api.ia.graphes.naviguer import Ask, Go
from popote_api.ia.outils.ecrans import Viewer
from popote_api.ia.segments import Segment
from popote_api.schemas.assistant import LimitCause

Route = Literal["repondre", "naviguer", "noter_repas"]
# `directe` : un modèle léger suffit ; `outils` : la chaîne du fort, pour croiser des données ou calculer.
Difficulty = Literal["directe", "outils"]
# Ce que `repondre` lit avant d'appeler le modèle (`ia/precharge.py`) ; une liste fermée.
NeededData = Literal["journee", "semaine", "frigo", "courses", "budget", "recettes", "foyer"]
Issue = Literal["repondu", "panne"]
# Les messages plus anciens sortent de l'état ; leur résumé viendra avec la tâche `resumer`.
MAX_MESSAGES: Final = 12


class BlockRef(TypedDict):
    id: str
    version: int


class ThreadMessage(TypedDict):
    """Un message du fil tel que `GET /threads/{id}` le relit (`schemas/assistant.py`) : `at` en ISO 8601."""

    role: Literal["person", "assistant"]
    at: str
    segments: list[Segment]
    block_ref: BlockRef | None


# Ce que la personne voit du service (`trace.Mode`) : complet, réduit, ou au repos faute de maillon.
AnswerMode = Literal["normal", "reduced", "rest"]


class Answer(TypedDict):
    """`mode` : celui du dernier appel au modèle ; `back_at` (ISO 8601) : le retour d'un maillon au repos, ou
    le retour à la normale en mode réduit. `served_by`, `reduced_reason`, `remaining_today` : nuls hors du
    mode réduit (`mode_reduit.Reduced`)."""

    segments: list[Segment]
    action: Go | Ask | None
    mode: AnswerMode
    back_at: str | None
    served_by: str | None
    reduced_reason: LimitCause | None
    remaining_today: int | None


def keep_latest(current: list[ThreadMessage], new: list[ThreadMessage]) -> list[ThreadMessage]:
    return [*current, *new][-MAX_MESSAGES:]


def latest_issue(_current: Issue | None, new: Issue | None) -> Issue | None:
    """Deux nœuds d'un même pas peuvent tomber ensemble (le contexte et l'aiguillage) : chacun dit `panne`."""
    return new


class ThreadState(TypedDict, total=False):
    # Les copies de contrôle : l'identité d'exécution vient de la session, par `TurnContext`.
    thread_id: str
    person_id: str
    messages: Annotated[list[ThreadMessage], keep_latest]
    demand: str
    # Le message d'un tour mort en route, relu par `fil.open_turn` : il entre une fois, avant `demand`.
    resumed: str | None
    # La lecture du foyer de ce tour, jamais écrite dans un point de contrôle.
    household_context: Annotated[str, UntrackedValue(str)]
    route: Route | None
    difficulty: Difficulty | None
    data_needed: list[NeededData]
    answer: Answer | None
    issue: Annotated[Issue | None, latest_issue]


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnContext:
    """Ce que la session sait du tour. `started_at` date les messages du tour ; `other_member_name` : le
    prénom de l'autre membre du foyer, l'un des `member_names`, qui remplace le jeton `⟦autre⟧` à
    l'affichage."""

    thread: UUID
    turn: UUID
    person: UUID
    household: UUID
    viewer: Viewer
    member_names: tuple[str, ...]
    other_member_name: str | None
    today: date
    started_at: datetime
