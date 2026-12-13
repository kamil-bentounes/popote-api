"""Un tour de l'assistant avec un graphe d'essai, dans le processus du test ou dans un processus à lui.

En script : `python _tour_d_essai.py <tour|meurt> <foyer> <personne> <fil> <tour> <texte>`, la base dans
`DSN_DU_TOUR`. `tour` joue un tour complet et imprime les messages de l'état en JSON ; `meurt` ouvre le tour
et tue le processus au second nœud, après que le premier a écrit.
"""

import asyncio
import hashlib
import json
import operator
import os
import signal
import sys
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from popote_api.ia import fil
from popote_api.ia.memoire import Generation, Memory
from popote_api.infra.db import Base

INTERRUPTED = "[interrompu] "


class State(TypedDict):
    messages: Annotated[list[str], operator.add]


@dataclass(frozen=True, slots=True)
class Session:
    """L'identité du tour, telle que la session la donne : hors de l'état."""

    person: UUID
    household: UUID


def build_graph(memory: Memory, *, dies: bool = False) -> Any:
    async def note(_state: State) -> State:
        return {"messages": ["noté"]}

    async def reply(state: State) -> State:
        if dies:
            os.kill(os.getpid(), signal.SIGKILL)
        return {"messages": [f"réponse {len(state['messages'])}"]}

    graph = StateGraph(State, context_schema=Session)
    graph.add_node("note", note)
    graph.add_node("reply", reply)
    graph.add_edge(START, "note")
    graph.add_edge("note", "reply")
    graph.add_edge("reply", END)
    return graph.compile(checkpointer=memory.saver)


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def open_turn(
    base: Base, memory: Memory, household: UUID, person: UUID, thread: UUID, turn: UUID, text: str
) -> fil.Turn:
    opened = await fil.open_turn(
        base,
        memory,
        household=household,
        person=person,
        thread=thread,
        turn=turn,
        fingerprint=fingerprint(text),
        text=text,
    )
    assert isinstance(opened, fil.Turn)
    return opened


async def run(memory: Memory, opened: fil.Turn, text: str, *, dies: bool = False) -> None:
    resumed = [INTERRUPTED + opened.resumed_text] if opened.resumed_text else []
    graph = build_graph(memory, dies=dies)
    stream = memory.stream(
        graph,
        {"messages": [*resumed, text]},
        opened.generation,
        context=Session(opened.person, opened.household),
    )
    async for _ in stream:
        pass


async def play_turn(
    base: Base, memory: Memory, household: UUID, person: UUID, thread: UUID, turn: UUID, text: str
) -> fil.Turn:
    opened = await open_turn(base, memory, household, person, thread, turn, text)
    await run(memory, opened, text)
    await fil.finish_turn(base, memory, opened, issue="repondu", response={"texte": f"réponse à {text}"})
    return opened


async def messages(memory: Memory, generation: Generation) -> list[str]:
    found = await memory.saver.aget_tuple({"configurable": {"thread_id": generation.thread_id}})
    assert found is not None
    return list(found.checkpoint["channel_values"]["messages"])


async def main(phase: str, household: UUID, person: UUID, thread: UUID, turn: UUID, text: str) -> None:
    base = Base.depuis_dsn(os.environ["DSN_DU_TOUR"], None)
    await base.ouvre()
    try:
        memory = Memory.of(base)
        if phase == "meurt":
            await run(
                memory, await open_turn(base, memory, household, person, thread, turn, text), text, dies=True
            )
            return
        opened = await play_turn(base, memory, household, person, thread, turn, text)
        print(
            json.dumps(
                {
                    "generation": opened.generation.number,
                    "messages": await messages(memory, opened.generation),
                }
            )
        )
    finally:
        await base.ferme()


if __name__ == "__main__":
    phase, *identifiers, text = sys.argv[1:]
    household, person, thread, turn = (UUID(value) for value in identifiers)
    asyncio.run(main(phase, household, person, thread, turn, text))
