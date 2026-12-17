"""L'oracle de la liste de courses du foyer (spec Cuisiner § 9.1 à § 9.3, § 9.5, § 12.4).

Écrit depuis la spec, sans SQL et sans rien importer de `popote_api` : la liste vit dans la base
(`private.cuisiner_liste`) et cet oracle ne sert qu'à la juger. Les quantités sont des `Fraction` dans les
unités de la liste (`g`, `cl`, `piece`, ou un contenant sans poids connu comme `boîte`) ; une pièce se compare
à des grammes seulement quand son poids est connu, un contenant seulement à lui-même.
"""

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction

MEASURE_STEPS = {"g": 50, "cl": 10, "piece": 1}
CONTAINERS = frozenset({"pot", "boîte", "conserve", "sachet", "paquet", "bouteille", "bocal"})
STEPS = MEASURE_STEPS | dict.fromkeys(CONTAINERS, 1)
SETTLED_WITHOUT_PANTRY = {"have", "kept"}


@dataclass(frozen=True)
class Need:
    session: str
    rank: int
    food: str
    amount: Fraction
    unit: str


@dataclass(frozen=True)
class PantryItem:
    food: str
    amount: Fraction | None
    unit: str | None


@dataclass(frozen=True)
class Line:
    to_buy: dict[str, Fraction]
    at_home: dict[str, Fraction]
    at_home_unknown: bool
    covered: frozenset[str]
    sessions: frozenset[str]
    state: str


def _dimension(unit: str, piece_grams: Fraction | None) -> str:
    if unit == "piece":
        return "mass" if piece_grams else "piece"
    if unit in CONTAINERS:
        return unit
    return {"g": "mass", "cl": "volume"}[unit]


def _convert(amount: Fraction, unit: str, to_unit: str, piece_grams: Fraction | None) -> Fraction:
    if unit == to_unit:
        return amount
    assert piece_grams is not None
    return amount * piece_grams if unit == "piece" else amount / piece_grams


def _validate(needs: list[Need], extras: Iterable[PantryItem]) -> None:
    if any(need.amount <= 0 or need.unit not in STEPS or need.rank < 0 for need in needs):
        raise ValueError("besoin hors domaine")
    if any(
        (extra.amount, extra.unit) != (None, None)
        and (extra.amount is None or extra.amount <= 0 or extra.unit not in STEPS)
        for extra in extras
    ):
        raise ValueError("ligne détachée hors domaine")
    ranks = {(need.session, need.rank) for need in needs}
    if len(ranks) != len({session for session, _ in ranks}) or len(ranks) != len({rank for _, rank in ranks}):
        raise ValueError("une session a un seul rang, un rang une seule session")


def shopping_list(
    needs: list[Need],
    pantry: list[PantryItem],
    piece_grams: dict[str, Fraction] | None = None,
    overrides: dict[tuple[str, str], str] | None = None,
    extras: Iterable[PantryItem] = (),
    taken: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Line]:
    """Une ligne par aliment demandé par une session, ajouté à la main ou coché."""
    extras, overrides, weights = list(extras), overrides or {}, piece_grams or {}
    _validate(needs, extras)
    wanted = [need for need in needs if overrides.get((need.session, need.food)) != "without"]
    foods = {need.food for need in wanted} | {extra.food for extra in extras} | set(taken)
    return {
        food: _line(
            [need for need in wanted if need.food == food],
            [item for item in pantry if item.food == food],
            weights.get(food),
            {
                session
                for (session, overridden), mode in overrides.items()
                if overridden == food and mode in SETTLED_WITHOUT_PANTRY
            },
            [extra for extra in extras if extra.food == food],
            food in taken,
        )
        for food in foods
    }


def _line(
    needs: list[Need],
    pantry: list[PantryItem],
    weight: Fraction | None,
    settled: set[str],
    extras: list[PantryItem],
    taken: bool,
) -> Line:
    open_needs = [need for need in needs if need.session not in settled]
    counted_extras = [
        (extra.amount, extra.unit) for extra in extras if extra.amount is not None and extra.unit
    ]
    units: dict[str, set[str]] = defaultdict(set)
    for unit in [need.unit for need in open_needs] + [unit for _, unit in counted_extras]:
        units[_dimension(unit, weight)].add(unit)
    display = {dimension: next(iter(group)) if len(group) == 1 else "g" for dimension, group in units.items()}

    at_home: dict[str, Fraction] = defaultdict(Fraction)
    stock: dict[str, Fraction] = defaultdict(Fraction)
    unknown = False
    for item in pantry:
        dimension = _dimension(item.unit, weight) if item.unit in STEPS else None
        if item.amount is None or item.unit is None or dimension is None or dimension not in display:
            unknown = True
            continue
        at_home[item.unit] += item.amount
        stock[dimension] += _convert(item.amount, item.unit, display[dimension], weight)

    # Ce qui manque aux sessions s'arrondit à ce qui s'achète ; une ligne détachée s'achète
    # comme elle est dite (§ 9.3).
    short: set[str] = set()
    missing: dict[str, Fraction] = defaultdict(Fraction)
    said: dict[str, Fraction] = defaultdict(Fraction)
    for dimension, unit in display.items():
        demand: dict[tuple[int, str], Fraction] = defaultdict(Fraction)
        for need in open_needs:
            if _dimension(need.unit, weight) == dimension:
                demand[need.rank, need.session] += _convert(need.amount, need.unit, unit, weight)
        left = stock[dimension]
        for (_, session), amount in sorted(demand.items()):
            served = min(amount, left)
            left -= served
            if served < amount:
                short.add(session)
                missing[unit] += amount - served
        said[unit] += sum(
            (
                _convert(amount, from_unit, unit, weight)
                for amount, from_unit in counted_extras
                if _dimension(from_unit, weight) == dimension
            ),
            Fraction(0),
        )

    to_buy = {
        unit: math.ceil(missing[unit] / STEPS[unit]) * STEPS[unit] + said[unit]
        for unit in display.values()
        if missing[unit] + said[unit] > 0
    }
    if taken:
        state = "partly" if to_buy else "checked"
    else:
        state = "to_buy" if to_buy or extras else "at_home"
    sessions = frozenset(need.session for need in needs)
    return Line(to_buy, dict(at_home), unknown and bool(display), sessions - short, sessions, state)


def ready_sessions(lines: dict[str, Line], sessions: Iterable[str]) -> set[str]:
    """Une session est prête quand chaque aliment qu'elle demande la couvre (§ 9.5)."""
    return {
        session
        for session in sessions
        if all(session in line.covered for line in lines.values() if session in line.sessions)
    }


def debit(consumptions: Iterable[tuple[str, Fraction, str]]) -> dict[str, dict[str, int]]:
    """Ce qu'une session retire du placard (§ 12.4).

    La somme par aliment, puis les pièces arrondies vers le bas et le reste au plus près.
    """
    totals: dict[tuple[str, str], Fraction] = defaultdict(Fraction)
    for food, amount, unit in consumptions:
        if amount <= 0 or unit not in MEASURE_STEPS:
            raise ValueError("consommation hors domaine")
        totals[food, unit] += amount
    removed: dict[str, dict[str, int]] = defaultdict(dict)
    for (food, unit), amount in totals.items():
        whole = math.floor(amount) if unit == "piece" else math.floor(amount + Fraction(1, 2))
        if whole:
            removed[food][unit] = whole
    return dict(removed)


def unchecked_removal(taken: Fraction, pantry: Fraction) -> tuple[Fraction, Fraction]:
    """Décocher retire ce qui a été pris, jamais plus que ce que le placard contient encore (critère 46)."""
    if taken <= 0 or pantry < 0:
        raise ValueError("décochage hors domaine")
    removed = min(taken, pantry)
    return removed, taken - removed
