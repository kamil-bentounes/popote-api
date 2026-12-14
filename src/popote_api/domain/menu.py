"""Le classement des menus d'une session (spec Cuisiner § 6.2) : pur, déterministe, sans base ni horloge.

Une recette qu'on ne peut pas proposer est écartée d'office. Les autres sont notées seules ; les 40 meilleures
entrent dans un faisceau qui assemble les menus recette par recette et garde, à chaque taille, les 200
meilleurs. Un menu se note comme un tout : un aliment du placard ou un ingrédient principal n'y compte qu'une
fois. Ses parts se répartissent ensuite au plus égal : leur somme fait la cible ou, si aucun menu ne la fait,
le plus grand total qu'un menu atteint. À note égale, les plus petits `recipe_id` passent devant.

Un foyer végétarien ne se voit jamais proposer une recette où la base a trouvé de la viande ou du poisson ;
« plus protéiné » ne compte pas contre une part qui dépasse l'objectif de protéines, et vise sans objectif une
part riche en protéines (le filtre « Protéiné » du catalogue, § 7.1).

Les filtres de la personne écartent une recette (type de plat, aliment, temps), sauf l'appareil voulu, qui
porte sur le menu entier : au moins un de ses plats s'en sert. Le faisceau garde alors à part les meilleurs
menus qui ne s'en servent pas encore, pour qu'ils puissent l'ajouter sans céder leur place à ceux qui s'en
servent déjà.

« J'en propose » (§ 6.3) part des recettes que la personne a retenues, et « Changer » (§ 6.2) du reste du
menu : ces recettes-là restent telles quelles, même si un filtre les écarterait d'une proposition, et comptent
dans la note de ce qu'on leur ajoute.
"""

import heapq
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Final
from uuid import UUID

from popote_api.domain.allergens import Allergen, Ingredient, Safe, verify
from popote_api.domain.dish_type import DishType
from popote_api.domain.tastes import Tastes

SERVING_SIZES: Final = (1, 2, 3, 4, 6, 8, 10, 12)
MAX_BATCHES: Final = 3
SHORTLIST: Final = 40
BEAM_WIDTH: Final = 200
MENU_COUNT: Final = 10
MAX_RECIPES: Final = 8  # ce qu'une session retient au plus
MAX_SERVINGS: Final = 20  # les parts d'une recette retenue, au plus
RECENT: Final = timedelta(weeks=3)
FRESH_DAYS: Final = 4
EXPIRY_SCALE_DAYS: Final = 7  # un aliment qui périme dans 7 jours compte 1,5 ; aujourd'hui, 2 ; sans date, 1
SCORE_DIGITS: Final = 9  # deux notes égales au calcul près restent égales : l'identifiant les départage
PROTEIN_RICH_GRAMS: Final = 30.0  # par part, comme le filtre « Protéiné » du catalogue


@dataclass(frozen=True, slots=True)
class MenuWeights:
    pantry: float  # par aliment du placard, selon sa date
    goals: float  # proximité moyenne des objectifs d'un repas, de 0 à 1
    time: float  # par heure de gestes de chaque cuisinier
    variety: float  # par ingrédient principal en double et par recette des trois dernières semaines
    liked: float  # par recette « On aime »
    freezable: float  # part des recettes qui se congèlent, au-delà de quatre jours de repas


MENU_WEIGHTS: Final = MenuWeights(pantry=1.0, goals=2.0, time=1.0, variety=1.5, liked=1.0, freezable=1.0)


@dataclass(frozen=True, slots=True)
class StockFood:
    food_id: UUID
    expires_on: date | None


@dataclass(frozen=True, slots=True)
class Candidate:
    recipe_id: UUID
    dish_type: DishType
    servings: int | None  # les parts que la recette fait
    never_again: bool
    plannable: bool
    appliances: frozenset[str]
    ingredients: tuple[Ingredient, ...]
    main_food: UUID | None
    stock: tuple[StockFood, ...]  # les aliments du placard qu'elle utilise
    minutes: int  # la somme de ses gestes
    ready_minutes: int  # en tout, du premier geste à la fin de la dernière étape, cuisinée seule
    protein_grams: float | None  # par part
    energy_kcal: float | None  # par part
    liked: bool
    last_cooked: date | None
    freezable: bool | None  # nul : on ne sait pas, ce qui ne vaut jamais oui
    flesh: bool  # de la viande ou du poisson dans son titre ou ses lignes, cherché pour un foyer végétarien


@dataclass(frozen=True, slots=True)
class MenuFilters:
    """Ce que la personne a demandé : « Pas de soupe », « sans épinards », « plutôt au four », « en moins
    d'une demi-heure »."""

    excluded_dish_types: frozenset[DishType] = frozenset()
    excluded_foods: frozenset[UUID] = frozenset()
    wanted_appliance: str | None = None  # au moins un plat du menu s'en sert
    max_minutes: int | None = None  # chaque recette proposée est prête dans ce temps, en tout


@dataclass(frozen=True, slots=True)
class MenuContext:
    today: date
    cooks: int  # les cuisiniers de la dernière session
    daily_servings: int
    protein_target: float | None  # par repas, moyenne des membres
    energy_target: float | None
    allergies: frozenset[Allergen] | None  # nul : rien n'est connu, aucun filtre (D7)
    appliances: frozenset[str] | None  # nul : aucune session rangée, aucun filtre (A18)
    filters: MenuFilters
    tastes: Tastes


@dataclass(frozen=True, slots=True)
class WithStock:
    food_id: UUID


@dataclass(frozen=True, slots=True)
class Protein:
    grams: int


@dataclass(frozen=True, slots=True)
class NeverTried:
    minutes: int  # la part de chaque cuisinier


@dataclass(frozen=True, slots=True)
class Liked:
    pass


@dataclass(frozen=True, slots=True)
class Quick:
    minutes: int


@dataclass(frozen=True, slots=True)
class FreezesWell:
    pass


type Reason = WithStock | Protein | NeverTried | Liked | Quick | FreezesWell


@dataclass(frozen=True, slots=True)
class MenuLine:
    recipe_id: UUID
    servings: int


@dataclass(frozen=True, slots=True)
class MenuRecipe:
    recipe_id: UUID
    servings: int
    reason: Reason


@dataclass(frozen=True, slots=True)
class Menu:
    recipes: tuple[MenuRecipe, ...]  # rangées par `recipe_id`
    servings: int
    all_freeze: bool


@dataclass(frozen=True, slots=True)
class _Recipe:
    candidate: Candidate
    pantry: tuple[tuple[int, float], ...]  # (aliment du placard, son poids selon sa date)
    foods: frozenset[int]  # les aliments de `pantry`
    main_food: int | None
    own_score: float  # ce qui ne dépend que d'elle : temps, « On aime », trois semaines
    goals: float
    freezable: bool
    wished: bool  # elle se sert de l'appareil voulu, ou aucun ne l'est
    largest: int  # les parts qu'elle fait au plus : trois fois les siennes
    sizes: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _Draft:
    """Un menu en cours d'assemblage. Les recettes sont rangées par `recipe_id` : à note égale, comparer
    les indices revient à comparer les identifiants. `members` ne tient que celles que le classement ajoute ;
    `count` compte aussi celles qui étaient déjà choisies."""

    members: tuple[int, ...]
    count: int
    foods: frozenset[int]
    main_foods: frozenset[int]
    pantry: float
    duplicates: int
    own_score: float
    goals: float
    frozen: int
    wished: bool
    score: float


_EMPTY: Final = _Draft((), 0, frozenset(), frozenset(), 0.0, 0, 0.0, 0.0, 0, False, 0.0)


def rank_menus(
    candidates: Iterable[Candidate], context: MenuContext, target: int, kept: Sequence[MenuLine] = ()
) -> list[Menu]:
    """Les dix meilleurs menus de `target` parts au plus, du meilleur au moins bon. Avec `kept`, chacun garde
    ces recettes et leurs parts, et les complète comme un menu des parts qui manquent, d'une recette au moins
    et sans passer huit en tout ; aucun s'il ne manque rien ou si l'une d'elles ne peut plus être au menu."""
    _check_counts(context, target)
    recipes = _eligible(candidates, context)
    held = _held(kept, recipes)
    if held is None:
        return []
    remaining = target - sum(servings for _, servings in held)
    fewest, most = (1, 1) if remaining < 4 else (1 if held else 2, 8 if remaining > 30 else 5)
    most = min(most, MAX_RECIPES - len(held))
    if remaining < 1 or most < 1:
        return []
    beyond_fresh = target > FRESH_DAYS * context.daily_servings
    seed = _seed(recipe for recipe, _ in held)
    kept_ids = {line.recipe_id for line in kept}
    offered = _offered(recipes, context, lambda recipe: recipe.candidate.recipe_id not in kept_ids)
    singles = _best_of_each_lane(
        SHORTLIST,
        ((-score, index) for score, index in _extensions(seed, offered, beyond_fresh)),
        lambda option: offered[option[1]].wished,
    )
    shortlist = [offered[index] for index in sorted(index for _, index in singles)]
    level = [seed]
    finished: list[_Draft] = []
    for size in range(1, most + 1):
        options = (
            (-score, draft.members, index, draft)
            for draft in level
            for score, index in _extensions(draft, shortlist, beyond_fresh)
        )
        survivors = _best_of_each_lane(
            BEAM_WIDTH, options, lambda option: option[3].wished or shortlist[option[2]].wished
        )
        level = [_grow(draft, index, shortlist[index], -negative) for negative, _, index, draft in survivors]
        if size >= fewest:
            finished += (draft for draft in level if draft.wished)
    reached = [(draft, _reachable(draft, shortlist, remaining)) for draft in finished]
    total = max((totals.bit_length() - 1 for _, totals in reached), default=0)
    if total < 1:
        return []
    best = heapq.nsmallest(MENU_COUNT, (draft for draft, totals in reached if totals >> total & 1), key=_rank)
    menus = []
    for draft in best:
        added = [shortlist[index] for index in draft.members]
        shares = _share(total, [recipe.sizes for recipe in added])
        menus.append(_menu([*held, *zip(added, shares, strict=True)], context))
    return menus


def change_recipe(
    candidates: Iterable[Candidate], context: MenuContext, target: int, menu: Sequence[MenuLine], card: UUID
) -> Menu | None:
    """« Changer » : `menu` où `card` cède sa place, aux mêmes parts, à la recette qui la suit dans le
    classement des recettes hors du reste du menu, chacune notée avec ce reste. Une carte sortie du classement
    la cède à la première ; rien au bout du classement, ni si le reste ne peut plus être au menu."""
    _check_counts(context, target)
    servings = next((line.servings for line in menu if line.recipe_id == card), None)
    if servings is None:
        msg = f"card {card} n'est pas au menu"
        raise ValueError(msg)
    recipes = _eligible(candidates, context)
    held = _held([line for line in menu if line.recipe_id != card], recipes)
    if held is None:
        return None
    rest = {recipe.candidate.recipe_id for recipe, _ in held}
    rest_wished = any(recipe.wished for recipe, _ in held)
    pool = _offered(
        recipes,
        context,
        lambda recipe: (
            recipe.candidate.recipe_id not in rest
            and servings <= recipe.largest
            and (rest_wished or recipe.wished)
        ),
    )
    beyond_fresh = target > FRESH_DAYS * context.daily_servings
    scores = _extensions(_seed(recipe for recipe, _ in held), pool, beyond_fresh)
    ranked = [pool[index] for _, index in sorted(scores, key=lambda option: (-option[0], option[1]))]
    order = [recipe.candidate.recipe_id for recipe in ranked]
    following = order.index(card) + 1 if card in order else 0
    if following == len(ranked):
        return None
    return _menu([*held, (ranked[following], servings)], context)


def resize_recipe(
    candidates: Iterable[Candidate], context: MenuContext, menu: Sequence[MenuLine], card: UUID, servings: int
) -> Menu | None:
    """« Moins » et « plus » : `menu` où `card` fait `servings` parts, ou s'en va à 0 ; le reste ne bouge
    pas. Les filtres d'une proposition ne s'appliquent pas à un menu déjà montré ; rien si l'une de ses
    recettes ne peut plus être au menu. La dernière carte ne s'en va pas : un menu a au moins une recette."""
    if not 0 <= servings <= MAX_SERVINGS:
        msg = f"servings vaut de 0 à {MAX_SERVINGS}, pas {servings}"
        raise ValueError(msg)
    if all(line.recipe_id != card for line in menu):
        msg = f"card {card} n'est pas au menu"
        raise ValueError(msg)
    if servings == 0 and len(menu) == 1:
        msg = "la dernière carte du menu ne s'en va pas"
        raise ValueError(msg)
    resized = [
        MenuLine(line.recipe_id, servings) if line.recipe_id == card else line
        for line in menu
        if line.recipe_id != card or servings > 0
    ]
    held = _held(resized, _eligible(candidates, context))
    return None if held is None else _menu(held, context)


def _check_counts(context: MenuContext, target: int) -> None:
    for name, value in (
        ("target", target),
        ("cooks", context.cooks),
        ("daily_servings", context.daily_servings),
    ):
        if value < 1:
            raise ValueError(f"{name} vaut au moins 1, pas {value}")


def _eligible(candidates: Iterable[Candidate], context: MenuContext) -> dict[UUID, _Recipe]:
    """Les recettes qui peuvent être au menu, prêtes à noter : avec des parts, sans « Plus jamais ». Une
    recette non planifiable y reste si la personne l'a choisie ; seule une proposition l'écarte (`_offered`),
    comme ses filtres, qui ne s'appliquent pas encore."""
    recipes = {}
    for candidate in candidates:
        servings = candidate.servings
        if servings is not None and servings >= 1 and not candidate.never_again:
            recipes[candidate.recipe_id] = _prepare(candidate, servings, context)
    return recipes


def _offered(
    recipes: dict[UUID, _Recipe], context: MenuContext, keep: Callable[[_Recipe], bool]
) -> list[_Recipe]:
    """Celles que `keep` garde et qu'une proposition peut ajouter, rangées par `recipe_id` : planifiables,
    aucun appareil ne manque, aucun filtre de la personne ne les exclut, aucun allergène connu n'est à
    craindre, et ni viande ni poisson pour un foyer végétarien."""
    return sorted(
        (recipe for recipe in recipes.values() if keep(recipe) and _allowed(recipe.candidate, context)),
        key=lambda recipe: recipe.candidate.recipe_id,
    )


def _allowed(candidate: Candidate, context: MenuContext) -> bool:
    if not candidate.plannable:
        return False
    if context.appliances is not None and not candidate.appliances <= context.appliances:
        return False
    if context.tastes.vegetarian and candidate.flesh:
        return False
    filters = context.filters
    if filters.max_minutes is not None and candidate.ready_minutes > filters.max_minutes:
        return False
    if candidate.dish_type in filters.excluded_dish_types or any(
        ingredient.food_id in filters.excluded_foods for ingredient in candidate.ingredients
    ):
        return False
    return context.allergies is None or isinstance(verify(candidate.ingredients, context.allergies), Safe)


def _held(lines: Iterable[MenuLine], recipes: dict[UUID, _Recipe]) -> list[tuple[_Recipe, int]] | None:
    """Les recettes déjà choisies avec leurs parts, ou rien si l'une d'elles ne peut plus être au menu."""
    held = []
    for line in lines:
        recipe = recipes.get(line.recipe_id)
        if recipe is None:
            return None
        held.append((recipe, line.servings))
    return held


def _prepare(candidate: Candidate, servings: int, context: MenuContext) -> _Recipe:
    recent = (
        candidate.last_cooked is not None
        and candidate.last_cooked > context.today - RECENT
        and not candidate.liked
    )
    own_score = (
        MENU_WEIGHTS.liked * candidate.liked
        - MENU_WEIGHTS.variety * recent
        - MENU_WEIGHTS.time * candidate.minutes / (60 * context.cooks)
    )
    pantry = tuple((food.food_id.int, _pantry_weight(food, context.today)) for food in candidate.stock)
    largest = MAX_BATCHES * servings
    wanted = context.filters.wanted_appliance
    return _Recipe(
        candidate=candidate,
        pantry=pantry,
        foods=frozenset(food for food, _ in pantry),
        main_food=None if candidate.main_food is None else candidate.main_food.int,
        own_score=own_score,
        goals=_goals(candidate, context),
        freezable=candidate.freezable is True,
        wished=wanted is None or wanted in candidate.appliances,
        largest=largest,
        sizes=tuple(size for size in SERVING_SIZES if size <= largest),
    )


def _pantry_weight(food: StockFood, today: date) -> float:
    if food.expires_on is None:
        return 1.0
    days = max((food.expires_on - today).days, 0)
    return 1 + EXPIRY_SCALE_DAYS / (EXPIRY_SCALE_DAYS + days)


def _goals(candidate: Candidate, context: MenuContext) -> float:
    """La proximité moyenne d'une part aux objectifs connus d'un repas."""
    known = [
        closeness
        for closeness in (
            _closeness(candidate.protein_grams, _protein_goal(context), floor=context.tastes.more_protein),
            _closeness(candidate.energy_kcal, context.energy_target, floor=False),
        )
        if closeness is not None
    ]
    return sum(known) / len(known) if known else 0.0


def _closeness(value: float | None, goal: float | None, *, floor: bool) -> float | None:
    """1 pile sur l'objectif, 0 à zéro ou au double ; un plancher ne compte pas ce qui le dépasse. Nul sans
    valeur ou sans objectif."""
    if value is None or not goal:
        return None
    gap = max(goal - value, 0.0) if floor else abs(value - goal)
    return max(0.0, 1 - gap / goal)


def _protein_goal(context: MenuContext) -> float | None:
    if context.protein_target is None and context.tastes.more_protein:
        return PROTEIN_RICH_GRAMS
    return context.protein_target


def _seed(recipes: Iterable[_Recipe]) -> _Draft:
    """Le menu des recettes déjà choisies, à compléter. Sa note ne sert pas : `_extensions` note le tout."""
    draft = _EMPTY
    for recipe in recipes:
        draft = _grow(draft, None, recipe, 0.0)
    return draft


def _grow(draft: _Draft, index: int | None, recipe: _Recipe, score: float) -> _Draft:
    """Le menu `draft` complété de `recipe`, dont la note `score` est déjà calculée ; `index` est sa place
    parmi les recettes que le classement ajoute, nul pour une recette déjà choisie."""
    return _Draft(
        members=draft.members if index is None else (*draft.members, index),
        count=draft.count + 1,
        foods=draft.foods | recipe.foods,
        main_foods=draft.main_foods if recipe.main_food is None else draft.main_foods | {recipe.main_food},
        pantry=draft.pantry + _pantry_gain(draft.foods, recipe),
        duplicates=draft.duplicates + (recipe.main_food in draft.main_foods),
        own_score=draft.own_score + recipe.own_score,
        goals=draft.goals + recipe.goals,
        frozen=draft.frozen + recipe.freezable,
        wished=draft.wished or recipe.wished,
        score=score,
    )


def _extensions(draft: _Draft, recipes: list[_Recipe], beyond_fresh: bool) -> Iterator[tuple[float, int]]:
    """La note du menu `draft` complété de chaque recette rangée après sa dernière, notée comme un tout, et
    l'indice de cette recette. Le plus chaud du classement : ce qui ne tient qu'au menu se lit une fois."""
    count = draft.count + 1
    own_score, pantry, foods, goals = draft.own_score, draft.pantry, draft.foods, draft.goals
    duplicates, main_foods, frozen = draft.duplicates, draft.main_foods, draft.frozen
    for index in range(draft.members[-1] + 1 if draft.members else 0, len(recipes)):
        recipe = recipes[index]
        score = (
            own_score
            + recipe.own_score
            + MENU_WEIGHTS.pantry * (pantry + _pantry_gain(foods, recipe))
            + MENU_WEIGHTS.goals * (goals + recipe.goals) / count
            - MENU_WEIGHTS.variety * (duplicates + (recipe.main_food in main_foods))
            + (MENU_WEIGHTS.freezable * (frozen + recipe.freezable) / count if beyond_fresh else 0.0)
        )
        yield round(score, SCORE_DIGITS), index


def _best_of_each_lane[Option: tuple[Any, ...]](
    count: int, options: Iterable[Option], wished: Callable[[Option], bool]
) -> list[Option]:
    """Les `count` meilleures options qui se servent de l'appareil voulu, et les `count` meilleures des
    autres. Sans appareil voulu, toutes s'en servent : c'est un seul classement."""
    lanes: tuple[list[Option], list[Option]] = ([], [])
    for option in options:
        lanes[wished(option)].append(option)
    return heapq.nsmallest(count, lanes[True]) + heapq.nsmallest(count, lanes[False])


def _pantry_gain(foods: frozenset[int], recipe: _Recipe) -> float:
    """Le poids des aliments du placard que `recipe` ajoute à un menu qui a déjà `foods`."""
    gain = 0.0
    for food, weight in recipe.pantry:
        if food not in foods:
            gain += weight
    return gain


def _rank(draft: _Draft) -> tuple[float, tuple[int, ...]]:
    return -draft.score, draft.members


def _reachable(draft: _Draft, recipes: list[_Recipe], target: int) -> int:
    """Les totaux de parts que le menu peut faire sans passer la cible : le bit n dit si n se fait."""
    totals = 1
    for index in draft.members:
        grown = 0
        for size in recipes[index].sizes:
            grown |= totals << size
        totals = grown & ((2 << target) - 1)
    return totals


def _menu(lines: Iterable[tuple[_Recipe, int]], context: MenuContext) -> Menu:
    ordered = sorted(lines, key=lambda line: line[0].candidate.recipe_id)
    return Menu(
        recipes=tuple(
            MenuRecipe(recipe.candidate.recipe_id, servings, _reason(recipe.candidate, context))
            for recipe, servings in ordered
        ),
        servings=sum(servings for _, servings in ordered),
        all_freeze=all(recipe.freezable for recipe, _ in ordered),
    )


def _share(total: int, sizes: list[tuple[int, ...]]) -> tuple[int, ...]:
    """Les parts de chaque recette, de somme `total` et au plus égales (somme des carrés la plus petite) ;
    à égalité, la recette au plus petit identifiant en prend le plus."""
    best: dict[int, tuple[int, tuple[int, ...]]] = {0: (0, ())}
    for allowed in sizes:
        following: dict[int, tuple[int, tuple[int, ...]]] = {}
        for reached, (squares, shares) in best.items():
            for size in allowed:
                if reached + size > total:
                    break
                option = (squares + size * size, (*shares, size))
                current = following.get(reached + size)
                if current is None or _fairer(option, current):
                    following[reached + size] = option
        best = following
    return best[total][1]


def _fairer(option: tuple[int, tuple[int, ...]], current: tuple[int, tuple[int, ...]]) -> bool:
    """Moins de carrés ; à égalité, plus de parts aux premières recettes."""
    return (option[0], current[1]) < (current[0], option[1])


def _reason(candidate: Candidate, context: MenuContext) -> Reason:
    if candidate.stock:
        first = min(candidate.stock, key=lambda food: (food.expires_on or date.max, food.food_id))
        return WithStock(first.food_id)
    if candidate.liked:
        return Liked()
    if candidate.last_cooked is None:
        return NeverTried(math.ceil(candidate.minutes / context.cooks))
    goal = _protein_goal(context)
    if goal is not None and candidate.protein_grams is not None and candidate.protein_grams >= goal:
        return Protein(round(candidate.protein_grams))
    if candidate.freezable:
        return FreezesWell()
    return Quick(candidate.ready_minutes)
