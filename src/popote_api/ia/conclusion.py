"""La conclusion d'une validation (plan socle 0.5 IA, I13b2) : reprendre le graphe là où il attend le bloc.

La validation a déjà écrit (`public.ia_valide_le_bloc`) et laissé le fil `conclusion_due`. La conclusion
prend le fil (`fil.take_conclusion`), reprend le nœud `valider` (`Command(resume=…)`), qui relit ce qui s'est
écrit et le dit par un gabarit, sans modèle, puis ferme le fil comme un tour fini. Elle tourne après la
réponse de la validation, que rien n'attend d'elle : en panne ou trop lente, elle rend le fil (`interrompu`)
et le bloc validé reste lisible (`last_block`) ; si le processus meurt, le bail expire et le tour suivant
prend le fil.

Le graphe peut ne plus attendre ce bloc : un message envoyé pendant l'attente a lancé un tour neuf. La
conclusion n'a alors rien à dire et ferme le fil sur son dernier point ; de même sans assistant.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from langgraph.types import Command

from popote_api.ia import fil
from popote_api.ia.assistant import Assistant
from popote_api.ia.graphes.etat import Decision, TurnContext
from popote_api.ia.graphes.parent import VALIDATE
from popote_api.ia.memoire import Memory
from popote_api.infra.db import Base

# Sous le délai de 25 s de la route (`limites.Delai`), qui couvre aussi ce qui suit la réponse.
CONCLUSION_SECONDS = 15.0
_CONCLUDED: Final = "repondu"

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class Validated:
    """Ce que la route sait de la validation à conclure. `context` : celui du tour, une fois le jeton pris."""

    base: Base
    assistant: Assistant | None
    household: UUID
    person: UUID
    thread: UUID
    block: UUID
    decision: Decision
    context: Callable[[UUID], TurnContext]


async def conclude(validated: Validated) -> None:
    """Ne lève jamais : la validation est déjà rendue, et le fil se libère quoi qu'il arrive ici."""
    base = validated.base
    lease: fil.Lease | None = None
    deadline = asyncio.timeout(CONCLUSION_SECONDS)
    try:
        async with deadline:
            memory = Memory.of(base)
            lease = await fil.take_conclusion(
                base,
                memory,
                household=validated.household,
                person=validated.person,
                thread=validated.thread,
            )
            if lease is None:
                return
            if await _resume(validated, memory, lease):
                await fil.finish_conclusion(base, memory, lease)
            else:
                await fil.interrupt_conclusion(base, lease, issue="panne")
    except fil.LeaseLostError:
        # Un tour a repris le fil : il n'y a plus rien à fermer.
        return
    except asyncio.CancelledError:
        if lease is not None:
            await _interrupt_quietly(base, lease, "coupure")
        raise
    except Exception as error:
        expired = isinstance(error, TimeoutError) and deadline.expired()
        # Le message d'une exception peut porter le texte d'un fournisseur : seul son type sort.
        logger.error("Panne de la conclusion d'une validation : %s", type(error).__name__)
        if lease is not None:
            await _interrupt_quietly(base, lease, "delai" if expired else "panne")


async def _resume(validated: Validated, memory: Memory, lease: fil.Lease) -> bool:
    """Vrai si le fil se ferme fini : la conclusion dite, ou rien à dire ; faux si le graphe a échoué."""
    if validated.assistant is None:
        return True
    graph = validated.assistant.thread_graph(validated.base, memory)
    waiting = await memory.snapshot(graph, lease.generation)
    block: dict[str, Any] | None = waiting.values.get("pending_block")
    if waiting.next != (VALIDATE,) or block is None or block["id"] != str(validated.block):
        return True
    resume: Command[Any] = Command(resume={"action": validated.decision, "block_id": str(validated.block)})
    async for _ in memory.stream(graph, resume, lease.generation, context=validated.context(lease.token)):
        pass
    concluded = await memory.snapshot(graph, lease.generation)
    return not concluded.next and concluded.values.get("issue") == _CONCLUDED


async def _interrupt_quietly(base: Base, lease: fil.Lease, issue: str) -> None:
    try:
        await fil.interrupt_conclusion(base, lease, issue=issue)
    except Exception:
        # Le bail expire seul : le fil se libère sans cette fermeture.
        logger.warning("La conclusion coupée (%s) ne s'est pas fermée.", issue, exc_info=True)
