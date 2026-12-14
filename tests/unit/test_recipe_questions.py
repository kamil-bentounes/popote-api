"""Ce qui manque à un brouillon, une question à la fois (spec Cuisiner § 8.3, critère 5)."""

from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from popote_api.domain.recipes.plausibility import CheckCode
from popote_api.domain.recipes.quantity import (
    Container,
    Food,
    HouseholdWeights,
    IngredientLine,
    LineState,
    weigh,
)
from popote_api.domain.recipes.questions import (
    Draft,
    DraftLine,
    DraftStep,
    Question,
    QuestionKind,
    ServingsOrigin,
    questions,
)

CREAM = Food(id=uuid4(), subgroup="crèmes")


def _line(state: LineState, unit: str | None = "g") -> DraftLine:
    return DraftLine(id=uuid4(), state=state, unit=unit)


def _step(minutes: int | None = 10, checks: tuple[CheckCode, ...] = ()) -> DraftStep:
    return DraftStep(id=uuid4(), minutes=minutes, checks=checks)


def _draft(
    lines: tuple[DraftLine, ...] = (),
    steps: tuple[DraftStep, ...] = (),
    servings: int | None = 4,
    origin: ServingsOrigin = ServingsOrigin.WRITTEN,
) -> Draft:
    return Draft(servings=servings, servings_origin=origin, lines=lines, steps=steps)


def test_a_photo_without_servings_asks_the_servings_first() -> None:
    unsure = _line(LineState.TO_CONFIRM)
    draft = _draft(lines=(unsure,), servings=4, origin=ServingsOrigin.ASSUMED)

    assert questions(draft) == [
        Question(QuestionKind.SERVINGS),
        Question(QuestionKind.CONFIRM_FOOD, unsure.id),
    ]


def test_missing_things_come_in_the_order_of_the_spec_whatever_the_order_of_the_lines() -> None:
    no_quantity = _line(LineState.NO_QUANTITY)
    pot = _line(LineState.HOW_MUCH, unit="pot")
    unsure = _line(LineState.TO_CONFIRM)
    onion = _line(LineState.HOW_MUCH, unit=None)
    unknown = _line(LineState.NOT_RECOGNIZED, unit=None)
    glass = _line(LineState.HOW_MUCH, unit="verre")
    to_check = _step(minutes=2, checks=(CheckCode.UNDERCOOKED,))
    resting = _step(minutes=None)
    draft = _draft(
        lines=(no_quantity, pot, unsure, onion, unknown, glass),
        steps=(to_check, resting),
        servings=None,
    )

    assert questions(draft) == [
        Question(QuestionKind.SERVINGS),
        Question(QuestionKind.CONFIRM_FOOD, unsure.id),
        # Un mot que Popote ne reconnaît pas est l'aliment le moins sûr : il se demande comme un doute.
        Question(QuestionKind.CONFIRM_FOOD, unknown.id),
        Question(QuestionKind.CONTAINER_WEIGHT, pot.id),
        Question(QuestionKind.PIECE_WEIGHT, onion.id),
        Question(QuestionKind.MEASURE_WEIGHT, glass.id),
        Question(QuestionKind.QUANTITY, no_quantity.id),
        Question(QuestionKind.DURATION, resting.id),
        Question(QuestionKind.VERIFY_STEP, to_check.id),
    ]


def test_questions_of_the_same_kind_follow_the_recipe() -> None:
    first, second = _line(LineState.TO_CONFIRM), _line(LineState.TO_CONFIRM)
    early, late = _step(minutes=None), _step(minutes=None)

    assert [
        question.subject for question in questions(_draft(lines=(first, second), steps=(early, late)))
    ] == [
        first.id,
        second.id,
        early.id,
        late.id,
    ]


@pytest.mark.parametrize(
    ("servings", "origin", "asked"),
    [
        (4, ServingsOrigin.WRITTEN, False),
        (4, ServingsOrigin.SAID, False),
        (4, ServingsOrigin.ASSUMED, True),
        (None, ServingsOrigin.WRITTEN, True),
    ],
)
def test_the_servings_are_asked_when_assumed_or_absent(
    servings: int | None, origin: ServingsOrigin, asked: bool
) -> None:
    assert (Question(QuestionKind.SERVINGS) in questions(_draft(servings=servings, origin=origin))) is asked


@pytest.mark.parametrize("state", [LineState.RECOGNIZED, LineState.SEASONING])
def test_a_line_that_needs_no_answer_asks_nothing(state: LineState) -> None:
    assert questions(_draft(lines=(_line(state),))) == []


def test_a_step_with_a_duration_and_no_check_asks_nothing() -> None:
    assert questions(_draft(steps=(_step(minutes=30),))) == []


def test_a_step_without_duration_and_to_check_asks_both_in_their_rank() -> None:
    step = _step(minutes=None, checks=(CheckCode.OVEN_TEMPERATURE,))
    middle = _line(LineState.NO_QUANTITY)

    assert questions(_draft(lines=(middle,), steps=(step,))) == [
        Question(QuestionKind.QUANTITY, middle.id),
        Question(QuestionKind.DURATION, step.id),
        Question(QuestionKind.VERIFY_STEP, step.id),
    ]


def test_a_container_the_household_has_taught_is_not_asked_again() -> None:
    line = IngredientLine(quantity=Decimal(2), unit="pot", food=CREAM, confidence=Decimal(1))
    taught = HouseholdWeights(container_grams={(CREAM.id, Container.POT): Decimal(125)})

    asked = _line(weigh(line, {}, HouseholdWeights()).state, unit="pot")
    known = _line(weigh(line, {}, taught).state, unit="pot")

    assert questions(_draft(lines=(asked,))) == [Question(QuestionKind.CONTAINER_WEIGHT, asked.id)]
    assert questions(_draft(lines=(known,))) == []


def test_the_id_of_a_question_names_its_kind_and_its_subject() -> None:
    subject = UUID("6f0c5a52-3f42-4f2b-9d2e-2b1e7c1a0c11")

    assert Question(QuestionKind.SERVINGS).id == "servings"
    assert Question(QuestionKind.CONFIRM_FOOD, subject).id == f"confirm_food:{subject}"
    assert Question(QuestionKind.QUANTITY, subject).id != Question(QuestionKind.CONFIRM_FOOD, subject).id
