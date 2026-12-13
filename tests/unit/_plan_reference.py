"""Les 40 cas de référence de la recherche : 6 écrits à la main, 34 fabriqués à graine fixe.

Un petit cas se mesure à l'oracle de la grille, l'optimum de tous les plans ; un plus grand, à l'oracle des
ordres, le meilleur plan que le générateur sait poser. Un cas qui a fait échouer la recherche reste dans la
liste.
"""

from dataclasses import dataclass
from random import Random

from _plan_exact_orders import blocks
from _plan_recipes import ALONE, HANDS, WATCH, bake, curry, gratin, lasagna, rice, slaw, step

from popote_api.domain.plan.model import Instance
from popote_api.domain.plan.scaling import Recipe, RecipeStep, retain

KITCHEN = {"four": 1, "plaques": 2}
GRID_CASES = 17
ORDERS_CASES = 17


@dataclass(frozen=True, slots=True)
class ReferenceCase:
    name: str
    instance: Instance
    on_the_grid: bool  # sinon, mesuré à l'oracle des ordres


def reference_cases() -> list[ReferenceCase]:
    return [*_hand_written(), *fabricated_cases()]


def fabricated_cases() -> list[ReferenceCase]:
    grid = _fabricate(Random(1), GRID_CASES, on_the_grid=True)
    orders = _fabricate(Random(2), ORDERS_CASES, on_the_grid=False)
    return [ReferenceCase(f"grid-{index}", instance, True) for index, instance in enumerate(grid)] + [
        ReferenceCase(f"orders-{index}", instance, False) for index, instance in enumerate(orders)
    ]


def _hand_written() -> list[ReferenceCase]:
    pans = [
        Recipe(f"pan{index}", 2, (step(1, HANDS, 1), step(2, ALONE, 4, appliance="plaques")))
        for index in range(3)
    ]
    return [
        ReferenceCase(
            "spec-example",
            retain([(lasagna(), 4), (curry(), 4), (gratin(), 2)], cooks=(0, 1), appliances=KITCHEN),
            on_the_grid=False,
        ),
        ReferenceCase("nested", retain([(slaw(), 2), (rice(), 2)], cooks=(0,), appliances=KITCHEN), True),
        ReferenceCase(
            "oven-change",
            retain([bake("cake", 160), bake("pizza", 240)], cooks=(0,), appliances=KITCHEN),
            False,
        ),
        ReferenceCase("merge", onion_salads(), True),
        ReferenceCase(
            "two-cooks", retain([(slaw(), 2), (rice(), 2)], cooks=(0, 1), appliances=KITCHEN), True
        ),
        ReferenceCase(
            "appliance-bottleneck",
            retain([(pan, 2) for pan in pans], cooks=(0, 1), appliances={"plaques": 1}),
            True,
        ),
    ]


def onion_salads() -> Instance:
    """Un seul cuisinier émince l'oignon de deux salades : 10 minutes en un geste, 12 en deux."""
    slice_onion = step(1, HANDS, 4, food="onion", gesture="slice", cut="thin")
    salads = [Recipe(name, 2, (slice_onion, step(2, HANDS, 2))) for name in ("salad", "salsa")]
    return retain([(salad, 2) for salad in salads], cooks=(0,), appliances=KITCHEN)


def _fabricate(rng: Random, count: int, *, on_the_grid: bool) -> list[Instance]:
    """Un petit cas : au plus 5 blocs, 8 étapes, des durées d'au plus 6 minutes et 24 minutes en tout ; un
    grand : de 6 à 8 blocs, des durées d'au plus 20 minutes."""
    max_minutes = 6 if on_the_grid else 20
    instances: list[Instance] = []
    while len(instances) < count:
        menu = [
            (_recipe(rng, f"r{index}", rng.randint(1, 3), max_minutes), 2)
            for index in range(rng.randint(1, 3) if on_the_grid else rng.randint(3, 4))
        ]
        instance = retain(
            menu,
            cooks=tuple(range(rng.randint(1, 3))),
            appliances={"four": rng.randint(1, 2), "plaques": rng.randint(1, 2)},
        )
        block_count = len(set(blocks(instance).values()))
        durations = [step.duration for step in instance.steps]
        if on_the_grid:
            kept = block_count <= 5 and len(durations) <= 8 and max(durations) <= 6 and sum(durations) <= 24
        else:
            kept = 6 <= block_count <= 8
        if kept:
            instances.append(instance)
    return instances


def _recipe(rng: Random, name: str, step_count: int, max_minutes: int) -> Recipe:
    steps: list[RecipeStep] = []
    for rank in range(1, step_count + 1):
        nature = rng.choice([HANDS, HANDS, WATCH, ALONE])
        appliance = None if nature is HANDS else rng.choice([None, "four", "plaques", "plaques"])
        sliced = nature is HANDS and rng.random() < 0.5
        steps.append(
            step(
                rank,
                nature,
                rng.randint(1, max_minutes),
                appliance=appliance,
                temperature=rng.choice([180, 200, 220]) if appliance == "four" else None,
                chained=rank > 1 and rng.random() < 0.3,
                food="onion" if sliced else None,
                gesture="slice" if sliced else None,
            )
        )
    return Recipe(name, 2, tuple(steps))
