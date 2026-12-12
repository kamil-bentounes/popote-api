"""L'oracle des ordres : le meilleur `leave` que le générateur atteint, sur toutes ses listes de priorité et
tous les choix de fusions.

Le générateur pose toujours le groupe prêt le plus prioritaire : chaque liste de priorité revient à un ordre
de pose des blocs qui respecte leurs dépendances, et il suffit d'essayer ces ordres-là. Réservé aux cas qui
en ont peu : au plus 8 blocs, ou des recettes dont les blocs se suivent, comme l'exemple de la spec.
"""

from collections import defaultdict
from collections.abc import Iterator

from _plan_exact_grid import all_merges

from popote_api.domain.plan.generator import generate
from popote_api.domain.plan.model import Instance


def exact_orders(instance: Instance) -> int | None:
    """Le plus petit `leave` d'un plan du générateur ; None s'il n'en rend aucun."""
    leaves = [
        max((placement.end for placement in plan.placements if placement.cook is not None), default=0)
        for merged in all_merges(instance)
        for order in _block_orders(merged)
        if (plan := generate(merged, order)) is not None
    ]
    return min(leaves, default=None)


def blocks(instance: Instance) -> dict[str, str]:
    """Le bloc de chaque étape, par sa racine : l'étape sans lien entrant au bout de ses liens."""
    parent = {link.after: link.before for link in instance.links}
    root_of = {}
    for step in instance.steps:
        root = step.id
        while root in parent:
            root = parent[root]
        root_of[step.id] = root
    return root_of


def _block_orders(instance: Instance) -> Iterator[list[str]]:
    """Chaque ordre des racines où un bloc vient après ceux qu'il attend ; des blocs qui s'attendent l'un
    l'autre sont posés d'un coup par le générateur et ne comptent que pour un."""
    root_of = blocks(instance)
    waits: dict[str, set[str]] = defaultdict(set)
    for dependency in instance.dependencies:
        if root_of[dependency.before] != root_of[dependency.after]:
            waits[root_of[dependency.after]].add(root_of[dependency.before])
    reach = {root: _reachable(root, waits) for root in set(root_of.values())}
    # Un représentant par groupe de blocs mutuellement dépendants : le plus petit identifiant.
    group = {root: min({root} | {other for other in reach[root] if root in reach[other]}) for root in reach}
    needs = {
        group[root]: {group[other] for other in reach[root]} - {group[root]}
        for root in reach
        if group[root] == root
    }

    def extend(order: list[str]) -> Iterator[list[str]]:
        if len(order) == len(needs):
            yield list(order)
            return
        for root in sorted(needs):
            if root not in order and needs[root] <= set(order):
                order.append(root)
                yield from extend(order)
                order.pop()

    yield from extend([])


def _reachable(start: str, waits: dict[str, set[str]]) -> set[str]:
    """Les blocs que `start` attend, de proche en proche."""
    seen: set[str] = set()
    pending = [start]
    while pending:
        for before in waits[pending.pop()]:
            if before not in seen:
                seen.add(before)
                pending.append(before)
    return seen
