"""Le chemin d'un tour de l'assistant (plan des évaluations de l'IA, § 5.2, I14c), lu dans le flux du graphe.

Le mode `tasks` dit quand un nœud part et quand il finit ; chaque nœud qui finit est un pas, rangé dans
l'ordre où il finit, au graphe de la branche qui l'a joué (`fil` à la racine). Le mode `updates` dit quand la
réponse est écrite : le premier mot va au nœud racine qui l'a rendue. Un nœud qui retire des chiffres sans
source le dit par un événement `custom` (`WITHDRAWN`), compté au dernier nœud parti dans sa branche : une
branche joue ses nœuds l'un après l'autre. Rien de l'état du graphe n'est gardé : des noms et des durées.
"""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from popote_api.ia.trace import Step

ROOT_GRAPH: Final = "fil"
# Le plafond du rang d'un pas (migration 0560) : une boucle d'outils sans fin ne remplit pas la trace.
MAX_STEPS: Final = 200
WITHDRAWN: Final = "chiffre_retire"

Namespace = tuple[str, ...]


@dataclass(slots=True)
class _Running:
    namespace: Namespace
    started: float
    withdrawn_numbers: int = 0


class TurnPath:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._started = clock()
        self._running: dict[str, _Running] = {}
        self._rank = 0
        self._answered_by: str | None = None
        self._first_word_ms: int | None = None

    def read(self, namespace: Namespace, mode: str, data: Any) -> Step | None:
        """Le pas qu'un événement du flux achève, s'il en achève un."""
        if not isinstance(data, Mapping):
            return None
        if mode == "tasks":
            return self._task(namespace, data)
        if mode == "updates" and not namespace and self._first_word_ms is None:
            for node, update in data.items():
                if isinstance(update, Mapping) and update.get("answer") is not None:
                    self._answered_by, self._first_word_ms = node, self._elapsed_ms(self._started)
        elif mode == "custom" and data.get("event") == WITHDRAWN:
            running = [task for task in self._running.values() if task.namespace == namespace]
            if running:
                running[-1].withdrawn_numbers += int(data["count"])
        return None

    def _task(self, namespace: Namespace, data: Mapping[str, Any]) -> Step | None:
        task, node = str(data["id"]), str(data["name"])
        if "triggers" in data:
            self._running[task] = _Running(namespace, self._clock())
            return None
        running = self._running.pop(task, None) or _Running(namespace, self._started)
        if self._rank == MAX_STEPS:
            return None
        self._rank += 1
        answered = not namespace and node == self._answered_by
        if answered:
            self._answered_by = None
        return Step(
            rank=self._rank,
            graph=namespace[-1].split(":", 1)[0] if namespace else ROOT_GRAPH,
            node=node,
            duration_ms=self._elapsed_ms(running.started),
            first_word_ms=self._first_word_ms if answered else None,
            withdrawn_numbers=running.withdrawn_numbers,
        )

    def _elapsed_ms(self, since: float) -> int:
        return round((self._clock() - since) * 1000)
