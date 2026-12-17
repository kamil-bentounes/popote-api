"""Garder un brouillon (spec Cuisiner § 8.3, § 8.4, § 8.6) : ce qui l'empêche, et la recette qu'il devient.

Le titre, les parts, et un ingrédient ou une étape sont exigés ; les questions restantes se passent par
« Garder quand même » ; une étape inventée « à vérifier », jamais. La recette garde chaque ligne et chaque
étape telles que la relecture les montre, et ses valeurs par part seulement si elles sont connues.
"""

from decimal import Decimal
from uuid import uuid4

import pytest

from popote_api.api.recipe_drafts import recipe_to_keep
from popote_api.domain.recipes.draft import Assessment
from popote_api.domain.recipes.durations import ScaleRule, StepNature, TimeOrigin
from popote_api.domain.recipes.nutrition import Amount, NothingToWeigh, ServingValues, UnknownValues
from popote_api.domain.recipes.plausibility import CheckCode
from popote_api.domain.recipes.quantity import LineState, Weight
from popote_api.domain.recipes.questions import Question, QuestionKind, ServingsOrigin
from popote_api.errors import Probleme
from popote_api.schemas.recipe_drafts import DraftContent, StoredIngredient, StoredStep

CREAM, FORGOTTEN = uuid4(), uuid4()
CREAM_LINE = StoredIngredient(
    id=uuid4(), text="20 cl de crème", quantity=20, unit="cl", name="crème", food_id=CREAM, confidence=0.9
)
SALT_LINE = StoredIngredient(id=uuid4(), text="Sel", counted=False)
GONE_LINE = StoredIngredient(id=uuid4(), text="Un aliment retiré du référentiel", food_id=FORGOTTEN)
MIX = StoredStep(
    id=uuid4(), text="Mélanger.", nature=StepNature.HANDS, minutes=5, time_origin=TimeOrigin.WRITTEN
)
BAKE = StoredStep(
    id=uuid4(), text="Cuire.", verb="enfourner", nature=StepNature.ALONE, minutes=30,
    time_origin=TimeOrigin.ESTIMATED, scale_rule=ScaleRule.FIXED, appliance_type="four", temperature_c=400,
)  # fmt: skip
STIR = StoredStep(id=uuid4(), text="Surveiller la sauce.", nature=StepNature.WATCH)
GRATIN = DraftContent(
    title="Gratin",
    servings=4,
    ingredients=[CREAM_LINE, SALT_LINE, GONE_LINE],
    steps=[MIX, BAKE],
)
WEIGHTS = (
    Weight(LineState.RECOGNIZED, grams=Decimal(200), low=Decimal(190), high=Decimal(210)),
    Weight(LineState.SEASONING),
    Weight(LineState.NOT_RECOGNIZED),
)


def _amount(value: str, low: str, high: str) -> Amount:
    return Amount(Decimal(value), Decimal(low), Decimal(high))


VALUES = ServingValues(
    kcal=_amount("412", "400", "425"),
    protein_g=_amount("21.5", "20.1", "22.8"),
    fiber_g=_amount("4.2", "4", "4.4"),
    carb_g=_amount("30", "29", "31"),
    fat_g=_amount("22.4", "21", "23"),
    salt_g=_amount("1.1", "1", "1.2"),
    grams=_amount("320", "310", "330"),
)


def _assessment(
    *,
    checks: tuple[tuple[CheckCode, ...], ...] = ((), (CheckCode.OVEN_TEMPERATURE,)),
    values: ServingValues | UnknownValues | None = VALUES,
    questions: tuple[Question, ...] = (),
) -> Assessment:
    return Assessment(WEIGHTS, checks, values, questions)


def _refusal(
    content: DraftContent, assessment: Assessment, *, invented: bool = False, force: bool = False
) -> str:
    with pytest.raises(Probleme) as refused:
        recipe_to_keep(content, assessment, known_foods={CREAM}, invented=invented, force=force)
    assert refused.value.status == 409
    return refused.value.code


def test_the_recipe_keeps_each_line_and_step_as_the_draft_shows_them() -> None:
    recipe = recipe_to_keep(GRATIN, _assessment(), known_foods={CREAM}, invented=False, force=False)

    assert recipe == {
        "title": "Gratin",
        "servings": 4,
        "servings_origin": "written",
        "plannable": True,
        "ingredients": [
            {"id": str(CREAM_LINE.id), "rank": 1, "text": "20 cl de crème", "food_id": str(CREAM),
             "quantity": 20.0, "unit": "cl", "grams": 200.0, "confidence": 0.9, "state": "recognized"},
            {"id": str(SALT_LINE.id), "rank": 2, "text": "Sel", "food_id": None, "quantity": None,
             "unit": None, "grams": None, "confidence": 1.0, "state": "seasoning"},
            {"id": str(GONE_LINE.id), "rank": 3, "text": "Un aliment retiré du référentiel", "food_id": None,
             "quantity": None, "unit": None, "grams": None, "confidence": 1.0, "state": "not_recognized"},
        ],
        "steps": [
            {"id": str(MIX.id), "rank": 1, "text": "Mélanger.", "verb": None, "load_type": "actif",
             "minutes": 5, "time_origin": "written", "scale_rule": None, "appliance_type": None,
             "temperature_c": None, "hands_minutes": None, "needs_check": False},
            {"id": str(BAKE.id), "rank": 2, "text": "Cuire.", "verb": "enfourner", "load_type": "passif",
             "minutes": 30, "time_origin": "estimated", "scale_rule": "fixed", "appliance_type": "four",
             "temperature_c": 400, "hands_minutes": None, "needs_check": True},
        ],
        "nutrition": {"grams": 320.0, "kcal": 412.0, "protein_g": 21.5, "fiber_g": 4.2, "carb_g": 30.0,
                      "fat_g": 22.4, "kcal_margin": 13.0, "protein_g_margin": 1.4, "coverage": 1},
    }  # fmt: skip


def test_a_step_to_watch_is_blocking_and_a_step_without_minutes_keeps_the_recipe_off_the_menu() -> None:
    content = GRATIN.model_copy(update={"steps": [MIX, STIR]})

    recipe = recipe_to_keep(
        content, _assessment(checks=((), ())), known_foods={CREAM}, invented=False, force=False
    )

    assert recipe["steps"][1]["load_type"] == "bloquant"
    assert recipe["steps"][1]["minutes"] is None
    assert recipe["plannable"] is False


def test_a_step_left_alone_keeps_the_gestures_written_before_it() -> None:
    cut_and_bake = BAKE.model_copy(update={"hands_minutes": 6})
    content = GRATIN.model_copy(update={"steps": [MIX, cut_and_bake]})

    recipe = recipe_to_keep(content, _assessment(), known_foods={CREAM}, invented=False, force=False)

    assert [(step["minutes"], step["hands_minutes"]) for step in recipe["steps"]] == [(5, None), (30, 6)]


def test_a_recipe_without_steps_is_not_plannable() -> None:
    content = GRATIN.model_copy(update={"steps": []})

    recipe = recipe_to_keep(content, _assessment(checks=()), known_foods={CREAM}, invented=False, force=False)

    assert recipe["plannable"] is False
    assert recipe["steps"] == []


@pytest.mark.parametrize("origin", [ServingsOrigin.WRITTEN, ServingsOrigin.SAID])
def test_servings_written_or_said_are_written(origin: ServingsOrigin) -> None:
    content = GRATIN.model_copy(update={"servings_origin": origin})

    recipe = recipe_to_keep(content, _assessment(), known_foods={CREAM}, invented=False, force=False)

    assert recipe["servings_origin"] == "written"


@pytest.mark.parametrize(
    "values",
    [
        None,
        UnknownValues(LineState.HOW_MUCH, 2),
        NothingToWeigh(),
        ServingValues(**{name: _amount("0", "0", "0") for name in VALUES.__dataclass_fields__}),
    ],
    ids=["servings-not-sure", "unknown", "nothing-to-weigh", "weighed-to-nothing"],
)
def test_values_unknown_or_empty_are_not_kept(
    values: ServingValues | UnknownValues | NothingToWeigh | None,
) -> None:
    question = Question(QuestionKind.SERVINGS)
    content = GRATIN.model_copy(update={"servings_origin": ServingsOrigin.ASSUMED})

    recipe = recipe_to_keep(
        content,
        _assessment(values=values, questions=(question,)),
        known_foods={CREAM},
        invented=False,
        force=True,
    )

    assert recipe["nutrition"] is None
    assert recipe["servings_origin"] == "assumed"


@pytest.mark.parametrize(
    "update",
    [{"title": None}, {"servings": None}, {"ingredients": [], "steps": []}],
    ids=["title", "servings", "nothing"],
)
def test_an_incomplete_draft_is_not_kept_even_by_force(update: dict[str, object]) -> None:
    content = GRATIN.model_copy(update=update)

    assert _refusal(content, _assessment(), force=True) == "brouillon_incomplet"


def test_questions_left_need_keeping_anyway() -> None:
    assessment = _assessment(questions=(Question(QuestionKind.DURATION, STIR.id),))

    assert _refusal(GRATIN, assessment) == "questions_restantes"
    assert (
        recipe_to_keep(GRATIN, assessment, known_foods={CREAM}, invented=False, force=True)["title"]
        == "Gratin"
    )


def test_an_invented_step_to_verify_is_never_kept() -> None:
    question = Question(QuestionKind.VERIFY_STEP, BAKE.id)

    assert (
        _refusal(GRATIN, _assessment(questions=(question,)), invented=True, force=True) == "etape_a_verifier"
    )


def test_an_invented_recipe_whose_steps_were_read_again_is_kept() -> None:
    recipe = recipe_to_keep(
        GRATIN, _assessment(checks=((), ())), known_foods={CREAM}, invented=True, force=False
    )

    assert [step["needs_check"] for step in recipe["steps"]] == [False, False]
