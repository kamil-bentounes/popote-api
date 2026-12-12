"""La mesure du pire cas du plan (`ops/measure_plan.py`) et les limites qu'elle fixe."""

import re
import sys
from pathlib import Path

import pytest

from popote_api.domain.plan import exact, scaling, search
from popote_api.domain.plan.model import Instance
from popote_api.domain.plan.scaling import PlanTooBig, check_size

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import measure_plan

DOCUMENTATION = Path(__file__).resolve().parents[2] / "docs" / "plan-de-cuisine.md"


def documented(constant: str) -> int:
    """La valeur de `constant` dans le tableau des limites de « Le pire cas »."""
    section = DOCUMENTATION.read_text().split("\n## Le pire cas\n")[1].split("\n## ")[0]
    match = re.search(rf"^\| `{constant}`[^|]* \| ([\d ]+) \|", section, re.MULTILINE)
    assert match is not None, constant
    return int(match.group(1).replace(" ", ""))


def recipe_steps(instance: Instance) -> int:
    return sum(step.label_code is None for step in instance.steps)


def test_the_limits_are_those_of_the_measured_worst_case() -> None:
    """Changer une limite fait échouer ce test jusqu'à ce que la mesure et son tableau suivent."""
    assert documented("MAX_PLAN_STEPS") == scaling.MAX_PLAN_STEPS
    assert documented("UNITS_PER_STEP") == search.UNITS_PER_STEP
    assert documented("MAX_EXACT_STEPS") == exact.MAX_EXACT_STEPS
    assert documented("UNITS") == exact.UNITS


def test_the_largest_menu_is_the_spec_maximum_and_is_refused() -> None:
    instance = measure_plan.sized_menu(320)
    assert len({step.recipes[0] for step in instance.steps if len(step.recipes) == 1}) == 8
    assert (len(instance.cooks), len(instance.appliances)) == (4, 3)
    with pytest.raises(PlanTooBig):
        check_size(instance)


def test_the_largest_accepted_menu_is_one_step_short_of_a_refusal() -> None:
    accepted = measure_plan.largest_accepted_menu()
    check_size(accepted)
    longer = measure_plan.sized_menu(recipe_steps(accepted) + 1)
    with pytest.raises(PlanTooBig):
        check_size(longer)


def test_the_exact_menu_goes_through_the_exact_search() -> None:
    instance = measure_plan.exact_menu()
    assert len(instance.steps) == exact.MAX_EXACT_STEPS
    assert len(instance.steps) - len(instance.links) <= exact.MAX_BLOCKS


def test_the_measure_fails_only_when_an_accepted_menu_is_too_long(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(exact, "UNITS", 100)
    monkeypatch.setattr(measure_plan, "largest_accepted_menu", lambda: measure_plan.sized_menu(10))
    assert measure_plan.main(["10"]) == 0
    assert measure_plan.main(["10", "--limit", "0"]) == 1
    monkeypatch.setattr(scaling, "MAX_PLAN_STEPS", 1)
    assert measure_plan.main(["10", "--limit", "0"]) == 0
    printed = capsys.readouterr().out
    assert "| 10 étapes de recette | " in printed and "| recherche exacte | " in printed


@pytest.mark.perf
def test_the_worst_case_fits_in_thirty_seconds() -> None:
    assert measure_plan.main([]) == 0
