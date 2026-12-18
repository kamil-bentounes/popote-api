"""Où ranger les barquettes et ce que la session a pris au placard (spec Cuisiner § 12.2 à § 12.4 ;
plan C7a).

`propose` place les barquettes : au frigo, pour chacun, les repas prévus avant la limite du frigo
(deux sans rien de prévu), en alternant les recettes ; au congélateur, le reste. Une recette qui ne se
congèle pas, ou dont on ne le sait pas, reste au frigo. `warnings_for` le dit quand quelqu'un en garde au
frigo plus que de repas pour les manger à temps, d'après les places proposées ou choisies. Cuit il y a plus
de deux jours, il est trop tard pour congeler (`freeze_allowed`) : tout va au frigo (`all_in_the_fridge`).

`pantry_card` dit ce que la session a pris au placard, aliment par aliment : seul ce qui se compte dans
la mesure du placard (grammes arrondis au gramme, ou pièces, gousses, pots… arrondis vers le bas, sur la
somme de la session ; un litre, un kilo ou un centilitre se compte en grammes, comme la liste ; l'unité
écrite au Frigo se compare au singulier, « pièce » pour une pièce) ; le reste est laissé et compté.
`debits` en tire les retraits que la base borne sous verrou (T5).
"""

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, Literal
from uuid import UUID

# Les délais de `tg_portion_peremption`, que la base applique à l'insertion : le test du rangement compare.
FRIDGE_DAYS: Final = 4
FREEZER_DAYS: Final = 90
DAYS_BACK: Final = 3
# « Congeler » n'est offert que jusqu'au jour de cuisson + 2 jours : `private.durees_de_garde().congeler`.
FREEZE_DAYS: Final = 2
FRIDGE_WITHOUT_PLAN: Final = 2

# Les mesures de la liste (`private.cuisiner_en_unite_de_liste`, 0371) en grammes, un millilitre pour un
# gramme : la liste range un liquide en centilitres. Le retrait en base (`private.cuisiner_par_mesure`, 0870)
# compte de même.
GRAMS_PER_UNIT: Final[Mapping[str, Decimal]] = {
    "mg": Decimal("0.001"),
    "g": Decimal(1),
    "kg": Decimal(1000),
    "ml": Decimal(1),
    "cl": Decimal(10),
    "dl": Decimal(100),
    "l": Decimal(1000),
}
# Ce que le Frigo laisse écrire d'une pièce ou d'une mesure, une fois au singulier (`comparable_unit`).
_PIECE_WORDS: Final = frozenset({"", "u", "pièce", "piece", "unité", "unite", "pc"})
_MEASURE_WORDS: Final[Mapping[str, str]] = {
    "gr": "g",
    "gramme": "g",
    "milligramme": "mg",
    "kilo": "kg",
    "kilogramme": "kg",
    "millilitre": "ml",
    "centilitre": "cl",
    "décilitre": "dl",
    "decilitre": "dl",
    "litre": "l",
}
# Les graphies du Frigo d'un contenant que lit une recette (la base les lit de même, 1171).
_CONTAINER_SPELLINGS: Final[Mapping[str, str]] = {"boite": "boîte", "bocaux": "bocal"}
VOLUME_UNITS: Final = frozenset({"ml", "cl", "dl", "l"})
_GRAM: Final = Decimal(1)

Measure = Literal["mass", "count"]


@dataclass(frozen=True, slots=True)
class Batch:
    """Les barquettes d'une recette pour une personne, dans l'ordre du menu puis du foyer."""

    recipe_id: UUID
    person_id: UUID
    count: int
    freezable: bool | None


@dataclass(frozen=True, slots=True)
class Placement:
    recipe_id: UUID
    person_id: UUID
    fridge: int
    freezer: int


@dataclass(frozen=True, slots=True)
class NotFreezable:
    """`known` : la recette ne se congèle pas ; sinon, on ne sait pas si elle se congèle."""

    recipe_id: UUID
    count: int
    known: bool


@dataclass(frozen=True, slots=True)
class Need:
    """Une ligne d'une recette cuite, aux parts cuisinées : son poids cru, et ce qu'elle compte dans une unité
    qui n'est pas une masse (`unit`, `None` pour des pièces : « 2 oignons », « 3 gousses »).

    `millilitres` est le volume qu'écrit la recette : le placard le compte tel quel, un millilitre pour un
    gramme comme la liste, plutôt que son poids pesé par la densité de l'aliment.
    """

    food_id: UUID
    grams: Decimal | None
    count: Decimal | None
    unit: str | None
    millilitres: Decimal | None = None
    to_confirm: bool = False
    """`food_id` est alors une ligne de recette dont l'aliment est à confirmer (0700) : le placard n'en tient
    que ce que sa ligne de la liste a fait entrer."""

    @property
    def listed_grams(self) -> Decimal | None:
        return self.millilitres if self.millilitres is not None else self.grams


@dataclass(frozen=True, slots=True)
class Stock:
    food_id: UUID
    label: str
    quantity: Decimal | None
    unit: str | None
    variant_id: UUID | None = None
    """L'aliment rangé, quand il est une variante de `food_id` (`cuisiner_aliment_tenu`, 1165) : le lait
    demi-écrémé du frigo pour le lait entier de la recette."""


@dataclass(frozen=True, slots=True)
class PantryLine:
    food_id: UUID
    label: str
    measure: Measure
    before: Decimal
    after: Decimal
    unit: str | None = None  # l'unité d'un compte, `None` pour des pièces ou une masse
    volume: bool = False
    """Tout ce qui est compté au placard l'est en volume : `before` et `after` sont des millilitres."""
    to_confirm: bool = False
    """Voir `Need.to_confirm`."""


@dataclass(frozen=True, slots=True)
class PantryCard:
    lines: tuple[PantryLine, ...]
    uncountable: int


@dataclass(frozen=True, slots=True)
class Consume:
    food_id: UUID
    measure: Measure
    remove: Decimal
    unit: str | None = None
    to_confirm: bool = False
    """Voir `Need.to_confirm`."""

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": "consume",
            _debited_key(self.to_confirm): str(self.food_id),
            "measure": self.measure,
            "unit": self.unit,
            "remove": str(self.remove),
        }


@dataclass(frozen=True, slots=True)
class SetTo:
    food_id: UUID
    measure: Measure
    remaining: Decimal
    unit: str | None = None
    to_confirm: bool = False
    """Voir `Need.to_confirm`."""

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": "set_to",
            _debited_key(self.to_confirm): str(self.food_id),
            "measure": self.measure,
            "unit": self.unit,
            "remaining": str(self.remaining),
        }


def _debited_key(to_confirm: bool) -> str:
    """Ce qu'un débit nomme pour la base (`private.cuisiner_debite_le_placard`) : un aliment, ou la ligne de
    recette dont l'aliment est à confirmer."""
    return "ingredient_id" if to_confirm else "food_id"


def cooked_on_allowed(cooked_on: date, today: date) -> bool:
    return today - timedelta(days=DAYS_BACK) <= cooked_on <= today


def freeze_allowed(cooked_on: date, today: date) -> bool:
    return today <= cooked_on + timedelta(days=FREEZE_DAYS)


def fridge_until(cooked_on: date) -> date:
    """La limite d'une barquette au frigo : elle se périme ce jour-là à 0 h."""
    return cooked_on + timedelta(days=FRIDGE_DAYS)


def freezer_until(cooked_on: date) -> date:
    return cooked_on + timedelta(days=FREEZER_DAYS)


def last_fridge_day(cooked_on: date) -> date:
    return fridge_until(cooked_on) - timedelta(days=1)


def last_freezer_day(cooked_on: date) -> date:
    return freezer_until(cooked_on) - timedelta(days=1)


def meal_days(cooked_on: date, today: date) -> tuple[date, date]:
    """Les jours dont les repas se mangent au frigo : d'aujourd'hui au dernier jour du frigo."""
    return max(cooked_on, today), last_fridge_day(cooked_on)


def propose(batches: Sequence[Batch], planned: Mapping[UUID, int]) -> tuple[Placement, ...]:
    fridge = [0 if batch.freezable is True else batch.count for batch in batches]
    for person in dict.fromkeys(batch.person_id for batch in batches):
        own = [index for index, batch in enumerate(batches) if batch.person_id == person]
        room = _meals(planned, person) - sum(fridge[index] for index in own)
        _alternate(batches, [index for index in own if batches[index].freezable is True], fridge, room)
    return tuple(
        Placement(batch.recipe_id, batch.person_id, kept, batch.count - kept)
        for batch, kept in zip(batches, fridge, strict=True)
    )


def all_in_the_fridge(batches: Sequence[Batch]) -> tuple[Placement, ...]:
    return tuple(Placement(batch.recipe_id, batch.person_id, batch.count, 0) for batch in batches)


def warnings_for(
    batches: Sequence[Batch], placements: Sequence[Placement], planned: Mapping[UUID, int]
) -> tuple[NotFreezable, ...]:
    """Les recettes qui ne se congèlent pas dont quelqu'un garde au frigo plus que ses repas, comptées au
    frigo pour tous."""
    freezable = {batch.recipe_id: batch.freezable for batch in batches}
    kept = [
        placement
        for placement in placements
        if placement.fridge and freezable[placement.recipe_id] is not True
    ]
    warned: set[UUID] = set()
    for person in dict.fromkeys(placement.person_id for placement in kept):
        own = [placement for placement in kept if placement.person_id == person]
        if sum(placement.fridge for placement in own) > _meals(planned, person):
            warned.update(placement.recipe_id for placement in own)
    return tuple(
        NotFreezable(
            recipe,
            sum(placement.fridge for placement in kept if placement.recipe_id == recipe),
            known=freezable[recipe] is False,
        )
        for recipe in dict.fromkeys(placement.recipe_id for placement in kept)
        if recipe in warned
    )


def _meals(planned: Mapping[UUID, int], person: UUID) -> int:
    """Les repas que le frigo doit couvrir : ceux prévus, deux sans rien de prévu."""
    return planned.get(person) or FRIDGE_WITHOUT_PLAN


def _alternate(batches: Sequence[Batch], freezable: Sequence[int], fridge: list[int], room: int) -> None:
    """Une barquette de chaque recette à tour de rôle, tant qu'il reste des repas et des barquettes."""
    while room > 0 and any(fridge[index] < batches[index].count for index in freezable):
        for index in freezable:
            if room > 0 and fridge[index] < batches[index].count:
                fridge[index] += 1
                room -= 1


def pantry_card(needs: Iterable[Need], stock: Iterable[Stock]) -> PantryCard:
    needed: defaultdict[UUID, list[Need]] = defaultdict(list)
    for need in needs:
        needed[need.food_id].append(need)
    held: defaultdict[UUID, list[Stock]] = defaultdict(list)
    for item in stock:
        if item.food_id in needed:
            held[item.food_id].append(item)

    lines: list[PantryLine] = []
    for food, items in held.items():
        # L'aliment même passe avant ses variantes ; de deux variantes, rien ne dit laquelle a servi.
        taken_from = [item for item in items if item.variant_id is None] or items
        line = _line(needed[food], taken_from) if len({item.variant_id for item in taken_from}) == 1 else None
        if line is not None:
            lines.append(line)
    return PantryCard(tuple(lines), uncountable=len(held) - len(lines))


def _line(needs: Sequence[Need], items: Sequence[Stock]) -> PantryLine | None:
    counted = [item for item in items if item.quantity is not None]
    measures = {_measure(item.unit) for item in counted}
    if len(measures) != 1:
        return None
    ((measure, unit),) = measures
    listed = [need.listed_grams for need in needs]
    if measure == "mass" and all(grams is not None for grams in listed):
        taken = sum((grams for grams in listed if grams is not None), Decimal(0)).quantize(
            _GRAM, ROUND_HALF_UP
        )
    elif measure == "count" and all(need.count is not None and need.unit == unit for need in needs):
        taken = Decimal(math.floor(sum((need.count for need in needs if need.count is not None), Decimal(0))))
    else:
        return None
    before = sum(
        (item.quantity * _per_unit(item.unit) for item in counted if item.quantity is not None), Decimal(0)
    )
    return PantryLine(
        counted[0].variant_id or counted[0].food_id,
        counted[0].label,
        measure,
        before,
        max(Decimal(0), before - taken),
        unit,
        volume=all(comparable_unit(item.unit) in VOLUME_UNITS for item in counted),
        to_confirm=needs[0].to_confirm,
    )


def comparable_unit(written: str | None) -> str | None:
    """Une unité écrite librement au Frigo, ou lue d'une recette, sous la forme qui se compare : en
    minuscules, au singulier, une mesure par son symbole ; `None` pour une pièce (« pièces », « unité »,
    « u » ou rien). La base compare de même (`private.cuisiner_unite_comparable`, 0920, 1171)."""
    unit = (written or "").strip().lower().removesuffix(".")
    if len(unit) > 2 and unit.endswith("s") and unit[-2] not in " .":
        unit = unit[:-1]
    if unit in _PIECE_WORDS:
        return None
    return _MEASURE_WORDS.get(unit) or _CONTAINER_SPELLINGS.get(unit, unit)


def _measure(written: str | None) -> tuple[Measure, str | None]:
    """La mesure d'une ligne du placard, et l'unité de son compte."""
    unit = comparable_unit(written)
    return ("mass", None) if unit in GRAMS_PER_UNIT else ("count", unit)


def _per_unit(written: str | None) -> Decimal:
    """Ce que vaut une unité d'une ligne comptée dans sa mesure : des grammes, ou une unité du compte."""
    return GRAMS_PER_UNIT.get(comparable_unit(written) or "", Decimal(1))


class OffTheCard(ValueError):
    """Une correction porte sur un aliment que la personne n'a pas vu sur la carte."""


class MoreThanThere(ValueError):
    """« Il en reste » plus que le placard n'en avait : retirer ne peut pas en ajouter."""


def debits(card: PantryCard, corrections: Mapping[UUID, Decimal]) -> list[Consume | SetTo]:
    """Ce que la session retire : ce qu'elle a pris, ou ce qu'il reste selon la personne."""
    lines = {line.food_id: line for line in card.lines}
    if not corrections.keys() <= lines.keys():
        raise OffTheCard
    if any(remaining > lines[food].before for food, remaining in corrections.items()):
        raise MoreThanThere
    result: list[Consume | SetTo] = []
    for food, line in lines.items():
        if food in corrections:
            result.append(SetTo(food, line.measure, corrections[food], line.unit, line.to_confirm))
        elif line.after < line.before:
            result.append(Consume(food, line.measure, line.before - line.after, line.unit, line.to_confirm))
    return result
