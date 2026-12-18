"""Une correction de brouillon (spec Cuisiner § 8.4).

Ce que la personne n'a pas changé garde ce que le serveur en savait ; ce qu'elle a changé devient sa parole.
"""

from decimal import Decimal
from uuid import uuid4

import pytest

from popote_api.api.recipe_drafts import apply_edit, with_written_steps_read
from popote_api.domain.recipes.durations import ScaleRule, StepNature, TimeOrigin
from popote_api.domain.recipes.plausibility import CookedFood
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.domain.recipes.step_reading import DurationRow, StepReader
from popote_api.schemas.recipe_drafts import (
    DraftContent,
    DraftEdit,
    IngredientEdit,
    StepEdit,
    StoredIngredient,
    StoredStep,
)

CREAM, YOGHURT = uuid4(), uuid4()
READ_LINE = StoredIngredient(
    id=uuid4(), text="1 pot de crème", quantity=1, unit="pot", name="crème", food_id=CREAM, confidence=0.6,
    candidates=[CREAM, YOGHURT], grams_reference=125,
)  # fmt: skip
READ_STEP = StoredStep(
    id=uuid4(), text="Cuire.", nature=StepNature.WATCH, minutes=30, time_origin=TimeOrigin.ESTIMATED,
    scale_rule=ScaleRule.SQRT, appliance_type="four", temperature_c=400, cooks=CookedFood.POULTRY,
    verified=True,
)  # fmt: skip
READ = DraftContent(
    title="Gratin",
    servings=4,
    servings_origin=ServingsOrigin.ASSUMED,
    ingredients=[READ_LINE],
    steps=[READ_STEP],
)


def _line(**changes: object) -> IngredientEdit:
    fields = {"id": READ_LINE.id, "text": READ_LINE.text, "quantity": 1, "unit": "pot", "food_id": CREAM}
    return IngredientEdit.model_validate(fields | changes)


def _step(**changes: object) -> StepEdit:
    fields = {
        "id": READ_STEP.id, "text": "Cuire.", "nature": "watch", "minutes": 30, "appliance_type": "four",
        "temperature_c": 400,
    }  # fmt: skip
    return StepEdit.model_validate(fields | changes)


def _edit(
    *, servings: int | None = 4, line: IngredientEdit | None = None, step: StepEdit | None = None
) -> DraftEdit:
    return DraftEdit(
        title="Gratin", servings=servings, ingredients=[line or _line()], steps=[step or _step()]
    )


def test_what_is_given_back_unchanged_keeps_everything_the_server_knew() -> None:
    assert apply_edit(READ, _edit()) == READ


def test_servings_changed_are_said_and_removed_are_written_again() -> None:
    assert apply_edit(READ, _edit(servings=6)).servings_origin is ServingsOrigin.SAID
    assert apply_edit(READ, _edit(servings=None)).servings_origin is ServingsOrigin.WRITTEN


def test_another_food_is_the_choice_of_the_person_and_ends_the_doubt() -> None:
    line = apply_edit(READ, _edit(line=_line(food_id=YOGHURT))).ingredients[0]

    assert (line.food_id, line.confidence, line.candidates, line.name) == (YOGHURT, 1.0, [], "crème")


def test_a_rewritten_line_no_longer_carries_the_word_that_was_read() -> None:
    line = apply_edit(READ, _edit(line=_line(text="1 pot de crème légère"))).ingredients[0]

    assert (line.name, line.confidence, line.candidates) == (None, 0.6, [CREAM, YOGHURT])


@pytest.mark.parametrize(
    ("changes", "grams_reference"),
    [
        ({"text": "1 pot de crème fraîche"}, 125),
        ({"quantity": 2}, None),
        ({"unit": "boîte"}, None),
        ({"food_id": YOGHURT}, None),
    ],
)
def test_the_grams_the_recipe_gave_last_while_the_line_weighs_the_same(
    changes: dict[str, object], grams_reference: float | None
) -> None:
    assert apply_edit(READ, _edit(line=_line(**changes))).ingredients[0].grams_reference == grams_reference


def test_a_new_line_is_sure_and_unnamed() -> None:
    line = apply_edit(READ, _edit(line=_line(id=uuid4()))).ingredients[0]

    assert (line.name, line.confidence, line.candidates) == (None, 1.0, [])


def test_a_step_duration_changed_is_said_and_must_be_checked_again() -> None:
    step = apply_edit(READ, _edit(step=_step(minutes=45))).steps[0]

    assert (step.time_origin, step.verified, step.cooks) == (TimeOrigin.SAID, False, CookedFood.POULTRY)


def test_a_step_temperature_changed_must_be_checked_again_but_keeps_its_duration_origin() -> None:
    step = apply_edit(READ, _edit(step=_step(temperature_c=200))).steps[0]

    assert (step.time_origin, step.verified) == (TimeOrigin.ESTIMATED, False)


def test_a_step_of_another_nature_loses_its_scale_rule() -> None:
    step = apply_edit(READ, _edit(step=_step(nature="alone"))).steps[0]

    assert (step.scale_rule, step.verified) == (None, True)


def test_a_step_keeps_its_gestures_while_it_is_left_alone_with_the_same_text() -> None:
    baked = READ_STEP.model_copy(update={"nature": StepNature.ALONE, "hands_minutes": 6})
    read = READ.model_copy(update={"steps": [baked]})

    longer = apply_edit(read, _edit(step=_step(nature="alone", minutes=45))).steps[0]
    watched = apply_edit(read, _edit(step=_step(nature="watch"))).steps[0]

    assert (longer.hands_minutes, longer.minutes) == (6, 45)
    assert watched.hands_minutes is None


def test_a_new_step_has_its_duration_said_or_none() -> None:
    timed = apply_edit(READ, _edit(step=_step(id=uuid4()))).steps[0]
    untimed = apply_edit(READ, _edit(step=_step(id=uuid4(), minutes=None))).steps[0]

    assert (timed.time_origin, timed.cooks, timed.scale_rule, timed.verified) == (
        TimeOrigin.SAID,
        None,
        None,
        False,
    )
    assert untimed.time_origin is None


READER = StepReader(
    durations=[
        DurationRow("cuire", "casserole", Decimal(12), StepNature.ALONE, scales_with_weight=False),
        DurationRow("enfourner", "four", Decimal(25), StepNature.ALONE, scales_with_weight=False),
        DurationRow("préchauffer", "four", Decimal(12), StepNature.ALONE, scales_with_weight=False),
        DurationRow("laisser reposer", None, Decimal(30), StepNature.ALONE, scales_with_weight=False),
        DurationRow("couper", None, Decimal(3), StepNature.HANDS, scales_with_weight=False),
    ],
    aliases={},
    non_actions=[
        "^c.est pr[êe]t\\b",
        "bon app[ée]tit",
        "^(?:pendant [^,]*,\\s*)?laisse[rz]? [àa] d[ée]couvert\\W*$",
    ],
)


def _written(step: StepEdit) -> StoredStep:
    return with_written_steps_read(READ, apply_edit(READ, _edit(step=step)), READER).steps[0]


def test_a_step_written_by_hand_says_its_duration_like_a_read_one() -> None:
    """« Cuire 20 minutes au four » dit sa durée : elle n'est plus demandée (verif-monde-recettes, 16/12)."""
    bare = {"minutes": None, "nature": None, "appliance_type": None, "temperature_c": None}
    rested = _written(_step(id=uuid4(), text="Laisser reposer 30 minutes.", **bare))
    baked = _written(_step(id=uuid4(), text="Cuire 20 minutes au four à 180 °C.", **bare))

    assert (rested.minutes, rested.time_origin, rested.nature) == (30, TimeOrigin.WRITTEN, StepNature.ALONE)
    assert (baked.minutes, baked.time_origin, baked.appliance_type, baked.temperature_c) == (
        20,
        TimeOrigin.WRITTEN,
        "four",
        180,
    )


def test_a_step_rewritten_by_hand_reads_its_gestures_again() -> None:
    """« Coupez…, enfournez 40 min » : 40 min sans toi après les gestes, pas 40 min de gestes (verif-banc)."""
    baked = READ_STEP.model_copy(update={"nature": StepNature.ALONE, "hands_minutes": 9})
    read = READ.model_copy(update={"steps": [baked]})
    bare = {"minutes": None, "nature": None, "appliance_type": None, "temperature_c": None}

    def rewritten(text: str) -> StoredStep:
        edit = _edit(step=_step(text=text, nature="alone"))
        return with_written_steps_read(read, apply_edit(read, edit), READER).steps[0]

    def written(text: str) -> StoredStep:
        return _written(_step(id=uuid4(), text=text, **bare))

    cut = written("Couper les pommes de terre et enfourner 40 minutes.")
    assert (cut.nature, cut.minutes, cut.time_origin, cut.hands_minutes) == (
        StepNature.ALONE,
        40,
        TimeOrigin.WRITTEN,
        3,
    )
    assert rewritten("Couper le poulet et cuire 40 minutes.").hands_minutes == 3
    assert rewritten("Cuire 40 minutes.").hands_minutes is None
    assert (rewritten("Couper le pain.").nature, rewritten("Couper le pain.").hands_minutes) == (
        StepNature.HANDS,
        None,
    )


def test_a_duration_written_per_crepe_counts_the_draft_servings() -> None:
    bare = {"minutes": None, "nature": None, "appliance_type": None, "temperature_c": None}

    step = _written(_step(id=uuid4(), text="Cuire 2 minutes par crêpe.", **bare))

    assert (step.minutes, step.time_origin) == (8, TimeOrigin.WRITTEN)


def test_what_the_person_says_of_a_rewritten_step_wins_over_its_text() -> None:
    step = _written(_step(text="Laisser reposer 30 minutes.", minutes=25, nature="hands"))

    assert (step.minutes, step.time_origin, step.nature) == (25, TimeOrigin.SAID, StepNature.HANDS)


def test_what_the_person_chose_for_a_step_stays_when_only_its_text_is_rewritten_later() -> None:
    """« À surveiller » au four choisi à l'écriture, le texte seul réécrit à l'enregistrement suivant : la
    nature et l'appareil restent les siens, pas « sans toi » aux plaques que le texte lit (verif-parcours)."""
    chosen = _step(id=uuid4(), text="Cuire les pommes 8 minutes.", nature="watch", minutes=8,
                   appliance_type="four", temperature_c=None)  # fmt: skip

    def saved(read: DraftContent, step: StepEdit) -> DraftContent:
        return with_written_steps_read(read, apply_edit(read, _edit(step=step)), READER)

    rewritten = chosen.model_copy(update={"text": "Cuire les pommes à feu doux 8 minutes."})
    step = saved(saved(DraftContent(), chosen), rewritten).steps[0]

    assert (step.nature, step.appliance_type, step.minutes) == (StepNature.WATCH, "four", 8)


def test_a_rewritten_step_given_back_as_it_was_read_follows_its_new_text() -> None:
    as_read = {
        "text": "Couper les pommes.",
        "nature": StepNature.HANDS,
        "appliance_type": None,
        "temperature_c": None,
    }
    read = READ.model_copy(update={"steps": [READ_STEP.model_copy(update=as_read)]})
    edit = _edit(step=_step(text="Laisser reposer 10 minutes.", nature="hands", appliance_type=None,
                            temperature_c=None))  # fmt: skip

    step = with_written_steps_read(read, apply_edit(read, edit), READER).steps[0]

    assert (step.minutes, step.time_origin, step.nature, step.scale_rule, step.cooks, step.verified) == (
        10,
        TimeOrigin.WRITTEN,
        StepNature.ALONE,
        None,
        None,
        False,
    )


def test_a_step_whose_text_is_unchanged_is_not_read_again() -> None:
    step = _written(_step(minutes=None))

    assert (step.minutes, step.time_origin) == (None, None)


def test_a_said_duration_gives_way_to_a_written_one_but_not_to_an_estimate() -> None:
    said = READ.model_copy(update={"steps": [READ_STEP.model_copy(update={"time_origin": TimeOrigin.SAID})]})

    def rewritten(text: str) -> StoredStep:
        return with_written_steps_read(said, apply_edit(said, _edit(step=_step(text=text))), READER).steps[0]

    assert (rewritten("Cuire les pâtes.").minutes, rewritten("Cuire les pâtes.").time_origin) == (
        30,
        TimeOrigin.SAID,
    )
    assert (rewritten("Cuire 8 minutes.").minutes, rewritten("Cuire 8 minutes.").time_origin) == (
        8,
        TimeOrigin.WRITTEN,
    )


def test_a_step_written_after_a_preheat_bakes_in_the_oven_and_each_step_keeps_its_verb() -> None:
    """Le verbe dit le préchauffage à la fiche : « Cuire 45 minutes » écrit après lui cuit au four (l.560)."""
    preheat = READ_STEP.model_copy(
        update={"id": uuid4(), "text": "Préchauffer le four.", "verb": "préchauffer"}
    )
    read = READ.model_copy(update={"steps": [preheat, READ_STEP]})
    bare = {"minutes": None, "nature": None, "appliance_type": None, "temperature_c": None}
    edit = DraftEdit(
        title="Gratin",
        servings=4,
        ingredients=[_line()],
        steps=[_step(id=preheat.id, text="Préchauffer le four."), _step(text="Cuire 45 minutes.", **bare)],
    )

    kept, baked = with_written_steps_read(read, apply_edit(read, edit), READER).steps

    assert kept.verb == "préchauffer"
    assert (baked.verb, baked.appliance_type, baked.minutes, baked.nature) == (
        "enfourner",
        "four",
        45,
        StepNature.ALONE,
    )


def test_a_step_rewritten_without_a_gesture_loses_its_verb() -> None:
    """Un verbe resté d'un ancien texte dirait un préchauffage que l'étape ne fait plus."""
    read = READ.model_copy(update={"steps": [READ_STEP.model_copy(update={"verb": "préchauffer"})]})

    step = with_written_steps_read(
        read, apply_edit(read, _edit(step=_step(text="Pour la sauce :"))), READER
    ).steps[0]

    assert (step.text, step.verb) == ("Pour la sauce :", None)


COOKED = READ_STEP.model_copy(
    update={"text": "Cuire 3 heures.", "nature": StepNature.ALONE, "minutes": 180,
            "time_origin": TimeOrigin.WRITTEN, "appliance_type": "plaques", "temperature_c": None}
)  # fmt: skip
BARE = {"minutes": None, "nature": None, "appliance_type": None, "temperature_c": None}


def _cooked_then(text: str) -> list[StoredStep]:
    """Une cuisson lue, puis une étape écrite à la main."""
    edit = DraftEdit(
        title="Gratin",
        servings=4,
        ingredients=[_line()],
        steps=[
            _step(
                text=COOKED.text, nature="alone", minutes=180, appliance_type="plaques", temperature_c=None
            ),
            _step(id=uuid4(), text=text, **BARE),
        ],
    )
    read = READ.model_copy(update={"steps": [COOKED]})
    return with_written_steps_read(read, apply_edit(read, edit), READER).steps


@pytest.mark.parametrize(
    "text",
    ["Laissez à découvert.", "Pendant les deux dernières heures, laissez à découvert.", "C'est prêt !"],
)
def test_a_sentence_without_gesture_written_by_hand_joins_the_step_before(text: str) -> None:
    """« Laissez à découvert » dit comment cuire l'étape d'avant : seule, elle demanderait sa durée et ôterait
    son temps à la fiche ; ôtée, la consigne de la personne disparaissait sans un mot."""
    (step,) = _cooked_then(text)

    assert (step.id, step.text) == (COOKED.id, f"Cuire 3 heures. {text}")
    assert (step.nature, step.minutes, step.appliance_type) == (StepNature.ALONE, 180, "plaques")


def test_a_sentence_without_gesture_joins_a_step_written_without_a_full_stop() -> None:
    edit = DraftEdit(
        title="Gratin",
        servings=4,
        ingredients=[_line()],
        steps=[
            _step(id=uuid4(), text="Cuire 3 heures", **BARE),
            _step(id=uuid4(), text="Laissez à découvert", **BARE),
        ],
    )

    (step,) = with_written_steps_read(READ, apply_edit(READ, edit), READER).steps

    assert (step.text, step.minutes) == ("Cuire 3 heures. Laissez à découvert", 180)


def test_a_sentence_without_gesture_leaves_the_draft_when_no_step_can_take_it() -> None:
    """« Bon appétit ! » ferait de l'étape d'avant une phrase sans geste ; avant la première, rien ne la
    prend : elle quitte le brouillon, comme d'un texte lu."""
    edit = DraftEdit(
        title="Gratin",
        servings=4,
        ingredients=[_line()],
        steps=[
            _step(id=uuid4(), text="C'est prêt !", **BARE),
            _step(),
            _step(id=uuid4(), text="Bon appétit !", **BARE),
        ],
    )

    steps = with_written_steps_read(READ, apply_edit(READ, edit), READER).steps

    assert [(step.id, step.text) for step in steps] == [(READ_STEP.id, "Cuire.")]


def test_a_sentence_without_gesture_leaves_the_draft_when_joined_it_would_be_too_long() -> None:
    long = "Cuire 3 heures en remuant de temps en temps" + " et en goûtant" * 39 + "."
    edit = DraftEdit(
        title="Gratin",
        servings=4,
        ingredients=[_line()],
        steps=[_step(id=uuid4(), text=long, **BARE), _step(id=uuid4(), text="Laissez à découvert.", **BARE)],
    )

    steps = with_written_steps_read(READ, apply_edit(READ, edit), READER).steps

    assert [step.text for step in steps] == [long]
