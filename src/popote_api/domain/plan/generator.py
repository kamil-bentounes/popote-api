"""Le générateur de plans (spec Cuisiner § 10.3) : il pose les blocs d'étapes un à un, chacun au plus tôt.

Un bloc est un arbre d'étapes reliées par des liens, posé d'un coup ; sa racine n'a pas de lien entrant.
Des blocs qui s'attendent l'un l'autre par des dépendances forment un groupe, posé d'un coup lui aussi.
Le générateur ne juge pas ses plans : la recherche fait juger celui qu'elle retient par `validate`.
"""

import bisect
import heapq
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Final

from popote_api.domain.plan.model import Instance, Link, Placement, Plan, Step
from popote_api.domain.plan.scaling import OVEN, PREHEAT, TEMPERATURE_GROUP_GAP, oven_temperature
from popote_api.domain.plan.validation import OVEN_CHANGE_DEGREES, OVEN_CHANGE_MINUTES
from popote_api.domain.recipes.durations import StepNature

# Les débuts à essayer sont en nombre fini, mais une recherche sans issue en essaie un nombre exponentiel.
# Le budget, proportionnel à la taille, la borne sans horloge : la même instance rend le même plan partout.
ATTEMPTS_PER_STEP: Final = 1000


@dataclass(slots=True)
class Budget:
    """Les unités de travail qui restent à la recherche ; une unité : un début essayé pour une étape."""

    left: int


def generate(
    instance: Instance,
    priority: Sequence[str],
    *,
    restricted_to: frozenset[int] | None = None,
    leave_limit: int | None = None,
    budget: Budget | None = None,
) -> Plan | None:
    """Pose le plus prioritaire des groupes prêts, au plus tôt, jusqu'au dernier ; None si l'un d'eux n'a
    aucun début possible, ou si le budget de débuts essayés est épuisé. Un groupe qui tient une étape
    épinglée passe d'abord ; puis un groupe prend le meilleur rang de ses racines dans `priority` ; une
    racine absente passe après, par identifiant.
    `restricted_to` : les seuls cuisiniers qui reçoivent des gestes. `leave_limit` : None dès qu'un groupe
    posé retient un cuisinier au-delà. `budget` : paie les débuts essayés et borne leur nombre."""
    rank = {step_id: position for position, step_id in enumerate(priority)}
    trees = _trees(instance)
    pinned = {pin.step for pin in instance.pins}
    attempt_limit = ATTEMPTS_PER_STEP * len(instance.steps)
    if budget is not None:
        attempt_limit = min(attempt_limit, budget.left)
    groups = _groups(instance, trees)
    preheats = _preheats_to_attach(instance, groups, pinned)
    generator = _Generator(instance, trees, restricted_to, attempt_limit, preheats)
    remaining = [group for group in groups if group not in preheats.values()]
    try:
        while remaining:
            group = min(
                (
                    group
                    for group in remaining
                    if all(before in generator.placed or before in preheats for before in group.waits_for)
                ),
                key=lambda candidate: (
                    pinned.isdisjoint(candidate.steps),
                    not generator.serves_a_lone_preheat(candidate),
                    min((rank.get(root, len(rank)), root) for root in candidate.roots),
                ),
            )
            steps = generator.with_preheats(group)
            if not generator.place(steps):
                return None
            if leave_limit is not None and any(
                generator.placed[step_id].cook is not None and generator.placed[step_id].end > leave_limit
                for step_id in steps
            ):
                return None
            remaining.remove(group)
    except _OutOfAttempts:
        return None
    finally:
        if budget is not None:
            budget.left -= generator.attempts
    placements = sorted(generator.placed.values(), key=lambda placement: (placement.start, placement.step))
    return Plan(instance, tuple(placements))


class _OutOfAttempts(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Group:
    """Des blocs posés d'un coup parce que chacun attend, de proche en proche, une étape de l'autre :
    « mélange à la sauce », enchaîné aux pâtes égouttées, attend une sauce lancée après les pâtes."""

    roots: tuple[str, ...]
    steps: tuple[str, ...]  # chaque étape après celles qu'elle attend dans le groupe
    waits_for: frozenset[str]  # les étapes d'autres groupes qu'il attend


def _trees(instance: Instance) -> dict[str, dict[str, range]]:
    """Chaque bloc, par sa racine : ses étapes et l'écart possible entre le début de la racine et le leur."""
    incoming = {link.after for link in instance.links}
    children: dict[str, list[Link]] = defaultdict(list)
    for link in instance.links:
        children[link.before].append(link)
    durations = {step.id: step.duration for step in instance.steps}
    trees = {}
    for root in (step.id for step in instance.steps if step.id not in incoming):
        offsets = {root: range(1)}
        pending = [root]
        while pending:
            parent = pending.pop()
            for link in children[parent]:
                earliest = offsets[parent].start + durations[parent]
                offsets[link.after] = range(earliest, offsets[parent].stop + durations[parent] + link.max_gap)
                pending.append(link.after)
        trees[root] = offsets
    return trees


def _groups(instance: Instance, trees: dict[str, dict[str, range]]) -> list[_Group]:
    """Les composantes fortement connexes du graphe des blocs : leur ordre n'a jamais de boucle."""
    block_of = {step_id: root for root, offsets in trees.items() for step_id in offsets}
    following: dict[str, set[str]] = defaultdict(set)
    for dependency in instance.dependencies:
        following[block_of[dependency.before]].add(block_of[dependency.after])
    reachable = {root: _reachable(root, following) for root in trees}
    order = _topological_order(instance)
    groups: list[_Group] = []
    for root in trees:
        if any(root in group.roots for group in groups):
            continue
        mutual = {other for other in reachable[root] if root in reachable[other]}
        roots = tuple(other for other in trees if other == root or other in mutual)
        steps = {step_id for other in roots for step_id in trees[other]}
        waits_for = {
            dependency.before
            for dependency in instance.dependencies
            if dependency.after in steps and dependency.before not in steps
        }
        groups.append(_Group(roots, tuple(sorted(steps, key=order.__getitem__)), frozenset(waits_for)))
    return groups


def _preheats_to_attach(instance: Instance, groups: list[_Group], pinned: set[str]) -> dict[str, _Group]:
    """Les préchauffages, par leur étape de chauffe, qui se posent avec le premier groupe qui les attend,
    juste avant son plat. Posé seul, au plus tôt, un préchauffage réglerait le four bien avant ce plat, et
    un plat d'une autre température pourrait s'y glisser entre eux. Un préchauffage en cours, épinglé,
    passe d'abord avec les épingles."""
    heats = {step.id for step in instance.steps if step.label_code == PREHEAT}
    return {
        heat: group
        for group in groups
        if not group.waits_for and pinned.isdisjoint(group.steps)
        for heat in heats.intersection(group.steps)
    }


def _reach(instance: Instance) -> dict[str, dict[str, int]]:
    """Pour chaque étape, celles qui la suivent par des liens, elle comprise, et le plus grand écart
    possible entre son début et le leur."""
    durations = {step.id: step.duration for step in instance.steps}
    children: dict[str, list[Link]] = defaultdict(list)
    for link in instance.links:
        children[link.before].append(link)
    reach: dict[str, dict[str, int]] = {}

    def visit(step_id: str) -> dict[str, int]:
        if step_id not in reach:
            distances = {step_id: 0}
            for link in children[step_id]:
                gap = durations[step_id] + link.max_gap
                distances |= {after: gap + distance for after, distance in visit(link.after).items()}
            reach[step_id] = distances
        return reach[step_id]

    for step_id in durations:
        visit(step_id)
    return reach


def _reachable(start: str, following: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    pending = [start]
    while pending:
        for after in following[pending.pop()]:
            if after not in seen:
                seen.add(after)
                pending.append(after)
    return seen


def _topological_order(instance: Instance) -> dict[str, int]:
    """Le rang de chaque étape dans un ordre qui respecte liens et dépendances, l'instance départageant."""
    position = {step.id: index for index, step in enumerate(instance.steps)}
    pending = dict.fromkeys(position, 0)
    following: dict[str, list[str]] = defaultdict(list)
    for before, after in [(link.before, link.after) for link in instance.links] + [
        (dependency.before, dependency.after) for dependency in instance.dependencies
    ]:
        pending[after] += 1
        following[before].append(after)
    free = [position[step_id] for step_id, count in pending.items() if count == 0]
    heapq.heapify(free)
    order: dict[str, int] = {}
    while free:
        step_id = instance.steps[heapq.heappop(free)].id
        order[step_id] = len(order)
        for after in following[step_id]:
            pending[after] -= 1
            if pending[after] == 0:
                heapq.heappush(free, position[after])
    if len(order) < len(position):
        raise RuntimeError("le plan a une boucle : check_size la refuse avant")
    return order


class _Generator:
    def __init__(
        self,
        instance: Instance,
        trees: dict[str, dict[str, range]],
        restricted_to: frozenset[int] | None,
        attempt_limit: int,
        preheats: dict[str, _Group],
    ) -> None:
        self._steps = {step.id: step for step in instance.steps}
        self._incoming = {link.after: link for link in instance.links}
        self._waits_for: dict[str, list[str]] = defaultdict(list)
        self._served: dict[str, list[str]] = defaultdict(list)
        for dependency in instance.dependencies:
            self._waits_for[dependency.after].append(dependency.before)
            self._served[dependency.before].append(dependency.after)
        self._reach = _reach(instance)
        self._offsets = {
            root: {offset for span in offsets.values() for offset in span} for root, offsets in trees.items()
        }
        # Un préchauffage attaché se pose après le plat qui l'attend : le plat lui laisse au moins sa durée.
        self._preheats = preheats
        self._preheat_of_root = {group.roots[0]: heat for heat, group in preheats.items()}
        self._lead = {
            heat: trees[group.roots[0]][heat].start + self._steps[heat].duration
            for heat, group in preheats.items()
        }
        self._capacities = instance.appliances
        self._attempt_limit = attempt_limit
        self.attempts = 0
        self._pins = {pin.step: pin.cook for pin in instance.pins}
        self._assignable = [cook for cook in instance.cooks if restricted_to is None or cook in restricted_to]
        longest = max((step.duration for step in instance.steps), default=0)
        self._by_cook = {cook: _Occupation(longest) for cook in instance.cooks}
        self._by_appliance: dict[str, _Occupation] = defaultdict(lambda: _Occupation(longest))
        self.placed: dict[str, Placement] = {}

    def with_preheats(self, group: _Group) -> tuple[str, ...]:
        """Les étapes du groupe, chaque préchauffage qu'il attend encore juste après la première étape qui
        l'attend : posé une fois son plat posé, il se cale au plus tard avant lui."""
        steps: list[str] = []
        for step_id in group.steps:
            steps.append(step_id)
            for before in self._waits_for[step_id]:
                if before in self._preheats and before not in self.placed and before not in steps:
                    steps += self._preheats[before].steps
        return tuple(steps)

    def serves_a_lone_preheat(self, group: _Group) -> bool:
        """Le groupe attend un préchauffage posé qui ne précède encore aucun plat, celui en cours d'un
        recalcul : il passe d'abord, aucun plat d'une autre température ne pouvant passer avant le sien."""
        return any(
            before in self.placed
            and self._steps[before].label_code == PREHEAT
            and not any(dish in self.placed for dish in self._served[before])
            for step_id in group.steps
            for before in self._waits_for[step_id]
        )

    def place(self, steps: tuple[str, ...]) -> bool:
        """Pose `steps` dans l'ordre en essayant chaque début et chaque cuisinier ; défait ce qui échoue."""
        if not steps:
            return True
        if steps[0] in self._preheat_of_root:
            return self._place_preheat_first(steps)
        return self._place_first(steps)

    def _place_first(self, steps: tuple[str, ...]) -> bool:
        step = self._steps[steps[0]]
        link = self._incoming.get(step.id)
        if step.id in self._preheat_of_root:
            starts: Iterable[int] = self._latest_first(step.id)
        elif link is None:
            starts = self._root_starts(step.id)
        else:
            parent_end = self.placed[link.before].end
            starts = range(max(parent_end, self._lower_bound(step.id)), parent_end + link.max_gap + 1)
        if step.id in self._pins:
            starts = [0] if 0 in starts else []
        for start in starts:
            self.attempts += 1
            if self.attempts > self._attempt_limit:
                raise _OutOfAttempts
            end = start + step.duration
            if not self._ends_in_time(step.id, end) or not self._appliance_accepts(step, start, end):
                continue
            for cook in self._free_cooks(step, start, end):
                placement = Placement(step.id, cook, start, end)
                self._reserve(step, placement)
                if self.place(steps[1:]):
                    return True
                self._release(step, placement)
        return False

    def _place_preheat_first(self, steps: tuple[str, ...]) -> bool:
        """Pose un préchauffage attaché à son meilleur créneau, puis la suite, sans essayer ses autres
        créneaux si la suite échoue : elle échoue sans lui, et chacun d'eux multiplierait les essais."""
        own = self._preheats[self._preheat_of_root[steps[0]]].steps
        if not self._place_first(own):
            return False
        if self.place(steps[len(own) :]):
            return True
        for step_id in reversed(own):
            self._release(self._steps[step_id], self.placed[step_id])
        return False

    def _latest_first(self, root: str) -> range:
        """Les débuts d'un préchauffage attaché, du plus tard au plus tôt : sa chauffe finit au plus près du
        plat qui l'attend, déjà posé."""
        heat = self._preheat_of_root[root]
        deadline = min(self.placed[dish].start for dish in self._served[heat] if dish in self.placed)
        return range(deadline - self._lead[heat], self._earliest(root) - 1, -1)

    def _ends_in_time(self, step_id: str, end: int) -> bool:
        return all(self.placed[after].start >= end for after in self._served[step_id] if after in self.placed)

    def _root_starts(self, root: str) -> list[int]:
        """Les débuts à essayer pour un bloc. Posable à une minute, il l'est à la précédente, sauf si une de
        ses étapes passerait avant une fin déjà posée, dans les cinq minutes qui suivent un plat du four, au
        début d'un plat qui la séparait d'un plat éloigné, ou si un préchauffage qu'il attend n'avait plus
        de place après une fin : son plus tôt début est l'instant où il est prêt, ou aligne une
        de ses étapes sur un de ces points."""
        ready = self._earliest(root)
        dishes = self._dishes()
        ends = {placement.end for placement in self.placed.values()}
        # Un préchauffage attendu se pose après le bloc, au plus tard : sa chauffe finit au début du plat,
        # ou son allumage, aux mains, finit au début d'une étape du bloc.
        waited = {
            before
            for step_id in self._reach[root]
            for before in self._waits_for[step_id]
            if before in self._lead and before not in self.placed
        }
        shifts = {self._lead[heat] for heat in waited} | {
            self._lead[heat] - self._steps[heat].duration for heat in waited
        }
        points = ends | {end + shift for end in ends | {0} for shift in shifts}
        points |= {placement.end + OVEN_CHANGE_MINUTES for placement in dishes}
        points |= {placement.start + 1 for placement in dishes}
        starts = {ready} | {point - offset for point in points for offset in self._offsets[root]}
        return sorted(start for start in starts if start >= self._lower_bound(root))

    def _lower_bound(self, step_id: str) -> int:
        """Le plus tôt début d'une étape qui laisse à chacune des étapes liées après elle le temps d'attendre
        ce qu'elle attend : un début plus tôt échouerait plus loin, après des essais sans nombre quand
        l'attente est longue, derrière un préchauffage déjà posé tard par exemple."""
        return max(self._earliest(after) - distance for after, distance in self._reach[step_id].items())

    def _earliest(self, step_id: str) -> int:
        """Le plus tôt début d'une étape, d'après ce qu'elle attend de déjà posé et les préchauffages
        attachés qui se poseront avant elle."""
        return max(
            (
                self.placed[before].end if before in self.placed else self._lead[before]
                for before in self._waits_for[step_id]
                if before in self.placed or before in self._lead
            ),
            default=0,
        )

    def _free_cooks(self, step: Step, start: int, end: int) -> Sequence[int | None]:
        """Les cuisiniers libres, le moins occupé d'abord ; personne pour une étape « sans toi ». Une étape
        épinglée ne va qu'à son cuisinier, même hors de `restricted_to`."""
        if step.nature is StepNature.ALONE:
            return (None,)
        candidates: Sequence[int] = self._assignable
        if step.id in self._pins:
            pinned = self._pins[step.id]
            candidates = [pinned] if pinned is not None and pinned in self._by_cook else []
        free = [cook for cook in candidates if not self._by_cook[cook].overlapping(start, end)]
        return sorted(free, key=lambda cook: (self._by_cook[cook].minutes, cook))

    def _appliance_accepts(self, step: Step, start: int, end: int) -> bool:
        if step.appliance is None:
            return True
        capacity = self._capacities.get(step.appliance)
        if capacity is None:
            return False
        overlapping = self._by_appliance[step.appliance].overlapping(start, end)
        # La charge ne monte qu'au début d'une étape : il suffit de la mesurer à ces instants.
        for instant in {start} | {p.start for p in overlapping if p.start > start}:
            taken = sum(self._steps[p.step].places for p in overlapping if p.start <= instant < p.end)
            if taken + step.places > capacity:
                return False
        if oven_temperature(step) is None:
            return True
        if any(self._temperature_gap(step, p) > TEMPERATURE_GROUP_GAP for p in overlapping):
            return False
        candidate = Placement(step.id, None, start, end)
        if _is_dish(step) and not self._keeps_oven_changes(candidate):
            return False
        return self._keeps_preheats(step, candidate)

    def _keeps_preheats(self, step: Step, candidate: Placement) -> bool:
        """Un préchauffage règle le four pour le premier plat qui commence après lui : un plat éloigné ne
        passe pas devant celui qu'il sert, et un préchauffage ne se pose pas devant un plat éloigné."""
        dishes = self._dishes()
        if _is_dish(step):
            dishes.append(candidate)
            preheats = [p for p in self._by_appliance[OVEN] if self._steps[p.step].label_code == PREHEAT]
        elif step.label_code == PREHEAT:
            preheats = [candidate]
        else:
            return True
        for preheat in preheats:
            following = [dish for dish in dishes if dish.start >= preheat.start]
            first_start = min((dish.start for dish in following), default=None)
            if any(
                dish.start == first_start
                and self._temperature_gap(self._steps[preheat.step], dish) > TEMPERATURE_GROUP_GAP
                for dish in following
            ):
                return False
        return True

    def _keeps_oven_changes(self, candidate: Placement) -> bool:
        dishes = [*self._dishes(), candidate]
        for other in dishes[:-1]:
            if other.end <= candidate.start and self._too_close(other, candidate, dishes):
                return False
            if candidate.end <= other.start and self._too_close(candidate, other, dishes):
                return False
        return True

    def _too_close(self, earlier: Placement, later: Placement, dishes: list[Placement]) -> bool:
        """Deux plats éloignés en température, à moins de 5 minutes l'un de l'autre, se gênent dès que l'un
        est le voisin de l'autre pour `validate` : sauf si un plat finit entre eux et un plat y commence."""
        if later.start - earlier.end >= OVEN_CHANGE_MINUTES:
            return False
        if self._temperature_gap(self._steps[earlier.step], later) <= OVEN_CHANGE_DEGREES:
            return False
        ends_between = any(earlier.end < dish.end <= later.start for dish in dishes)
        starts_between = any(earlier.end <= dish.start < later.start for dish in dishes)
        return not (ends_between and starts_between)

    def _temperature_gap(self, step: Step, placement: Placement) -> int:
        own, other = oven_temperature(step), oven_temperature(self._steps[placement.step])
        if own is None or other is None:
            return 0
        return abs(own - other)

    def _dishes(self) -> list[Placement]:
        return [p for p in self._by_appliance[OVEN] if _is_dish(self._steps[p.step])]

    def _reserve(self, step: Step, placement: Placement) -> None:
        self.placed[step.id] = placement
        if placement.cook is not None:
            self._by_cook[placement.cook].add(placement)
        if step.appliance is not None:
            self._by_appliance[step.appliance].add(placement)

    def _release(self, step: Step, placement: Placement) -> None:
        del self.placed[step.id]
        if placement.cook is not None:
            self._by_cook[placement.cook].remove(placement)
        if step.appliance is not None:
            self._by_appliance[step.appliance].remove(placement)


class _Occupation:
    """Les étapes posées sur un cuisinier ou un appareil, triées par début : chercher celles qui chevauchent
    un créneau ne lit que celles qui commencent moins d'une plus longue étape avant lui."""

    def __init__(self, longest: int) -> None:
        self._longest = longest
        self._starts: list[int] = []
        self._placements: list[Placement] = []
        self.minutes = 0

    def __iter__(self) -> Iterator[Placement]:
        return iter(self._placements)

    def overlapping(self, start: int, end: int) -> list[Placement]:
        low = bisect.bisect_right(self._starts, start - self._longest)
        high = bisect.bisect_left(self._starts, end)
        return [placement for placement in self._placements[low:high] if placement.end > start]

    def add(self, placement: Placement) -> None:
        index = bisect.bisect_right(self._starts, placement.start)
        self._starts.insert(index, placement.start)
        self._placements.insert(index, placement)
        self.minutes += placement.end - placement.start

    def remove(self, placement: Placement) -> None:
        index = self._placements.index(placement, bisect.bisect_left(self._starts, placement.start))
        del self._starts[index]
        del self._placements[index]
        self.minutes -= placement.end - placement.start


def _is_dish(step: Step) -> bool:
    """Un plat : une étape de recette au four, à température ; le préchauffage n'en est pas un."""
    return step.appliance == OVEN and step.temperature is not None and step.label_code is None
