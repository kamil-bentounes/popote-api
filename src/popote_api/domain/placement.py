"""Le placement des parts dans la semaine (spec Semaine § 5.1, D11) : pur, mêmes entrées, même sortie.

Repas par repas, dans l'ordre du temps : d'abord les parts que la date force (après ce jour, plus aucun repas
ne pourra les prendre : une seule suffit à servir un convive) ; puis le même plat pour les convives qui
restent quand un plat a assez de parts pour eux, sinon chacun le sien ; un plat entamé se finit avant d'en
entamer un autre, sauf s'il faut aller chercher sa part plus loin qu'un autre plat. Les parts sorties d'abord,
puis le frigo, puis le congélateur ; à chacun de ces lieux, chaque convive reçoit d'abord une part dressée
pour lui, puis une part pour personne, puis celle de l'autre : celle-ci seulement à défaut, même au prix du
plat commun (la règle 3 passe avant la règle 4), et jamais quand elle manquerait à un repas de l'autre, plus
loin. Le convive qui a le moins de parts à lui pour ses repas restants se sert le premier, sans prendre à
l'autre, à la même table, la part dressée pour lui. Ce qui ne rentre pas reste libre ; ce qui ne tiendra pas
avant sa date est dit.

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
# `taken_out` : sortie du congélateur, elle ne s'y remet pas, quelle que soit la recette.
Freezability = Literal["yes", "check", "no", "too_late", "taken_out"]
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
    placer = _Placer(portions, meals, today, person_rank)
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


def _ordered(portions: list[Portion]) -> list[Portion]:
    """Recalculé à chaque appel : le nombre de parts d'un plat change à chaque affectation."""
    dish_sizes = Counter(p.dish_id for p in portions)

    def key(p: Portion) -> tuple[int, date, int, str, UUID]:
        if p.state == "freezer":
            return _STATE_RANK[p.state], p.age_on, 0, p.dish_name, p.portion_id
        return _STATE_RANK[p.state], p.due_on, -dish_sizes[p.dish_id], p.dish_name, p.portion_id

    return sorted(portions, key=key)


class _Placer:
    def __init__(
        self, portions: list[Portion], meals: list[MealToFill], today: date, person_rank: dict[UUID, int]
    ) -> None:
        self._free = list(portions)
        self._today = today
        self._person_rank = person_rank
        # Les repas des tables qui ne sont pas encore servies.
        self._meals_to_come = list(meals)
        self._assignments: list[Assignment] = []
        self._started_dish: UUID | None = None

    def serve_table(self, table: list[MealToFill]) -> None:
        day = table[0].day
        waiting = sorted(table, key=self._serving_order)
        for meal in table:
            self._meals_to_come.remove(meal)
        # Les parts que la date force : après ce jour, aucun repas ne pourra les prendre ; elles vont à qui
        # est là, même la part de l'autre quand elle ne manque à aucun de ses repas, plutôt que de se perdre.
        self._serve(list(waiting), lambda p: p.last_day <= day, waiting, fallback_only=False)
        if not waiting:
            return
        shared_dish = self._choose_dish(day, waiting)
        if shared_dish is not None:
            self._serve(list(waiting), _of_dish(shared_dish), waiting)
            return
        # Chacun le sien, en deux tours : la part de l'autre n'arrive qu'au second, pour que celui qui se sert
        # le premier ne prenne pas à l'autre, à la même table, la part qui lui est dressée.
        for others in (False, True):
            for guest in list(waiting):
                own_dish = self._choose_dish(day, [guest], others=others)
                if own_dish is not None:
                    self._serve([guest], _of_dish(own_dish), waiting)

    def result(self, horizon_end: date) -> Placement:
        left = Counter((p.dish_id, p.state) for p in self._free)
        wont_last = Counter(
            (p.dish_id, p.due_on, "taken_out" if p.state == "taken_out" else p.freezable)
            for p in self._free
            # Une part congelée a encore des semaines.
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

    def _serving_order(self, meal: MealToFill) -> tuple[int, int, UUID]:
        """Celui qui a le moins de parts à lui pour ses repas restants se sert le premier : une part pour
        personne lui revient, et l'autre garde les siennes pour plus tard."""
        own = sum(1 for p in self._free if p.for_person_id == meal.person_id and p.last_day >= meal.day)
        meals_left = sum(1 for later in self._meals_to_come if later.person_id == meal.person_id)
        return own - meals_left, *self._seat_order(meal)

    def _placeable(self, portion: Portion, day: date) -> bool:
        if day > portion.last_day:
            return False
        # Une part congelée se sort la veille : jamais sur un repas d'aujourd'hui.
        return not (portion.state == "freezer" and day == self._today)

    def _choose_dish(self, day: date, guests: list[MealToFill], *, others: bool = True) -> UUID | None:
        """Un plat qui sert tous les `guests` depuis le lieu le plus proche possible (règle 2) : parmi
        ceux-là, le plat entamé s'il en est, sinon le plus pressé.

        Le plat entamé ne fait donc pas sortir une part du congélateur quand un autre plat sert la table
        depuis le frigo : sa part congelée attend, celle du frigo ne tiendrait peut-être pas. Sans `others`,
        aucun n'y reçoit la part de l'autre.
        """
        dishes = dict.fromkeys(p.dish_id for p in _ordered(self._free) if self._placeable(p, day))
        farthest_state: dict[UUID, int] = {}
        for dish in dishes:
            picks = self._pick(guests, _of_dish(dish), others=others)
            if len(picks) == len(guests):
                farthest_state[dish] = max(_STATE_RANK[portion.state] for _, portion in picks)
        if not farthest_state:
            return None
        nearest = min(farthest_state.values())
        candidates = [dish for dish, rank in farthest_state.items() if rank == nearest]
        return self._started_dish if self._started_dish in candidates else candidates[0]

    def _pick(
        self,
        guests: list[MealToFill],
        wanted: Callable[[Portion], bool],
        *,
        fallback_only: bool = True,
        others: bool = True,
    ) -> list[tuple[MealToFill, Portion]]:
        """Les parts que chaque convive recevrait, sans rien donner.

        Un lieu après l'autre : la part congelée ne passe pas avant celle du frigo, même dressée pour le
        convive. Dans chaque lieu, une passe par sorte, tous convives confondus : la part de l'autre ne part
        pas chez l'un tant qu'il en reste une pour lui, ni quand elle manquerait à l'autre plus loin. Avec
        `fallback_only`, elle n'est prise qu'à défaut : aucune part à lui ni pour personne, de n'importe quel
        plat, dans ce lieu ou avant ; sans `others`, jamais.
        """
        pool = list(self._free)
        picks: list[tuple[MealToFill, Portion]] = []
        hungry = list(guests)
        kinds = [kind for kind in _KIND_RANK if others or kind != "other"]
        for state in _STATE_RANK:
            for kind in kinds:
                last_resort = kind == "other" and fallback_only
                for guest in list(hungry):
                    portion = next(
                        (
                            p
                            for p in _ordered(pool)
                            if p.state == state
                            and wanted(p)
                            and self._placeable(p, guest.day)
                            and _kind(p, guest.person_id) == kind
                            and not (last_resort and self._has_better(guest, state, pool))
                            and not (kind == "other" and self._missed_by_owner(p, pool))
                        ),
                        None,
                    )
                    if portion is not None:
                        picks.append((guest, portion))
                        pool.remove(portion)
                        hungry.remove(guest)
        return picks

    def _has_better(self, guest: MealToFill, state: PortionState, pool: list[Portion]) -> bool:
        """Une part à lui ou pour personne attend le convive, dans ce lieu ou un lieu qui passe avant."""
        return any(
            _STATE_RANK[p.state] <= _STATE_RANK[state]
            and _kind(p, guest.person_id) != "other"
            and self._placeable(p, guest.day)
            for p in pool
        )

    def _missed_by_owner(self, portion: Portion, pool: list[Portion]) -> bool:
        """Sans cette part, un repas à venir de qui elle est dressée resterait vide : ses propres parts ne
        suffisent pas à le remplir."""
        owner = portion.for_person_id
        theirs = [p for p in pool if p.for_person_id == owner]
        meals = [meal for meal in self._meals_to_come if meal.person_id == owner]
        return self._filled(meals, theirs) > self._filled(meals, [p for p in theirs if p != portion])

    def _filled(self, meals: list[MealToFill], portions: list[Portion]) -> int:
        """Combien de ces repas ces parts remplissent au plus. Chaque part couvre une suite de jours : repas
        après repas dans l'ordre du temps, celle qui finit le plus tôt est la bonne."""
        left = list(portions)
        filled = 0
        for meal in sorted(meals, key=lambda m: (m.day, _MEAL_RANK[m.meal])):
            fitting = [p for p in left if self._placeable(p, meal.day)]
            if fitting:
                left.remove(min(fitting, key=lambda p: p.last_day))
                filled += 1
        return filled

    def _serve(
        self,
        guests: list[MealToFill],
        wanted: Callable[[Portion], bool],
        waiting: list[MealToFill],
        *,
        fallback_only: bool = True,
    ) -> None:
        for guest, portion in self._pick(guests, wanted, fallback_only=fallback_only):
            self._give(guest, portion, waiting)

    def _give(self, guest: MealToFill, portion: Portion, waiting: list[MealToFill]) -> None:
        self._assignments.append(Assignment(guest, portion, _kind(portion, guest.person_id)))
        self._free.remove(portion)
        waiting.remove(guest)
        self._started_dish = portion.dish_id
