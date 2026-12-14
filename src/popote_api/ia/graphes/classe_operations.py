"""Le classeur des libellés bancaires (plan 0.5 IA, I21) : le modèle de la passe du Budget
(`security.classement_modele`, C6b).

Un appel par lot au nœud `classe_operations` (tâche `classer_operations`, classe D4 : le routeur ne l'admet
que sur un maillon payant qui n'entraîne pas, après la ligne datée de l'analyse d'impact). La consigne est
constante ; les libellés, déjà nettoyés, et les noms des postes partent en données délimitées, les postes sous
un alias qu'attribue le serveur. Le modèle rend un alias par rang ; seul un alias de la liste du lot, ou
`none`, est retenu. Ce qui ne l'est pas, C6b le compte rejeté.
"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, StringConstraints

from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, delimit
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable
from popote_api.security.classement_modele import NO_CHOICE, Batch

GRAPH: Final = "budget"
NODE: Final = "classe_operations"
TASK: Final = "classer_operations"
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "budget" / "classer.v1.md"


class LabelAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    i: int
    # Souple : une réponse libre se rejette seule, sans faire perdre le lot.
    label: Annotated[str, StringConstraints(max_length=200)]


class BatchAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    labels: list[LabelAnswer]


@dataclass(frozen=True, slots=True)
class ModelLabelClassifier:
    """Le `LabelClassifier` de C6b servi par le routeur."""

    router: Structurer
    prompt: str = field(default_factory=lambda: PROMPT_PATH.read_text(encoding="utf-8"))

    async def classify(self, batch: Batch) -> Mapping[int, str] | None:
        request = Request(
            graph=GRAPH,
            node=NODE,
            task=TASK,
            household_id=batch.household_id,
            person_id=batch.person_id,
            turn_id=uuid4(),
            system=self.prompt,
            messages=(Message(Role.USER, (Text(batch_message(batch)),)),),
            member_names=batch.member_names,
        )
        match await self.router.structure(request, BatchAnswers):
            case Served(value=structured):
                return retained(structured.value, batch)
            case Unavailable() | Restart():
                return None
            case Declined():
                # Un refus reviendrait chaque soir : le lot se compte rejeté et ses motifs se marquent.
                return {}


def batch_message(batch: Batch) -> str:
    labels = "\n".join(
        f"{rank}. {delimit(Provenance.HOUSEHOLD, label)}" for rank, label in enumerate(batch.labels, start=1)
    )
    choices = "\n".join(
        f"{choice.alias} : {delimit(Provenance.HOUSEHOLD, choice.label)}" for choice in batch.choices
    )
    return f"Libellés :\n{labels}\n\nPostes :\n{choices}"


def retained(answers: BatchAnswers, batch: Batch) -> dict[int, str]:
    """Un rang hors du lot ou dit deux fois, un alias hors de la liste : rien n'est retenu pour ce rang."""
    allowed = {choice.alias for choice in batch.choices} | {NO_CHOICE}
    said = Counter(answer.i for answer in answers.labels)
    return {
        answer.i - 1: answer.label
        for answer in answers.labels
        if 1 <= answer.i <= len(batch.labels) and said[answer.i] == 1 and answer.label in allowed
    }
