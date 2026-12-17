"""Un brouillon recalculé à chaque lecture (spec Cuisiner § 8.3) : un appris ne se redemande pas."""

from decimal import Decimal
from uuid import uuid4

from popote_api.domain.recipes.draft import Assessment, Line, Step, assess
from popote_api.domain.recipes.nutrition import Per100g, ServingValues, UnknownValues
from popote_api.domain.recipes.plausibility import CheckCode, CookedFood
from popote_api.domain.recipes.quantity import Container, Food, HouseholdWeights, LineState, Weight
from popote_api.domain.recipes.questions import Question, QuestionKind, ServingsOrigin

CREAM = Food(id=uuid4(), subgroup="crèmes")
OIL = Food(id=uuid4(), subgroup="huiles et graisses végétales", grams_per_ml=Decimal("0.92"))
CHICKEN = Food(id=uuid4(), subgroup="volailles")
BAKING_SODA = Food(id=uuid4(), subgroup=None)
PER_100G = Per100g(
    kcal=Decimal(200), protein_g=Decimal(10), fiber_g=Decimal(0), carb_g=Decimal(5), fat_g=Decimal(15),
    salt_g=Decimal("0.1"),
)  # fmt: skip
NUTRIENTS = {CREAM.id: PER_100G, OIL.id: PER_100G, CHICKEN.id: PER_100G, BAKING_SODA.id: PER_100G}
SURE = Decimal("0.95")


def _line(
    food: Food | None = CREAM,
    quantity: str | None = "1",
    unit: str | None = "pot",
    confidence: Decimal = SURE,
    *,
    counted: bool = True,
    grams_reference: Decimal | None = None,
) -> Line:
    return Line(
        id=uuid4(),
        quantity=None if quantity is None else Decimal(quantity),
        unit=unit,
        food=food,
        confidence=confidence,
        counted=counted,
        grams_reference=grams_reference,
    )


def _step(
    minutes: int | None = 10,
    appliance: str | None = None,
    temperature_c: int | None = None,
    cooks: CookedFood | None = None,
    *,
    verified: bool = False,
) -> Step:
    return Step(uuid4(), minutes, appliance, temperature_c, cooks, verified)


def _assess(
    lines: list[Line],
    steps: list[Step] | None = None,
    *,
    servings: int | None = 4,
    origin: ServingsOrigin = ServingsOrigin.WRITTEN,
    household: HouseholdWeights | None = None,
) -> Assessment:
    return assess(
        servings=servings,
        servings_origin=origin,
        lines=lines,
        steps=steps or [],
        nutrients=NUTRIENTS,
        measures={
            ("c. à soupe", None): Decimal(15),
            ("c. à café", None): Decimal(5),
            ("verre", None): Decimal(200),
        },
        household=household or HouseholdWeights(),
    )


def test_a_container_the_household_has_weighed_since_is_no_longer_asked() -> None:
    pot = _line()

    before = _assess([pot])
    after = _assess(
        [pot], household=HouseholdWeights(container_grams={(CREAM.id, Container.POT): Decimal(125)})
    )

    assert before.questions == (Question(QuestionKind.CONTAINER_WEIGHT, pot.id),)
    assert isinstance(before.values, UnknownValues)
    assert after.questions == ()
    assert after.weights[0].grams == Decimal(125)
    assert isinstance(after.values, ServingValues)


def test_a_line_said_not_counted_is_a_seasoning_whatever_it_is() -> None:
    drizzle = _line(OIL, quantity=None, unit=None, counted=False)
    unknown = _line(None, quantity=None, unit=None, counted=False)
    cream = _line(quantity="200", unit="g")

    assessment = _assess([drizzle, unknown, cream])

    assert [weight.state for weight in assessment.weights] == [
        LineState.SEASONING,
        LineState.SEASONING,
        LineState.RECOGNIZED,
    ]
    assert assessment.questions == ()
    assert isinstance(assessment.values, ServingValues)
    assert assessment.values.grams.value == Decimal(50)


def test_a_line_the_corrected_recipe_weighed_counts_the_grams_it_gave() -> None:
    # Sans densité, rien ne pèse un verre de crème : la recette, elle, l'avait pesé.
    glass = _line(CREAM, quantity="1", unit="verre", grams_reference=Decimal(220))
    unsure = _line(CREAM, quantity="1", unit="verre", confidence=Decimal("0.5"), grams_reference=Decimal(220))

    assessment = _assess([glass])

    assert assessment.weights == (Weight(LineState.RECOGNIZED, Decimal(220), Decimal(198), Decimal(242)),)
    assert assessment.questions == ()
    assert isinstance(assessment.values, ServingValues)
    assert _assess([unsure]).questions == (Question(QuestionKind.CONFIRM_FOOD, unsure.id),)
    unweighed = _line(CREAM, quantity="1", unit="verre")
    assert _assess([unweighed]).weights[0].state is LineState.HOW_MUCH


def test_a_spoon_of_a_food_without_density_is_weighed_without_a_question() -> None:
    soda = _line(BAKING_SODA, quantity="2", unit="c. à café")

    assessment = _assess([soda])

    assert assessment.weights == (Weight(LineState.RECOGNIZED, Decimal(10), Decimal(9), Decimal(11)),)
    assert assessment.questions == ()


def test_the_draft_weighs_a_line_as_the_kept_recipe_will_read_it() -> None:
    # La fiche ne relit que les grammes et l'unité : hors d'une masse ou d'un volume, une estimation.
    spooned = _line(OIL, quantity="2", unit="c. à soupe")
    poured = _line(OIL, quantity="20", unit="cl")
    pot = _line()
    weighed = HouseholdWeights(container_grams={(CREAM.id, Container.POT): Decimal(125)})

    weights = _assess([spooned, poured, pot], household=weighed).weights

    assert weights == (
        Weight(LineState.RECOGNIZED, Decimal("27.6"), Decimal("24.84"), Decimal("30.36")),
        Weight(LineState.RECOGNIZED, Decimal(184), Decimal(184), Decimal(184)),
        Weight(LineState.RECOGNIZED, Decimal(125), Decimal("112.5"), Decimal("137.5")),
    )


def test_assumed_servings_are_asked_first_and_keep_the_values_unknown() -> None:
    unsure = _line(quantity="200", unit="g", confidence=Decimal("0.79"))

    assessment = _assess([unsure], servings=4, origin=ServingsOrigin.ASSUMED)

    assert assessment.questions == (
        Question(QuestionKind.SERVINGS),
        Question(QuestionKind.CONFIRM_FOOD, unsure.id),
    )
    assert assessment.values is None


def test_values_need_written_or_said_servings() -> None:
    cream = _line(quantity="200", unit="g")

    assert _assess([cream], servings=None).values is None
    said = _assess([cream], servings=2, origin=ServingsOrigin.SAID)
    assert isinstance(said.values, ServingValues)
    assert said.values.grams.value == Decimal(100)


def test_a_food_without_nutrients_keeps_the_values_unknown() -> None:
    bare = Food(id=uuid4(), subgroup=None)

    assessment = _assess([_line(bare, quantity="100", unit="g")])

    assert assessment.values == UnknownValues(LineState.NOT_RECOGNIZED, 1)


def test_an_implausible_step_is_to_check_until_the_person_keeps_it_as_it_is() -> None:
    hot = _step(20, "four", 400)
    raw = _step(2, cooks=CookedFood.POULTRY)
    kept = _step(2, cooks=CookedFood.POULTRY, verified=True)
    untimed = _step(None)

    assessment = _assess([], [hot, raw, kept, untimed])

    assert assessment.checks == ((CheckCode.OVEN_TEMPERATURE,), (CheckCode.UNDERCOOKED,), (), ())
    assert assessment.questions == (
        Question(QuestionKind.DURATION, untimed.id),
        Question(QuestionKind.VERIFY_STEP, hot.id),
        Question(QuestionKind.VERIFY_STEP, raw.id),
    )
