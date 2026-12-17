"""Corriger une recette (spec Cuisiner § 8.4, K6) : le brouillon prérempli de ce que la recette écrit.

Chaque ligne et chaque étape y garde son identifiant, pour que la correction gardée mette la recette à jour
en place. Le brouillon montre ce que la recette écrit, pas ce que le foyer a appris ; ce qu'il ne sait pas
dire (un appareil hors du catalogue) n'y est pas. Une recette qu'un brouillon ne tient pas est
refusée, jamais tronquée.
"""

from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from popote_api.api.recipe_corrections import correction_draft
from popote_api.domain.recipes.durations import ScaleRule, StepNature, TimeOrigin
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.schemas.recipe_drafts import DraftContent, StoredIngredient, StoredStep

CREAM = uuid4()


def _recipe(**changes: Any) -> dict[str, Any]:
    return {"title": "Gratin", "yield_servings": 4, "servings_origin": None} | changes


def _line(**changes: Any) -> dict[str, Any]:
    return {
        "id": uuid4(), "raw_text": "20 cl de crème", "qty": Decimal(20), "unit": "cl", "food_id": CREAM,
        "confidence": Decimal("0.9"), "state": "recognized", "grams_reference": None, "ciqual_subgroup": None,
    } | changes  # fmt: skip


def _step(**changes: Any) -> dict[str, Any]:
    return {
        "id": uuid4(), "text": "Enfourner.", "verb": "enfourner", "load_type": "passif",
        "duration_min": Decimal(30), "duration_source": "declaree", "time_origin": None,
        "scale_rule": "fixed", "appliance_type": "four", "temperature_c": 180, "needs_check": False,
        "hands_min": None,
    } | changes  # fmt: skip


def test_each_line_and_step_keeps_its_identifier_and_what_the_recipe_writes() -> None:
    line, salt, step = _line(), _line(raw_text="Sel", qty=None, unit=None, state="seasoning"), _step()

    draft = correction_draft(_recipe(servings_origin="assumed"), [line, salt], [step])

    assert draft == DraftContent(
        title="Gratin",
        servings=4,
        servings_origin=ServingsOrigin.ASSUMED,
        ingredients=[
            StoredIngredient(
                id=line["id"], text="20 cl de crème", quantity=20, unit="cl", food_id=CREAM, confidence=0.9
            ),
            StoredIngredient(id=salt["id"], text="Sel", food_id=CREAM, confidence=0.9, counted=False),
        ],
        steps=[
            StoredStep(
                id=step["id"], text="Enfourner.", verb="enfourner", nature=StepNature.ALONE, minutes=30,
                time_origin=TimeOrigin.WRITTEN, scale_rule=ScaleRule.FIXED, appliance_type="four",
                temperature_c=180, verified=True,
            )
        ],
    )  # fmt: skip


def test_a_line_carries_the_grams_the_sheet_counts_for_it() -> None:
    soda = {"raw_text": "2 c. à café de bicarbonate", "qty": Decimal(2), "unit": "c. à café"}
    lines = [
        _line(**soda, grams_reference=Decimal(10), state=None),
        _line(**soda, grams_reference=Decimal(10), state="recognized"),
        _line(**soda, grams_reference=Decimal(10), state="how_much"),
        _line(**soda, grams_reference=None, state=None),
    ]

    draft = correction_draft(_recipe(), lines, [])

    assert [line.grams_reference for line in draft.ingredients] == [10, 10, None, None]


def test_what_the_catalogue_leaves_unsaid_is_read_as_the_sheet_reads_it() -> None:
    draft = correction_draft(
        _recipe(title=None, yield_servings=None),
        [_line(confidence=None, food_id=None, state=None)],
        [_step(load_type=None, duration_source="llm", scale_rule=None, needs_check=True)],
    )

    assert (draft.title, draft.servings, draft.servings_origin) == (None, None, ServingsOrigin.WRITTEN)
    assert (draft.ingredients[0].confidence, draft.ingredients[0].counted) == (1.0, True)
    step = draft.steps[0]
    assert (step.nature, step.time_origin, step.scale_rule, step.verified) == (
        None, TimeOrigin.ESTIMATED, None, False
    )  # fmt: skip


@pytest.mark.parametrize(
    ("minutes", "origin", "expected"),
    [
        (Decimal("12.5"), "said", (13, TimeOrigin.SAID)),
        (Decimal(0), None, (1, TimeOrigin.WRITTEN)),
        (None, None, (None, None)),
    ],
)
def test_a_written_duration_is_whole_minutes_with_its_origin(
    minutes: Decimal | None, origin: str | None, expected: tuple[int | None, TimeOrigin | None]
) -> None:
    step = _step(duration_min=minutes, duration_source=None, time_origin=origin)

    draft = correction_draft(_recipe(), [], [step])

    assert (draft.steps[0].minutes, draft.steps[0].time_origin) == expected


def test_the_gestures_before_a_step_left_alone_are_whole_minutes() -> None:
    draft = correction_draft(_recipe(), [], [_step(hands_min=Decimal("5.5"))])

    assert (draft.steps[0].minutes, draft.steps[0].hands_minutes) == (30, 6)


@pytest.mark.parametrize("appliance", ["micro_ondes", "blender", "autocuiseur"])
def test_an_appliance_of_the_catalogue_is_kept(appliance: str) -> None:
    """Le micro-ondes perdu à la correction ne s'éteignait plus au plan (verif-monde-cuisine, 17/12)."""
    draft = correction_draft(_recipe(), [], [_step(appliance_type=appliance, temperature_c=None)])

    assert draft.steps[0].appliance_type == appliance


def test_an_appliance_outside_the_catalogue_is_left_out() -> None:
    draft = correction_draft(_recipe(), [], [_step(appliance_type="barbecue", temperature_c=None)])

    assert draft.steps[0].appliance_type is None


@pytest.mark.parametrize(
    ("recipe", "lines"),
    [
        (_recipe(title="T" * 121), []),
        (_recipe(yield_servings=24), []),
        (_recipe(), [_line() for _ in range(61)]),
        (_recipe(), [_line(raw_text="Crème\x00")]),
    ],
)
def test_a_recipe_beyond_what_a_draft_holds_is_refused_never_cut(
    recipe: dict[str, Any], lines: list[dict[str, Any]]
) -> None:
    with pytest.raises(ValidationError):
        correction_draft(recipe, lines, [])
