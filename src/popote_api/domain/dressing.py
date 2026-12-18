"""Le dressage d'une session (spec Cuisiner § 12.1, K13) : pur, mêmes entrées, même sortie.

Pour chaque recette cuite : combien de barquettes pour chacun, quel poids, quelles valeurs, et pour chaque
personne un diagnostic (léger, copieux) et un complément de protéines. Le plat se partage au prorata du repas
visé de chacun (35 % de son énergie du jour, K-C4) : c'est la seule trace des objectifs dans la sortie, et
`Dressing.for_member` ne rend que des grammes, des nombres de barquettes et des codes.
"""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from functools import partial
from typing import Final, Literal
from uuid import UUID

from popote_api.domain.recipes.plausibility import GRAMS_PER_SERVING

# K-C4 : le repas visé, pour toute barquette.
MEAL_SHARE: Final = Fraction(35, 100)
LIGHT_BELOW: Final = Fraction(80, 100)
HEAVY_ABOVE: Final = Fraction(120, 100)
PROTEIN_SHORT_BELOW: Final = Fraction(90, 100)
# K-C5 : le skyr, 10 g de protéines pour 100 g, proposé par pas de 25 g.
COMPLEMENT_FOOD: Final = "skyr"
COMPLEMENT_PROTEIN_PER_GRAM: Final = Fraction(10, 100)
COMPLEMENT_STEP_G: Final = 25

_WHOLE: Final = Decimal(1)
_TENTH: Final = Decimal("0.1")


@dataclass(frozen=True, slots=True)
class DailyTargets:
    kcal: Decimal
    protein_g: Decimal


@dataclass(frozen=True, slots=True)
class Member:
    person_id: UUID
    # L'ordre du foyer : départage les grammes et fait tourner les barquettes de reste.
    rank: int
    daily_targets: DailyTargets | None


@dataclass(frozen=True, slots=True)
class Nutrients:
    kcal: Decimal
    protein_g: Decimal
    fiber_g: Decimal
    carb_g: Decimal
    fat_g: Decimal


@dataclass(frozen=True, slots=True)
class CookedRecipe:
    recipe_id: UUID
    containers: int
    estimated_g: Decimal
    weighed_g: int | None = None
    # Les valeurs de la recette entière ; la cuisson change le poids, pas elles.
    totals: Nutrients | None = None
    # « 3 pour moi, 1 pour Léa » : prime sur le partage égal.
    split: Mapping[UUID, int] | None = None

    def weigh(self, grams: int) -> "CookedRecipe":
        return replace(self, weighed_g=grams)


@dataclass(frozen=True, slots=True)
class IngredientWeight:
    # Inconnu : la quantité est écrite, mais pas son poids (« 2 boîtes » sans le poids d'une boîte).
    grams: Decimal | None
    # Ce que la cuisson fait du poids (le riz prend de l'eau, la viande en perd) ; inconnu : rien.
    cooking_yield: Decimal | None


@dataclass(frozen=True, slots=True)
class Container:
    for_person_id: UUID
    grams: int
    values: Nutrients | None


@dataclass(frozen=True, slots=True)
class Diagnosis:
    kind: Literal["light", "heavy"]
    proposed_count: int


@dataclass(frozen=True, slots=True)
class Complement:
    food: str
    grams: int


@dataclass(frozen=True, slots=True)
class Share:
    person_id: UUID
    grams: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class RecipeView:
    """Ce qu'une personne voit d'une recette : les parts de tous, ses seuls diagnostic et complément."""

    recipe_id: UUID
    weighed: bool
    values_unknown: bool
    by_goals: bool
    shares: tuple[Share, ...]
    diagnosis: Diagnosis | None
    complement: Complement | None


@dataclass(frozen=True, slots=True)
class RecipeDressing:
    recipe_id: UUID
    # Par rang du membre, puis barquette par barquette.
    containers: tuple[Container, ...]
    weighed: bool
    values_unknown: bool
    # Les poids suivent le repas visé d'au moins une personne ; faux : ils sont égaux.
    by_goals: bool
    diagnoses: Mapping[UUID, Diagnosis] = field(default_factory=dict)
    complements: Mapping[UUID, Complement] = field(default_factory=dict)

    def view_for(self, person_id: UUID) -> RecipeView:
        shares: dict[UUID, list[int]] = {}
        for container in self.containers:
            shares.setdefault(container.for_person_id, []).append(container.grams)
        return RecipeView(
            self.recipe_id,
            self.weighed,
            self.values_unknown,
            self.by_goals,
            tuple(Share(person, tuple(grams)) for person, grams in shares.items()),
            self.diagnoses.get(person_id),
            self.complements.get(person_id),
        )


@dataclass(frozen=True, slots=True)
class Dressing:
    recipes: tuple[RecipeDressing, ...]

    def for_member(self, person_id: UUID) -> tuple[RecipeView, ...]:
        return tuple(recipe.view_for(person_id) for recipe in self.recipes)


def estimate_weight(ingredients: Iterable[IngredientWeight]) -> Decimal | None:
    """Le poids du plat cuit tant qu'on ne l'a pas pesé : chaque ingrédient corrigé de sa cuisson. Un seul
    ingrédient sans poids et ce n'est plus le plat : rien, la balance le dira."""
    total = Decimal(0)
    for ingredient in ingredients:
        if ingredient.grams is None:
            return None
        total += ingredient.grams * (ingredient.cooking_yield or 1)
    return total


def needs_confirmation(weighed_g: int, *, estimated_g: Decimal | None, containers: int) -> bool:
    """Moins de la moitié ou plus du double de l'estimation : « 1 180 g, sans le récipient ? ». Un plat qu'on
    n'a pas pu estimer se mesure à ses barquettes : chacune doit peser ce qu'une part pèse d'habitude."""
    if estimated_g is None:
        return GRAMS_PER_SERVING.excludes(Decimal(weighed_g) / containers)
    return weighed_g * 2 < estimated_g or weighed_g > estimated_g * 2


def dress(recipes: Sequence[CookedRecipe], members: Sequence[Member]) -> Dressing:
    ordered = sorted(members, key=lambda member: member.rank)
    _validate(recipes, ordered)
    targets = _meal_targets(ordered)
    dressed = []
    rotation = 0
    for recipe in recipes:
        # Le partage égal : celui de la recette sans partage choisi, celui que refait « Oui » à un diagnostic.
        equal_shares = partial(_equal_counts, people=len(ordered), rotation=rotation)
        if recipe.split is None:
            counts = equal_shares(recipe.containers)
            rotation += recipe.containers % len(ordered)
        else:
            counts = [recipe.split.get(member.person_id, 0) for member in ordered]
        dressed.append(_dress_recipe(recipe, ordered, counts, targets, equal_shares))
    return Dressing(tuple(dressed))


def _validate(recipes: Sequence[CookedRecipe], members: Sequence[Member]) -> None:
    if not members:
        raise ValueError("un dressage sans personne")
    if len({member.rank for member in members}) != len(members):
        raise ValueError("deux membres au même rang")
    if len({member.person_id for member in members}) != len(members):
        raise ValueError("un membre en double")
    if any(
        member.daily_targets and (member.daily_targets.kcal <= 0 or member.daily_targets.protein_g < 0)
        for member in members
    ):
        raise ValueError("des objectifs hors domaine")
    if len({recipe.recipe_id for recipe in recipes}) != len(recipes):
        raise ValueError("une recette en double")
    people = {member.person_id for member in members}
    for recipe in recipes:
        if recipe.containers < 1 or recipe.estimated_g <= 0 or _total_grams(recipe) < 1:
            raise ValueError("une recette sans barquette ou sans poids")
        if recipe.totals and min(_columns(recipe.totals)) < 0:
            raise ValueError("une valeur négative")
        if recipe.split is not None and (
            not recipe.split.keys() <= people
            or min(recipe.split.values(), default=0) < 0
            or sum(recipe.split.values()) != recipe.containers
        ):
            raise ValueError("un partage qui ne fait pas les barquettes")


def _columns(nutrients: Nutrients) -> tuple[Decimal, ...]:
    return (nutrients.kcal, nutrients.protein_g, nutrients.fiber_g, nutrients.carb_g, nutrients.fat_g)


def _meal_targets(members: Sequence[Member]) -> list[Fraction | None]:
    """Le repas visé de chacun ; sans objectifs, la moyenne des autres ; chez personne : `None`."""
    known = [MEAL_SHARE * Fraction(member.daily_targets.kcal) for member in members if member.daily_targets]
    if not known:
        return [None] * len(members)
    mean = sum(known, Fraction(0)) / len(known)
    return [
        MEAL_SHARE * Fraction(member.daily_targets.kcal) if member.daily_targets else mean
        for member in members
    ]


def _equal_counts(containers: int, people: int, rotation: int) -> list[int]:
    """À parts égales ; les barquettes de reste vont au suivant, d'une recette à l'autre."""
    counts = [containers // people] * people
    for step in range(containers % people):
        counts[(rotation + step) % people] += 1
    return counts


def _total_grams(recipe: CookedRecipe) -> int:
    if recipe.weighed_g is not None:
        return recipe.weighed_g
    return int(recipe.estimated_g.quantize(_WHOLE, ROUND_HALF_UP))


def _dress_recipe(
    recipe: CookedRecipe,
    members: Sequence[Member],
    counts: Sequence[int],
    targets: Sequence[Fraction | None],
    equal_shares: Callable[[int], list[int]],
) -> RecipeDressing:
    weights = [Fraction(1) if recipe.totals is None or target is None else target for target in targets]
    owners = [member for member, count in zip(members, counts, strict=True) for _ in range(count)]
    owner_weights = [weight for weight, count in zip(weights, counts, strict=True) for _ in range(count)]
    total = _total_grams(recipe)
    grams = _apportion(total, owner_weights)
    values = [None] * len(grams) if recipe.totals is None else _container_values(recipe.totals, grams)
    containers = tuple(
        Container(owner.person_id, container_grams, value)
        for owner, container_grams, value in zip(owners, grams, values, strict=True)
    )
    if recipe.totals is None:
        return RecipeDressing(
            recipe.recipe_id, containers, recipe.weighed_g is not None, values_unknown=True, by_goals=False
        )

    # Le diagnostic et le complément se jugent sur la part exacte, avant l'arrondi au gramme.
    weight_sum = sum(owner_weights, Fraction(0))
    diagnosis = _diagnosis(recipe.containers, Fraction(recipe.totals.kcal), weights, counts, equal_shares)
    diagnoses: dict[UUID, Diagnosis] = {}
    complements: dict[UUID, Complement] = {}
    for member, count, weight in zip(members, counts, weights, strict=True):
        if not count or member.daily_targets is None:
            continue
        if diagnosis is not None:
            diagnoses[member.person_id] = diagnosis
        protein = Fraction(recipe.totals.protein_g) * weight / weight_sum
        protein_target = MEAL_SHARE * Fraction(member.daily_targets.protein_g)
        if protein < PROTEIN_SHORT_BELOW * protein_target:
            steps = math.ceil((protein_target - protein) / COMPLEMENT_PROTEIN_PER_GRAM / COMPLEMENT_STEP_G)
            complements[member.person_id] = Complement(COMPLEMENT_FOOD, steps * COMPLEMENT_STEP_G)
    return RecipeDressing(
        recipe.recipe_id,
        containers,
        recipe.weighed_g is not None,
        values_unknown=False,
        by_goals=any(target is not None for target in targets),
        diagnoses=diagnoses,
        complements=complements,
    )


def _diagnosis(
    containers: int,
    kcal: Fraction,
    weights: Sequence[Fraction],
    counts: Sequence[int],
    equal_shares: Callable[[int], list[int]],
) -> Diagnosis | None:
    """Léger ou copieux : une barquette rapportée au repas visé de son mangeur, la même part pour tous puisque
    le plat se partage à leur prorata. Le nombre proposé ne passe jamais de l'autre côté : « Oui » ramènerait
    aussitôt le diagnostic contraire."""
    fill = _fill(kcal, weights, counts)
    if fill < LIGHT_BELOW and containers > 1:
        proposal = Diagnosis("light", containers - 1)
    elif fill > HEAVY_ABOVE:
        proposal = Diagnosis("heavy", containers + 1)
    else:
        return None
    proposed_fill = _fill(kcal, weights, equal_shares(proposal.proposed_count))
    flips = proposed_fill > HEAVY_ABOVE if proposal.kind == "light" else proposed_fill < LIGHT_BELOW
    return None if flips else proposal


def _fill(kcal: Fraction, weights: Sequence[Fraction], counts: Sequence[int]) -> Fraction:
    """L'énergie d'une barquette sur le repas visé de son mangeur."""
    return kcal / sum((weight * count for weight, count in zip(weights, counts, strict=True)), Fraction(0))


def _container_values(totals: Nutrients, grams: Sequence[int]) -> list[Nutrients]:
    """Chaque barquette porte la part des valeurs totales de son poids ; la somme refait les totaux."""
    columns = [
        _apportion_quantity(value, step, grams)
        for value, step in zip(_columns(totals), (_WHOLE, _TENTH, _TENTH, _TENTH, _TENTH), strict=True)
    ]
    return [Nutrients(*row) for row in zip(*columns, strict=True)]


def _apportion_quantity(value: Decimal, step: Decimal, grams: Sequence[int]) -> list[Decimal]:
    """La valeur arrondie une seule fois au pas `step`, puis répartie au poids de chaque barquette."""
    units = int((value / step).quantize(_WHOLE, ROUND_HALF_UP))
    return [share * step for share in _apportion(units, [Fraction(weight) for weight in grams])]


def _apportion(total: int, weights: Sequence[Fraction]) -> list[int]:
    """`total` en entiers au prorata de `weights`, au plus grand reste ; à égalité, le premier d'abord."""
    weight_sum = sum(weights, Fraction(0))
    exact = [total * weight / weight_sum for weight in weights]
    shares = [math.floor(value) for value in exact]
    by_remainder = sorted(range(len(exact)), key=lambda index: (shares[index] - exact[index], index))
    for index in by_remainder[: total - sum(shares)]:
        shares[index] += 1
    return shares
