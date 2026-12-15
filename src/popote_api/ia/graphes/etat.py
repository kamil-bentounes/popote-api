"""L'état du graphe parent « fil » et le contexte d'un tour (plan 0.5 IA, I7b).

L'état est gardé dans les points de contrôle : il ne porte que des types simples (la sérialisation est
stricte, `memoire.py`) et rien que le modèle ou le client puisse écrire n'y décide de l'identité. Le
contexte du tour (`TurnContext`) entre par `context=` : hors de l'état, il n'est dans aucun point de contrôle.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Final, Literal, TypedDict
from uuid import UUID

from langgraph.channels.untracked_value import UntrackedValue
from pydantic import BaseModel, ConfigDict

from popote_api.domain.moment import RepasSaisi
from popote_api.ia.graphes.naviguer import Ask, Go
from popote_api.ia.outils.ecrans import Viewer
from popote_api.ia.segments import Segment
from popote_api.ia.trace import LimitCause, Mode

Route = Literal["repondre", "naviguer", "noter_repas", "aider", "declarer_charges"]
# `directe` : un modèle léger suffit ; `outils` : la chaîne du fort, pour croiser des données ou calculer.
Difficulty = Literal["directe", "outils"]
# Ce que `repondre` lit avant d'appeler le modèle (`ia/precharge.py`) ; une liste fermée.
NeededData = Literal["journee", "semaine", "frigo", "courses", "budget", "recettes", "foyer"]
Issue = Literal["repondu", "panne"]
# « rembourser » : une dépense ou une avance notée, rendue par un virement du joint plutôt que retirée.
Decision = Literal["valider", "rembourser", "abandonner"]
# La fenêtre des derniers messages, celle que `GET /threads/{id}` relit ; les plus anciens passent dans
# `earlier`, que le modèle lit encore jusqu'à ce que la tâche `resumer` les replie (`parent.py`).
MAX_MESSAGES: Final = 12


@dataclass(frozen=True, slots=True)
class HouseholdContext:
    """La lecture du foyer d'un tour. `carries_health_data` : elle porte une allergie, et chaque appel du tour
    qui la lit passe en classe D5."""

    content: str
    carries_health_data: bool


class BlockRef(TypedDict):
    id: str
    version: int


class ThreadMessage(TypedDict):
    """Un message du fil tel que `GET /threads/{id}` le relit (`schemas/assistant.py`) : `at` en ISO 8601 ;
    `turn_id` : le tour dont il est la réponse, sur lequel « Ce n'est pas ça » se pose
    (`POST /assistant/retours`) ; nul pour un message de la personne et pour la conclusion d'un bloc, qui
    n'est pas un tour."""

    role: Literal["person", "assistant"]
    at: str
    segments: list[Segment]
    block_ref: BlockRef | None
    turn_id: str | None
    action: Go | Ask | None


# Ce que la personne voit du service (`trace.Mode`) : complet, réduit, ou au repos faute de maillon.
AnswerMode = Literal["normal", "reduced", "rest"]
ANSWER_MODES: Final[Mapping[Mode, AnswerMode]] = {
    Mode.NORMAL: "normal",
    Mode.REDUCED: "reduced",
    Mode.REST: "rest",
}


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


def plain_text(segments: list[Segment]) -> str:
    """Le texte d'un message tel que le modèle le lit : le gras garde ses `**`."""
    return "".join(f"**{segment['v']}**" if segment["t"] == "gras" else segment["v"] for segment in segments)


def latest_issue(_current: Issue | None, new: Issue | None) -> Issue | None:
    """Deux nœuds d'un même pas peuvent tomber ensemble (le contexte et l'aiguillage) : chacun dit `panne`."""
    return new


class ChargesProgress(TypedDict):
    """Ce que le brouillon du Budget ne sait pas d'une déclaration de charges (`declarer_charges.py`) :
    `theme`, le dernier thème demandé ; `nothing`, ceux où la personne n'a rien ; `said`, les lignes du
    dernier bloc (`DeclaredCharge` en JSON), redites tant qu'elles ne sont pas posées ; `reminded`, les
    oublis fréquents rappelés."""

    theme: int | None
    nothing: list[int]
    said: list[dict[str, Any]]
    block: str | None
    reminded: bool


class ThreadState(TypedDict, total=False):
    # Les copies de contrôle : l'identité d'exécution vient de la session, par `TurnContext`.
    thread_id: str
    person_id: str
    messages: Annotated[list[ThreadMessage], keep_latest]
    # Sortis de la fenêtre, pas encore résumés : le plus ancien d'abord.
    earlier: list[ThreadMessage]
    # Le résumé des messages repliés : écrit par un modèle, une donnée non fiable, jamais promue en fait.
    summary: str | None
    demand: str
    # Le message d'un tour mort en route, relu par `fil.open_turn` : il entre une fois, avant `demand`.
    resumed: str | None
    # La lecture du foyer de ce tour, jamais écrite dans un point de contrôle.
    household_context: Annotated[HouseholdContext, UntrackedValue(HouseholdContext)]
    route: Route | None
    difficulty: Difficulty | None
    data_needed: list[NeededData]
    answer: Answer | None
    # Le bloc que la réponse propose : le tour s'arrête sur sa validation (`parent.py`).
    pending_block: BlockRef | None
    # Le récapitulatif que le tour d'avant a laissé en attente : un de ses boutons tapé y renvoie.
    awaited_recap: BlockRef | None
    decision: Decision | None
    # Ce que la validation a écrit (`ia_bloc.resultat`), relu pour conclure.
    effect: dict[str, Any] | None
    # Le dernier bloc que la personne a abandonné : ses lignes ne reviennent pas.
    abandoned_block: str | None
    # Une déclaration de charges en cours, nulle sinon : les réponses courtes y vont (`parent.rule_route`).
    charges: ChargesProgress | None
    issue: Annotated[Issue | None, latest_issue]


class MealTarget(BaseModel):
    """Un repas : celui que l'écran d'accueil montre, ou celui que la phrase nomme ; jamais celui de
    l'horloge. `portion_id` : le plat prévu de ce repas, nul sans plat prévu (le reste de la journée n'en a
    jamais)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    day: date
    meal: RepasSaisi
    portion_id: UUID | None


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnContext:
    """Ce que la session sait du tour. `started_at` date les messages du tour ; `other_member_name` : le
    prénom de l'autre membre du foyer, l'un des `member_names`, qui remplace le jeton `⟦autre⟧` à
    l'affichage ; `token` : le jeton du fil que tient le tour, sans lequel aucun bloc ne s'écrit ;
    `target` : le repas de l'écran d'accueil, nul ailleurs ; `target_person` : l'autre membre du foyer quand
    l'écran montre son repas (le rattrapage pour lui), nul pour le sien."""

    thread: UUID
    turn: UUID
    person: UUID
    household: UUID
    viewer: Viewer
    member_names: tuple[str, ...]
    other_member_name: str | None
    today: date
    started_at: datetime
    token: UUID
    target: MealTarget | None
    target_person: UUID | None = None
