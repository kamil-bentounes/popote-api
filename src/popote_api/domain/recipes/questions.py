"""Ce qui manque à un brouillon, une question à la fois (spec Cuisiner § 8.3) : pur.

Le brouillon arrive déjà pesé et estimé : l'état de chaque ligne vient de `quantity.weigh` avec ce que le
foyer a appris, une durée absente est celle que le serveur n'a pas su estimer. Une réponse apprise rend la
ligne reconnue : elle n'est jamais redemandée.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from uuid import UUID

from popote_api.domain.recipes.plausibility import CheckCode
from popote_api.domain.recipes.quantity import LineState, container_of

_UNSURE_FOOD: Final = frozenset({LineState.TO_CONFIRM, LineState.NOT_RECOGNIZED})


class ServingsOrigin(StrEnum):
    WRITTEN = "written"
    ASSUMED = "assumed"
    SAID = "said"


class QuestionKind(StrEnum):
    SERVINGS = "servings"
    CONFIRM_FOOD = "confirm_food"
    CONTAINER_WEIGHT = "container_weight"
    PIECE_WEIGHT = "piece_weight"
    MEASURE_WEIGHT = "measure_weight"
    QUANTITY = "quantity"
    DURATION = "duration"
    VERIFY_STEP = "verify_step"


@dataclass(frozen=True)
class DraftLine:
    id: UUID
    state: LineState
    unit: str | None  # `None` pour une pièce


@dataclass(frozen=True)
class DraftStep:
    id: UUID
    minutes: int | None
    checks: tuple[CheckCode, ...] = ()


@dataclass(frozen=True)
class Draft:
    servings: int | None
    servings_origin: ServingsOrigin
    lines: tuple[DraftLine, ...]
    steps: tuple[DraftStep, ...]


@dataclass(frozen=True)
class Question:
    kind: QuestionKind
    subject: UUID | None = None  # la ligne ou l'étape ; `None` pour les parts

    @property
    def id(self) -> str:
        """Ce que le client renvoie avec sa réponse : seule la question en tête y répond."""
        return str(self.kind) if self.subject is None else f"{self.kind}:{self.subject}"


def questions(draft: Draft) -> list[Question]:
    asked = []
    if draft.servings is None or draft.servings_origin is ServingsOrigin.ASSUMED:
        asked.append(Question(QuestionKind.SERVINGS))
    lines = draft.lines
    # Un mot que Popote ne reconnaît pas est l'aliment le moins sûr : il se demande comme un doute.
    asked += [Question(QuestionKind.CONFIRM_FOOD, line.id) for line in lines if line.state in _UNSURE_FOOD]
    asked += [
        Question(_weight_kind(line.unit), line.id) for line in lines if line.state is LineState.HOW_MUCH
    ]
    asked += [
        Question(QuestionKind.QUANTITY, line.id) for line in lines if line.state is LineState.NO_QUANTITY
    ]
    asked += [Question(QuestionKind.DURATION, step.id) for step in draft.steps if step.minutes is None]
    asked += [Question(QuestionKind.VERIFY_STEP, step.id) for step in draft.steps if step.checks]
    return asked


def _weight_kind(unit: str | None) -> QuestionKind:
    if unit is None:
        return QuestionKind.PIECE_WEIGHT
    if container_of(unit) is not None:
        return QuestionKind.CONTAINER_WEIGHT
    # Une cuillère ou un verre d'un aliment sans densité connue : seul le poids de cette ligne se demande.
    return QuestionKind.MEASURE_WEIGHT
