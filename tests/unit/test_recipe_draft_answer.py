"""Une réponse à la question en tête d'un brouillon (spec Cuisiner § 8.3).

Elle ne change que ce qu'elle dit, et seulement si elle répond à cette question ; ce qu'elle apprend au foyer
(un contenant, une pièce) ne touche pas le brouillon : il se relit avec.
"""

from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import TypeAdapter

from popote_api.api.recipe_drafts import WRONG_ANSWER, apply_answer, quantity_choices
from popote_api.domain.recipes.durations import StepNature, TimeOrigin
from popote_api.domain.recipes.quantity import Food
from popote_api.domain.recipes.questions import Question, QuestionKind, ServingsOrigin
from popote_api.errors import Probleme
from popote_api.schemas.recipe_drafts import Answer, DraftContent, StoredIngredient, StoredStep

CREAM, YOGHURT, FLOUR = uuid4(), uuid4(), uuid4()
OIL, LENTILS, YOLK, WINE, COCOA = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
LINE = StoredIngredient(
    id=uuid4(), text="1 pot de crème", quantity=1, unit="pot", name="crème", food_id=CREAM, confidence=0.6,
    candidates=[CREAM, YOGHURT],
)  # fmt: skip
OTHER_LINE = StoredIngredient(id=uuid4(), text="Du sel", name="sel")
STEP = StoredStep(id=uuid4(), text="Laisser reposer.", nature=StepNature.ALONE)
OTHER_STEP = StoredStep(
    id=uuid4(), text="Cuire.", minutes=2, time_origin=TimeOrigin.WRITTEN, appliance_type="four",
    temperature_c=400,
)  # fmt: skip
READ = DraftContent(
    title="Gratin",
    servings=4,
    servings_origin=ServingsOrigin.ASSUMED,
    ingredients=[LINE, OTHER_LINE],
    steps=[STEP, OTHER_STEP],
)
ANSWER: TypeAdapter[Answer] = TypeAdapter(Answer)


def _answer(**fields: object) -> Answer:
    return ANSWER.validate_python(fields)


def test_servings_answered_are_said() -> None:
    answered = apply_answer(READ, Question(QuestionKind.SERVINGS), _answer(kind="servings", servings=6))

    assert answered == READ.model_copy(update={"servings": 6, "servings_origin": ServingsOrigin.SAID})


def test_a_food_confirmed_ends_the_doubt_of_its_line_alone() -> None:
    question = Question(QuestionKind.CONFIRM_FOOD, LINE.id)

    answered = apply_answer(READ, question, _answer(kind="food", food_id=YOGHURT))

    assert answered.ingredients == [
        LINE.model_copy(update={"food_id": YOGHURT, "confidence": 1.0, "candidates": []}),
        OTHER_LINE,
    ]
    assert answered.steps == READ.steps


def test_the_grams_the_recipe_gave_last_while_the_answer_keeps_the_food() -> None:
    weighed = LINE.model_copy(update={"grams_reference": 125.0})
    read = READ.model_copy(update={"ingredients": [weighed, OTHER_LINE]})
    question = Question(QuestionKind.CONFIRM_FOOD, LINE.id)

    same = apply_answer(read, question, _answer(kind="food", food_id=CREAM))
    other = apply_answer(read, question, _answer(kind="food", food_id=YOGHURT))

    assert same.ingredients[0].grams_reference == 125
    assert other.ingredients[0].grams_reference is None


@pytest.mark.parametrize("kind", [QuestionKind.CONTAINER_WEIGHT, QuestionKind.PIECE_WEIGHT])
def test_a_weight_learned_by_the_household_leaves_the_draft_as_it_is(kind: QuestionKind) -> None:
    assert apply_answer(READ, Question(kind, LINE.id), _answer(kind="grams", grams=125)) == READ


def test_a_measure_weighed_for_its_line_alone_keeps_the_measure_written() -> None:
    question = Question(QuestionKind.MEASURE_WEIGHT, LINE.id)

    answered = apply_answer(READ, question, _answer(kind="grams", grams=12.5))

    assert answered.ingredients[0] == LINE.model_copy(update={"grams_reference": 12.5})


def test_a_quantity_said_is_written_on_its_line() -> None:
    question = Question(QuestionKind.QUANTITY, OTHER_LINE.id)

    by_spoon = apply_answer(READ, question, _answer(kind="quantity", quantity=1, unit="c. à soupe"))
    by_piece = apply_answer(READ, question, _answer(kind="quantity", quantity=2))

    assert by_spoon.ingredients[1] == OTHER_LINE.model_copy(update={"quantity": 1.0, "unit": "c. à soupe"})
    assert by_piece.ingredients[1] == OTHER_LINE.model_copy(update={"quantity": 2.0})


@pytest.mark.parametrize(
    ("food", "choices"),
    [
        (Food(id=OIL, subgroup="huiles et graisses végétales"), [(1, "c. à soupe"), (2, "c. à soupe")]),
        (Food(id=OIL, subgroup="beurres"), [(1, "c. à soupe"), (2, "c. à soupe")]),
        (Food(id=OIL, subgroup="sauces"), [(1, "c. à soupe"), (2, "c. à soupe")]),
        (Food(id=OIL, subgroup="sucres, miels et assimilés"), [(1, "c. à soupe"), (2, "c. à soupe")]),
        (Food(id=LENTILS, subgroup="légumineuses"), [(100, "g"), (200, "g")]),
        (Food(id=YOLK, subgroup="œufs", reference_piece_grams=Decimal(17)), [(1, None), (2, None)]),
        (
            Food(id=WINE, subgroup="boisson alcoolisées", grams_per_ml=Decimal("0.99")),
            [(5, "cl"), (10, "cl")],
        ),
        (Food(id=WINE, subgroup="laits", grams_per_ml=Decimal("1.03")), [(5, "cl"), (10, "cl")]),
        (Food(id=WINE, subgroup="boisson alcoolisées"), [(100, "g"), (200, "g")]),
        (
            Food(id=COCOA, subgroup="boissons sans alcool", grams_per_ml=Decimal("0.36")),
            [(100, "g"), (200, "g")],
        ),
        (None, [(100, "g"), (200, "g")]),
    ],
    ids=[
        "huile",
        "beurre",
        "sauce",
        "sucre",
        "lentilles",
        "jaune-d-oeuf",
        "vin-blanc",
        "lait",
        "vin-sans-densite",
        "cacao-en-poudre",
        "inconnu",
    ],
)
def test_the_quantity_choices_fit_the_food(food: Food | None, choices: list[tuple[int, str | None]]) -> None:
    """Une cuillère mesure un gras, une sauce ou du sucre ; des lentilles se pèsent ; un jaune d'œuf se compte
    (verif-banc, tours 3 et 4) ; un liquide se verse, en centilitres que sa densité pèse
    (verif-monde-recettes, tour 10 : « un peu de vin blanc » proposait 100 g). Sans densité, des centilitres
    ne se pèseraient pas ; le cacao en poudre, rangé parmi les boissons, se pèse."""
    assert [(choice.quantity, choice.unit) for choice in quantity_choices(food)] == choices


def test_a_line_said_not_counted_counts_for_nothing() -> None:
    question = Question(QuestionKind.QUANTITY, OTHER_LINE.id)

    answered = apply_answer(READ, question, _answer(kind="not_counted"))

    assert answered.ingredients[1] == OTHER_LINE.model_copy(update={"counted": False})


def test_a_duration_said_is_said() -> None:
    question = Question(QuestionKind.DURATION, STEP.id)

    answered = apply_answer(READ, question, _answer(kind="minutes", minutes=30))

    assert answered.steps == [
        STEP.model_copy(update={"minutes": 30, "time_origin": TimeOrigin.SAID}),
        OTHER_STEP,
    ]


def test_a_step_to_check_kept_as_it_is_is_verified() -> None:
    question = Question(QuestionKind.VERIFY_STEP, OTHER_STEP.id)

    answered = apply_answer(READ, question, _answer(kind="keep_step"))

    assert answered.steps == [STEP, OTHER_STEP.model_copy(update={"verified": True})]


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        (Question(QuestionKind.SERVINGS), {"kind": "grams", "grams": 4}),
        (Question(QuestionKind.CONFIRM_FOOD, LINE.id), {"kind": "not_counted"}),
        (
            Question(QuestionKind.CONTAINER_WEIGHT, LINE.id),
            {"kind": "quantity", "quantity": 125, "unit": "g"},
        ),
        (Question(QuestionKind.MEASURE_WEIGHT, LINE.id), {"kind": "servings", "servings": 2}),
        (Question(QuestionKind.QUANTITY, OTHER_LINE.id), {"kind": "grams", "grams": 5}),
        (Question(QuestionKind.DURATION, STEP.id), {"kind": "keep_step"}),
        (Question(QuestionKind.VERIFY_STEP, OTHER_STEP.id), {"kind": "minutes", "minutes": 20}),
    ],
)
def test_an_answer_to_another_question_is_refused(question: Question, answer: dict[str, object]) -> None:
    with pytest.raises(Probleme) as refused:
        apply_answer(READ, question, _answer(**answer))

    assert refused.value is WRONG_ANSWER
