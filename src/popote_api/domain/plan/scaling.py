"""Des recettes retenues à l'instance du plan (spec Cuisiner § 4.5 et § 10.3).

Chaque recette est mise à l'échelle par un seul facteur, parts retenues sur parts écrites : les
durées suivent la règle de leur étape, les places d'un appareil les fois et demie entamées. Les
quantités ne sont pas réécrites ici : elles se montrent à part (§ 11.1). S'ajoutent les gestes que
la recette ne dit pas : sortir ce qui cuit, allumer le four avant chaque groupe de températures. Les
gestes écrits avant l'attente d'une étape sans toi (« coupez les courgettes et enfournez 40 min ») sont
une étape à part, qui retient un cuisinier et lance l'attente ; une étape sans toi que rien ne précède en
reçoit une d'une minute, le geste qui la met en route.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Final

from popote_api.domain.plan.model import Dependency, Instance, Link, LinkKind, Step, steps_in_cycles
from popote_api.domain.recipes.durations import ScaleRule, StepNature, scaled_duration

# Recettes et gestes ajoutés compris : le repli « 5 recettes » de la décision D1, que seule une mesure du pire
# cas sur le conteneur d'essai peut relever (docs/plan-de-cuisine.md, « Le pire cas »).
MAX_PLAN_STEPS: Final = 150
OVEN: Final = "four"
LIGHT_OVEN: Final = "light_oven"
PREHEAT: Final = "preheat"
PREHEAT_MINUTES: Final = 5
# Deux plats dont les températures s'écartent de 10 °C au plus partagent le four et son préchauffage.
TEMPERATURE_GROUP_GAP: Final = 10
_GESTURE_MINUTES: Final = 1
_TAKEN_OUT_OF: Final = frozenset({OVEN, "air_fryer", "micro_ondes"})
# Le verbe du référentiel des durées qui règle le four : le plan pose lui-même ce préchauffage.
_PREHEAT_GESTURE: Final = "préchauffer"


@dataclass(frozen=True, slots=True)
class RecipeStep:
    rank: int
    nature: StepNature
    minutes: Decimal  # pour les parts écrites de la recette
    scale_rule: ScaleRule
    appliance: str | None
    temperature: int | None
    chained: bool
    depends_on: tuple[int, ...]  # rangs ; vide : l'étape d'avant dans la recette
    food: str | None
    gesture: str | None
    cut: str | None
    hands: Decimal | None = None  # les gestes faits avant l'attente d'une étape sans toi, aux parts écrites
    meanwhile: bool = False  # « Pendant ce temps, … » : l'étape se fait pendant celle d'avant


@dataclass(frozen=True, slots=True)
class Recipe:
    id: str
    servings: int
    steps: tuple[RecipeStep, ...]


class PlanRefusal(Exception):
    """Un menu qu'aucun calcul ne peut planifier : le refus se décide avant de chercher."""


class PlanTooBig(PlanRefusal):
    def __init__(self, max_steps: int) -> None:
        super().__init__(max_steps)
        self.max_steps = max_steps


class MissingAppliance(PlanRefusal):
    def __init__(self, appliance: str, recipes: tuple[str, ...]) -> None:
        super().__init__(appliance, recipes)
        self.appliance = appliance
        self.recipes = recipes


class ApplianceTooSmall(PlanRefusal):
    """Un plat n'est jamais coupé en fournées : il entre dans l'appareil, ou le plan est refusé."""

    def __init__(self, appliance: str, needed: int, places: int) -> None:
        super().__init__(appliance, needed, places)
        self.appliance = appliance
        self.needed = needed
        self.places = places


class DependencyCycle(PlanRefusal):
    def __init__(self, recipe: str, steps: tuple[str, ...]) -> None:
        super().__init__(recipe, steps)
        self.recipe = recipe
        self.steps = steps


def places_taken(factor: Fraction) -> int:
    """Une place par fois et demie entamée : deux fois la recette, deux places ; trois fois, deux."""
    return -(-2 * factor.numerator // (3 * factor.denominator))


def group_temperatures(temperatures: Iterable[int]) -> list[list[int]]:
    groups: list[list[int]] = []
    for temperature in sorted(set(temperatures)):
        if groups and temperature - groups[-1][0] <= TEMPERATURE_GROUP_GAP:
            groups[-1].append(temperature)
        else:
            groups.append([temperature])
    return groups


def retain(
    menu: Sequence[tuple[Recipe, int]],
    *,
    cooks: tuple[int, ...],
    appliances: Mapping[str, int],
    chain_gap: int = 2,
    learned: Mapping[str, Decimal] | None = None,
) -> Instance:
    """`menu` : chaque recette et ses parts retenues. `learned` : durées du foyer, apprises ou dites,
    ramenées aux parts écrites et rangées par identifiant d'étape ; elles priment sur la recette."""
    steps: list[Step] = []
    links: list[Link] = []
    dependencies: list[Dependency] = []
    for recipe, servings in menu:
        factor = Fraction(servings, recipe.servings)
        _add_recipe(recipe, factor, chain_gap, learned or {}, steps, links, dependencies)
    _add_preheats(steps, links, dependencies)
    return Instance(
        steps=tuple(steps),
        links=tuple(links),
        dependencies=tuple(dependencies),
        cooks=cooks,
        appliances=dict(appliances),
        chain_gap=chain_gap,
    )


def check_size(instance: Instance) -> None:
    """Lève le refus d'un menu impossible à planifier, avant tout calcul."""
    if len(instance.steps) > MAX_PLAN_STEPS:
        raise PlanTooBig(MAX_PLAN_STEPS)
    missing: dict[str, set[str]] = defaultdict(set)
    for step in instance.steps:
        if step.appliance is not None and step.appliance not in instance.appliances:
            missing[step.appliance].update(step.recipes)
    if missing:
        appliance = min(missing)
        raise MissingAppliance(appliance, tuple(sorted(missing[appliance])))
    for step in instance.steps:
        if step.appliance is not None and step.places > instance.appliances[step.appliance]:
            raise ApplianceTooSmall(step.appliance, step.places, instance.appliances[step.appliance])
    looping = steps_in_cycles(instance)
    if looping:
        recipe = looping[0].recipes[0]
        raise DependencyCycle(recipe, tuple(step.id for step in looping if step.recipes[0] == recipe))


def _add_recipe(
    recipe: Recipe,
    factor: Fraction,
    chain_gap: int,
    learned: Mapping[str, Decimal],
    steps: list[Step],
    links: list[Link],
    dependencies: list[Dependency],
) -> None:
    def step_id(rank: int) -> str:
        return f"{recipe.id}:{rank}"

    decimal_factor = Decimal(factor.numerator) / Decimal(factor.denominator)
    # Une étape écrite « pendant ce temps » attend ce qu'attendait celle d'avant, et l'étape qui suit les
    # attend toutes deux : elle sort de la première (« égouttez » après les haricots, pas après les tomates).
    # L'arc vers l'étape d'avant est la chaîne par défaut, qu'une recette gardée écrit aussi en arcs.
    written: dict[int, tuple[int, ...]] = {}
    leads: dict[int, int] = {}
    together: tuple[int, ...] = ()  # l'étape d'avant, suivie de celles écrites pendant elle
    waited: tuple[int, ...] = ()  # ce qu'attendait la première d'entre elles
    for recipe_step in recipe.steps:
        rank = recipe_step.rank
        arcs = () if recipe_step.depends_on == together[-1:] else recipe_step.depends_on
        if recipe_step.meanwhile and together and not arcs:
            written[rank] = waited
            together = (*together, rank)
            continue
        written[rank] = arcs or together
        if not arcs and len(together) > 1:
            leads[rank] = together[0]
        waited, together = written[rank], (rank,)
    # « Préchauffez le four » ne cuit rien : le plan préchauffe pour le plat. Ce qui suivait l'étape attend
    # les gestes écrits avec elle (« et beurrez le moule »), sinon ce qu'elle attendait.
    preheats = {recipe_step.rank for recipe_step in recipe.steps if _is_preheat(recipe_step)}
    gestures = {
        recipe_step.rank: scaled_duration(recipe_step.hands, ScaleRule.LINEAR, decimal_factor)
        for recipe_step in recipe.steps
        if recipe_step.hands is not None
    }
    dropped = preheats - gestures.keys()
    # Une étape sans toi que rien ne précède ne part pas seule à « C'est parti » : quelqu'un met les lentilles
    # sur le feu, et ce geste lance le minuteur.
    for recipe_step in recipe.steps:
        if (
            recipe_step.nature is StepNature.ALONE
            and recipe_step.rank not in gestures
            and recipe_step.rank not in preheats
            and not _without_preheats(written[recipe_step.rank], written, dropped)
        ):
            gestures[recipe_step.rank] = _GESTURE_MINUTES
    with_hands = gestures.keys()

    # Une étape de la recette commence par ses gestes d'avant l'attente, s'il y en a, et finit par son
    # attente ; il ne reste d'un préchauffage que ses gestes.
    def entry(rank: int) -> str:
        return f"{step_id(rank)}:hands" if rank in with_hands else step_id(rank)

    def end(rank: int) -> str:
        return entry(rank) if rank in preheats else step_id(rank)

    parents: dict[int, tuple[int, ...]] = {}
    incoming: dict[int, Link] = {}
    # Le four reste à la température que la recette lui a donnée : « Enfournez » après « Préchauffez à
    # 200 °C » cuit à 200 °C.
    oven_temperature: int | None = None
    for recipe_step in recipe.steps:
        temperature = recipe_step.temperature
        if recipe_step.appliance == OVEN:
            if temperature is None:
                temperature = oven_temperature
            oven_temperature = temperature
        if recipe_step.rank in dropped:
            continue
        ranks = _without_preheats(written[recipe_step.rank], written, dropped)
        parents[recipe_step.rank] = ranks
        identifier = step_id(recipe_step.rank)
        if recipe_step.rank in with_hands:
            # Le verbe de l'étape dit son attente, pas ses gestes : ils ne fusionnent pas sur lui.
            steps.append(
                Step(
                    id=entry(recipe_step.rank),
                    recipes=(recipe.id,),
                    label_code=None,
                    nature=StepNature.HANDS,
                    duration=gestures[recipe_step.rank],
                    appliance=None,
                    temperature=None,
                    places=0,
                )
            )
        if recipe_step.rank not in preheats:
            steps.append(
                Step(
                    id=identifier,
                    recipes=(recipe.id,),
                    label_code=None,
                    nature=recipe_step.nature,
                    duration=scaled_duration(
                        learned.get(identifier, recipe_step.minutes), recipe_step.scale_rule, decimal_factor
                    ),
                    appliance=recipe_step.appliance,
                    temperature=temperature,
                    places=0 if recipe_step.appliance is None else places_taken(factor),
                    food=recipe_step.food,
                    gesture=recipe_step.gesture,
                    cut=recipe_step.cut,
                )
            )
            if recipe_step.rank in with_hands:
                links.append(Link(entry(recipe_step.rank), identifier, LinkKind.LAUNCH, 0))
        if not ranks:
            continue
        # Le lien part de la plus récente des étapes attendues ; les autres restent des dépendances.
        lead = leads.get(recipe_step.rank)
        latest = end(lead if lead in ranks else max(ranks))
        if _is_cooking(recipe_step) and recipe_step.rank not in with_hands:
            incoming[recipe_step.rank] = Link(latest, identifier, LinkKind.LAUNCH, 0)
        elif recipe_step.chained:
            incoming[recipe_step.rank] = Link(latest, entry(recipe_step.rank), LinkKind.CHAINED, chain_gap)

    chained_after = {link.before for link in incoming.values() if link.kind is LinkKind.CHAINED}
    exits: dict[str, str] = {}
    for recipe_step in recipe.steps:
        identifier = step_id(recipe_step.rank)
        if recipe_step.rank in preheats or not _is_cooking(recipe_step) or identifier in chained_after:
            continue  # l'étape enchaînée qui suit la cuisson est son geste de sortie : « égoutte »
        exits[identifier] = f"{identifier}:exit"
        steps.append(
            Step(
                id=exits[identifier],
                recipes=(recipe.id,),
                label_code="exit_take_out" if recipe_step.appliance in _TAKEN_OUT_OF else "exit_turn_off",
                nature=StepNature.HANDS,
                duration=_GESTURE_MINUTES,
                appliance=None,
                temperature=None,
                places=0,
            )
        )
        links.append(Link(identifier, exits[identifier], LinkKind.EXIT, chain_gap))

    links.extend(incoming.values())
    for rank, ranks in parents.items():
        linked = incoming[rank].before if rank in incoming else None
        for parent in ranks:
            before = end(parent)
            if before != linked:
                # Ce qui suit une cuisson attend qu'elle soit sortie.
                dependencies.append(Dependency(exits.get(before, before), entry(rank)))


def _add_preheats(steps: list[Step], links: list[Link], dependencies: list[Dependency]) -> None:
    dishes = [step for step in steps if step.appliance == OVEN and step.temperature is not None]
    for group in group_temperatures(dish.temperature for dish in dishes if dish.temperature is not None):
        served = [dish for dish in dishes if dish.temperature in group]
        recipes = tuple(sorted({recipe for dish in served for recipe in dish.recipes}))
        target = max(group)
        light, heat = f"oven:{target}:light", f"oven:{target}:heat"
        steps.append(Step(light, recipes, LIGHT_OVEN, StepNature.HANDS, _GESTURE_MINUTES, OVEN, target, 0))
        steps.append(Step(heat, recipes, PREHEAT, StepNature.ALONE, PREHEAT_MINUTES, OVEN, target, 0))
        links.append(Link(light, heat, LinkKind.LAUNCH, 0))
        dependencies.extend(Dependency(heat, dish.id) for dish in served)


def oven_temperature(step: Step) -> int | None:
    """La température à laquelle l'étape tient le four, nulle hors du four. Allumer le four dit sa température
    sans encore le tenir : le geste se fait pendant la dernière minute du plat d'avant."""
    if step.appliance != OVEN or step.label_code == LIGHT_OVEN:
        return None
    return step.temperature


def _without_preheats(
    ranks: tuple[int, ...], written: Mapping[int, tuple[int, ...]], preheats: set[int]
) -> tuple[int, ...]:
    """Les étapes attendues, dans leur ordre, chaque préchauffage remplacé par ce qu'il attendait : une
    recette écrite à la main peut enchaîner des préchauffages, ou les faire s'attendre en boucle."""
    kept: dict[int, None] = {}
    seen: set[int] = set()
    pending = list(reversed(ranks))
    while pending:
        rank = pending.pop()
        if rank in seen:
            continue
        seen.add(rank)
        if rank in preheats:
            pending.extend(reversed(written[rank]))
        else:
            kept[rank] = None
    return tuple(kept)


def _is_preheat(recipe_step: RecipeStep) -> bool:
    return recipe_step.gesture == _PREHEAT_GESTURE and recipe_step.appliance == OVEN


def _is_cooking(recipe_step: RecipeStep) -> bool:
    return recipe_step.nature is StepNature.ALONE and recipe_step.appliance is not None
