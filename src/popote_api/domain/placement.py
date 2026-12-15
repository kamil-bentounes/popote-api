"""Le placement des parts dans la semaine (spec Semaine § 5.1, D11) : pur, mêmes entrées, même sortie.

Repas par repas, dans l'ordre du temps : d'abord les parts que la date force (après ce repas, plus aucun ne
pourra les prendre : une seule suffit à servir un convive) ; puis le même plat pour les convives qui restent
quand un plat a assez de parts pour eux, sinon chacun le sien ; un plat entamé se finit avant d'en entamer un
autre. Les parts sorties d'abord, puis le frigo, puis le congélateur ; à chacun de ces lieux, chaque convive
reçoit d'abord une part dressée pour lui, puis une part pour personne, puis celle de l'autre. Ce qui ne rentre
pas reste libre ; ce qui ne tiendra pas avant sa date est dit.

Les faits arrivent déjà filtrés : aucune part à jeter, aucun repas passé, seulement les repas vides à remplir.
Une préférence (le même plat pour tous, le plat entamé) peut laisser un repas de plus vide qu'un appariement
maximal : la spec donne un ordre de règles, pas un maximum.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal
from uuid import UUID

from popote_api.domain.moment import Repas

PortionState = Literal["taken_out", "fridge", "freezer"]
Freezability = Literal["yes", "check", "no"]
# « Pour lui », « pour personne », « la part de l'autre » : la carte dit le dernier cas.
Kind = Literal["own", "none", "other"]

# Les sorties d'abord (elles ne se recongèlent pas), puis le frigo, puis le congélateur.
_STATE_RANK: Final[dict[PortionState, int]] = {"taken_out": 0, "fridge": 1, "freezer": 2}
_MEAL_RANK: Final[dict[Repas, int]] = {"lunch": 0, "dinner": 1}
_KIND_RANK: Final[dict[Kind, int]] = {"own": 0, "none": 1, "other": 2}


@dataclass(frozen=True, slots=True)
class Portion:
    portion_id: UUID
    version: int
    dish_id: UUID
    dish_name: str
    state: PortionState
    # À manger AVANT ce jour : le dernier repas possible est la veille.
    due_on: date
    for_person_id: UUID | None
    # Au congélateur, le jour de congélation (la plus ancienne d'abord) ; sinon le jour de cuisson.
    age_on: date
    freezable: Freezability = "no"

    @property
    def last_day(self) -> date:
        return self.due_on - timedelta(days=1)


@dataclass(frozen=True, slots=True)
class MealToFill:
    day: date
    meal: Repas
    person_id: UUID
    slot_version: int


@dataclass(frozen=True, slots=True)
class Assignment:
    meal: MealToFill
    portion: Portion
    kind: Kind


@dataclass(frozen=True, slots=True)
class Placement:
    assignments: tuple[Assignment, ...]
    # (plat, état, nombre) : « Il reste 12 parts de chili au congélateur. »
    left_free: tuple[tuple[UUID, PortionState, int], ...]
    # (plat, nombre, date, congélabilité) : « 2 parts de lasagnes ne tiendront pas. Je les congèle ? »
    wont_last: tuple[tuple[UUID, int, date, Freezability], ...]


def place(
    portions: list[Portion],
    meals: list[MealToFill],
    *,
    today: date,
    person_rank: dict[UUID, int],
    horizon_end: date,
) -> Placement:
    """`person_rank` : l'ancienneté de chaque convive dans le foyer ; un convive absent lève `KeyError`."""
    placer = _Placer(portions, today, person_rank)
    tables: dict[tuple[date, Repas], list[MealToFill]] = {}
    for meal in meals:
        tables.setdefault((meal.day, meal.meal), []).append(meal)
    for key in sorted(tables, key=lambda k: (k[0], _MEAL_RANK[k[1]])):
        placer.serve_table(tables[key])
    return placer.result(horizon_end)


def _kind(portion: Portion, person_id: UUID) -> Kind:
    if portion.for_person_id is None:
        return "none"
    return "own" if portion.for_person_id == person_id else "other"


def _of_dish(dish_id: UUID) -> Callable[[Portion], bool]:
    return lambda portion: portion.dish_id == dish_id


class _Placer:
    def __init__(self, portions: list[Portion], today: date, person_rank: dict[UUID, int]) -> None:
        self._free = list(portions)
        self._today = today
        self._person_rank = person_rank
        self._assignments: list[Assignment] = []
        self._started_dish: UUID | None = None

    def serve_table(self, table: list[MealToFill]) -> None:
        day = table[0].day
        waiting = sorted(table, key=self._seat_order)
        # Les parts que la date force : après ce repas, aucun autre ne pourra les prendre.
        self._serve(list(waiting), lambda p: p.last_day <= day, waiting)
        if not waiting:
            return
        shared_dish = self._choose_dish(day, guests=len(waiting))
        if shared_dish is not None:
            self._serve(list(waiting), _of_dish(shared_dish), waiting)
            return
        for guest in list(waiting):
            own_dish = self._choose_dish(day, guests=1)
            if own_dish is not None:
                self._serve([guest], _of_dish(own_dish), waiting)

    def result(self, horizon_end: date) -> Placement:
        left = Counter((p.dish_id, p.state) for p in self._free)
        wont_last = Counter(
            (p.dish_id, p.due_on, p.freezable if p.state == "fridge" else "no")
            for p in self._free
            # Une part sortie ne se recongèle jamais ; une part congelée a encore des semaines.
            if p.state != "freezer" and p.last_day <= horizon_end
        )
        return Placement(
            assignments=tuple(
                sorted(
                    self._assignments,
                    key=lambda a: (a.meal.day, _MEAL_RANK[a.meal.meal], *self._seat_order(a.meal)),
                )
            ),
            left_free=tuple(sorted((dish, state, count) for (dish, state), count in left.items())),
            wont_last=tuple(
                sorted(
                    (dish, count, due_on, freezable) for (dish, due_on, freezable), count in wont_last.items()
                )
            ),
        )

    def _seat_order(self, meal: MealToFill) -> tuple[int, UUID]:
        return self._person_rank[meal.person_id], meal.person_id

    def _ordered(self) -> list[Portion]:
        """Recalculé à chaque appel : le nombre de parts d'un plat change à chaque affectation."""
        dish_sizes = Counter(p.dish_id for p in self._free)

        def key(p: Portion) -> tuple[int, date, int, str, UUID]:
            if p.state == "freezer":
                return _STATE_RANK[p.state], p.age_on, 0, p.dish_name, p.portion_id
            return _STATE_RANK[p.state], p.due_on, -dish_sizes[p.dish_id], p.dish_name, p.portion_id

        return sorted(self._free, key=key)

    def _placeable(self, portion: Portion, day: date) -> bool:
        if day > portion.last_day:
            return False
        # Une part congelée se sort la veille : jamais sur un repas d'aujourd'hui.
        return not (portion.state == "freezer" and day == self._today)

    def _choose_dish(self, day: date, *, guests: int) -> UUID | None:
        """Un plat qui a assez de parts pour `guests` : le plat entamé s'il en est, sinon le plus pressé."""
        counts = Counter(p.dish_id for p in self._ordered() if self._placeable(p, day))
        # Un `Counter` garde l'ordre d'apparition : le plat le plus pressé vient en premier.
        candidates = [dish for dish, count in counts.items() if count >= guests]
        if not candidates:
            return None
        return self._started_dish if self._started_dish in candidates else candidates[0]

    def _serve(
        self, guests: list[MealToFill], wanted: Callable[[Portion], bool], waiting: list[MealToFill]
    ) -> None:
        # Un lieu après l'autre : la part congelée ne passe pas avant celle du frigo, même dressée pour le
        # convive. Dans chaque lieu, une passe par sorte, tous convives confondus : la part de l'autre ne part
        # pas chez l'un tant qu'il en reste une pour lui.
        for state in _STATE_RANK:
            for kind in _KIND_RANK:
                for guest in list(guests):
                    portion = next(
                        (
                            p
                            for p in self._ordered()
                            if p.state == state
                            and wanted(p)
                            and self._placeable(p, guest.day)
                            and _kind(p, guest.person_id) == kind
                        ),
                        None,
                    )
                    if portion is not None:
                        self._give(guest, portion, waiting)
                        guests.remove(guest)

    def _give(self, guest: MealToFill, portion: Portion, waiting: list[MealToFill]) -> None:
        self._assignments.append(Assignment(guest, portion, _kind(portion, guest.person_id)))
        self._free.remove(portion)
        waiting.remove(guest)
        self._started_dish = portion.dish_id
