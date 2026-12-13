"""Les fils de l'assistant dans l'export de la personne (plan socle 0.5 IA, I11b).

`public.mon_export_assistant_fils` rend le fil, ses tours et ses blocs ; ses messages et son résumé vivent
dans les points de contrôle, que seule l'API lit. Ils sortent dans le format du contrat (`ThreadMessage`) :
rien de l'état ne sort que ce que ce format nomme.
"""

from typing import Any
from uuid import UUID

from popote_api.ia.memoire import Generation, Memory
from popote_api.infra.db import Curseur
from popote_api.schemas.assistant import ThreadMessage

_LAST_COMPLETE_POINT = (
    "select dernier_point_complet as point, dernier_point_generation as generation"
    " from public.ia_fil where id = %s"
)


async def thread_item(memory: Memory, cursor: Curseur, row: dict[str, Any]) -> dict[str, Any] | None:
    """L'élément exporté d'un fil, avec ses messages ; `None` s'il a été effacé pendant la lecture.

    Un tour qui finit entre la page et la lecture du point peut élaguer ce point : le fil est relu une fois
    (sous la session, comme la page), son nouveau point est complet.
    """
    thread: UUID = row["id"]
    try:
        values = await _values(memory, thread, row)
    except LookupError:
        reread = await _reread(cursor, thread)
        if reread is None:
            return None
        values = await _values(memory, thread, reread)
    item: dict[str, Any] = row["item"]
    return item | {
        "summary": values.get("summary"),
        "messages": [
            ThreadMessage.model_validate(message).model_dump(mode="json")
            for message in [*values.get("earlier", ()), *values.get("messages", ())]
        ],
    }


async def _values(memory: Memory, thread: UUID, row: dict[str, Any]) -> dict[str, Any]:
    """L'état au dernier point complet ; vide pour un fil qui n'a encore fini aucun tour."""
    if row["point"] is None:
        return {}
    return await memory.values_at(Generation(thread, row["generation"]), row["point"])


async def _reread(cursor: Curseur, thread: UUID) -> dict[str, Any] | None:
    await cursor.execute(_LAST_COMPLETE_POINT, (thread,))
    return await cursor.fetchone()
