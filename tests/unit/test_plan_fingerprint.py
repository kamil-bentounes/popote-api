"""La version d'un plan et la graine de sa recherche (spec Cuisiner § 10.3, amendement A8)."""

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest
from _plan_recipes import curry, gratin, lasagna

from popote_api.domain.plan import fingerprint as fingerprint_module
from popote_api.domain.plan.fingerprint import fingerprint, inputs_hash, plan_seed
from popote_api.domain.plan.model import Dependency, Instance, Pin
from popote_api.domain.plan.scaling import retain

SESSION = UUID("0b6f6a52-3c1e-4c8e-9a51-0f4f3b0f7d21")


def example(
    *, cooks: tuple[int, ...] = (0, 1), appliances: dict[str, int] | None = None, gratin_at: int = 185
) -> Instance:
    return retain(
        [(lasagna(), 4), (curry(), 4), (gratin(gratin_at), 2)],
        cooks=cooks,
        appliances={"four": 2, "plaques": 4} if appliances is None else appliances,
    )


def test_the_same_inputs_give_the_same_version_whatever_the_order_of_the_appliances() -> None:
    version = fingerprint(example())

    assert version == fingerprint(example(appliances={"plaques": 4, "four": 2}))
    assert len(version) == 32 and int(version, 16) >= 0


def test_the_version_is_pinned_so_that_changing_it_is_a_decision() -> None:
    assert fingerprint(example()) == "47746c4347ddcea6180329bab8cd66d8"


def test_the_algorithm_version_is_part_of_the_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    before = fingerprint(example())
    monkeypatch.setattr(fingerprint_module, "PLAN_ALGO_VERSION", fingerprint_module.PLAN_ALGO_VERSION + 1)

    assert fingerprint(example()) != before


def _learned_duration() -> Instance:
    learned = {"curry:2": Decimal(12)}
    return retain(
        [(lasagna(), 4), (curry(), 4), (gratin(), 2)],
        cooks=(0, 1),
        appliances={"four": 2, "plaques": 4},
        learned=learned,
    )


CHANGES: dict[str, Callable[[], Instance]] = {
    "a duration": _learned_duration,
    "a temperature": lambda: example(gratin_at=200),
    "one cook less": lambda: example(cooks=(0,)),
    "another cook rank": lambda: example(cooks=(0, 2)),
    "the places of an appliance": lambda: example(appliances={"four": 3, "plaques": 4}),
    "an appliance turned on": lambda: example(appliances={"four": 2, "plaques": 4, "friteuse": 1}),
    "the chain gap": lambda: replace(example(), chain_gap=5),
    "a dependency": lambda: replace(
        example(), dependencies=(*example().dependencies, Dependency("curry:1", "gratin:1"))
    ),
    "a link less": lambda: replace(example(), links=example().links[1:]),
    "a step under way": lambda: replace(example(), pins=(Pin("curry:1", 0),)),
    "the cook of a step under way": lambda: replace(example(), pins=(Pin("curry:1", 1),)),
    "the cut of a step": lambda: replace(
        example(), steps=(replace(example().steps[0], cut="dice"), *example().steps[1:])
    ),
}


@pytest.mark.parametrize("changed", CHANGES.values(), ids=CHANGES.keys())
def test_any_change_of_the_inputs_changes_the_version(changed: Callable[[], Instance]) -> None:
    assert fingerprint(changed()) != fingerprint(example())


def test_the_inputs_hash_adds_the_version_the_plan_is_computed_from() -> None:
    version = fingerprint(example())

    first = inputs_hash(version, None)

    assert first == inputs_hash(version, None)
    assert len(first) == 64
    assert first != inputs_hash(version, fingerprint(example(cooks=(0,))))
    assert first != inputs_hash(fingerprint(example(cooks=(0,))), None)


def test_the_seed_comes_from_the_session_and_the_inputs_and_is_pinned() -> None:
    hashed = inputs_hash(fingerprint(example()), None)

    seed = plan_seed(SESSION, hashed)

    assert seed == 17399342351089935441
    assert 0 <= seed < 2**64
    assert seed != plan_seed(UUID(int=SESSION.int + 1), hashed)
    assert seed != plan_seed(SESSION, inputs_hash(fingerprint(example()), hashed[:32]))
