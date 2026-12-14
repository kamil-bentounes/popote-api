"""La mémoire d'état de l'assistant : les points de contrôle de LangGraph, sur le pool à part `Base.graphe()`.

`AsyncPostgresSaver` écrit dans nos tables (migration 0317) et n'y crée rien. Ce pool n'emprunte aucune
identité : l'appartenance d'un fil est prouvée par `ia_fil` (`fil.py`), et le `thread_id`
(`<ia_fil.id>.<génération>`) est construit par le serveur, jamais reçu du client. L'identité passe par
`context=`, que LangGraph ne garde ni dans l'état ni dans `checkpoints.metadata`.

La sérialisation est stricte : un type hors de la liste blanche de LangGraph revient en dictionnaire, jamais
en objet ; l'état ne porte que des types simples. `LANGGRAPH_STRICT_MSGPACK` (lue à l'import, posée par le
`Dockerfile`) couvre ce que LangGraph sérialise hors de ce saver.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Final, Self
from uuid import UUID

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.pregel import Pregel
from langgraph.types import StateSnapshot
from langgraph.typing import ContextT
from psycopg.errors import DeadlockDetected, SerializationFailure

from popote_api.infra.db import Base, Pool

# L'élagage tourne en `REPEATABLE READ` : une purge qui touche le fil au même moment le fait échouer.
PRUNE_ATTEMPTS: Final = 3


@dataclass(frozen=True, slots=True)
class Generation:
    """Une génération d'un fil, un `thread_id` du saver : une mort en plein tour fait passer à la suivante."""

    thread: UUID
    number: int

    @property
    def thread_id(self) -> str:
        return f"{self.thread}.{self.number}"


def _configurable(generation: Generation, checkpoint: UUID | None = None) -> dict[str, Any]:
    """Un point de contrôle de la racine du graphe ; sans `checkpoint`, le dernier de la génération."""
    configurable: dict[str, Any] = {"thread_id": generation.thread_id, "checkpoint_ns": ""}
    if checkpoint is not None:
        configurable["checkpoint_id"] = str(checkpoint)
    return configurable


class Memory:
    """Une par tour : le saver sérialise ses accès derrière un verrou à lui, partagé il ferait attendre les
    tours les uns derrière les autres."""

    def __init__(self, pool: Pool) -> None:
        self.saver = AsyncPostgresSaver(pool, serde=JsonPlusSerializer(allowed_msgpack_modules=None))

    @classmethod
    def of(cls, base: Base) -> Self:
        return cls(base.graphe())

    def stream(
        self,
        graph: Pregel[Any, ContextT, Any, Any],
        graph_input: Any,
        generation: Generation,
        *,
        context: ContextT,
    ) -> AsyncIterator[Any]:
        """Le seul chemin qui fait tourner un graphe. `context` porte l'identité du tour, hors de l'état.
        Les événements `tasks` disent le départ et la fin de chaque nœud : le chemin du tour (`chemin.py`).
        `durability="sync"` : chaque pas est en base avant le suivant (le défaut l'écrit pendant le pas
        suivant, un conteneur tué en perdrait un)."""
        return graph.astream(
            graph_input,
            {"configurable": {"thread_id": generation.thread_id}},
            context=context,
            stream_mode=["custom", "updates", "tasks"],
            subgraphs=True,
            durability="sync",
        )

    async def snapshot(self, graph: Pregel[Any, Any, Any, Any], generation: Generation) -> StateSnapshot:
        """Où en est le graphe dans la génération : `next`, le nœud qui attend (`valider`), et son état."""
        return await graph.aget_state({"configurable": {"thread_id": generation.thread_id}})

    async def last_point(self, generation: Generation) -> UUID:
        """Le dernier point de contrôle de la génération : à la fin d'un tour, son point complet."""
        found = await self.saver.aget_tuple({"configurable": _configurable(generation)})
        if found is None:
            raise LookupError(f"la génération {generation.thread_id} n'a aucun point de contrôle")
        return UUID(found.checkpoint["id"])

    async def values_at(self, generation: Generation, point: UUID) -> dict[str, Any]:
        """L'état du graphe à ce point ; `LookupError` si l'élagage d'un tour suivant l'a effacé."""
        found = await self.saver.aget_tuple({"configurable": _configurable(generation, point)})
        if found is None:
            raise LookupError(f"le point {point} de {generation.thread_id} a disparu")
        values: dict[str, Any] = found.checkpoint["channel_values"]
        return values

    async def seed(self, generation: Generation, source: Generation, point: UUID) -> None:
        """La génération ouverte après une mort repart du dernier point complet, recopié tel quel."""
        found = await self.saver.aget_tuple({"configurable": _configurable(source, point)})
        if found is None:
            raise LookupError(f"le point complet {point} de {source.thread_id} a disparu")
        checkpoint = found.checkpoint
        await self.saver.aput(
            {"configurable": _configurable(generation)},
            checkpoint,
            found.metadata,
            checkpoint["channel_versions"],
        )

    async def prune(self, generation: Generation) -> None:
        """Ne garde de la génération que son dernier point et efface les générations antérieures.

        Appelée à l'ouverture d'un tour, sous son bail, quand le tour précédent de la même génération est
        complet : le dernier point est alors celui que `ia_fil.dernier_point_complet` désigne, et rien d'autre
        n'écrit dans la génération. Élaguer juste après la fermeture laisserait un tour suivant écrire entre
        les deux ; élaguer après un tour coupé effacerait le point dont la génération suivante repart.
        """
        older = [Generation(generation.thread, number).thread_id for number in range(generation.number)]
        for attempt in range(1, PRUNE_ATTEMPTS + 1):
            try:
                if older:
                    await self.saver.aprune(older, strategy="delete")
                await self.saver.aprune([generation.thread_id], strategy="keep_latest")
                return
            except (SerializationFailure, DeadlockDetected):
                if attempt == PRUNE_ATTEMPTS:
                    raise
