"""Le vocabulaire d'une dictée (plan socle 0.6, J1) : les aliments que le foyer note le plus, pour que le
modèle entende « skyr » ou « tempeh » plutôt qu'un mot voisin.

Lu sous la RLS de la personne : seuls les aliments de son foyer. Un libellé qui nomme un membre (« gâteau de
Léa »), une adresse ou un identifiant ne part pas : le client gardé refuserait toute la dictée.
"""

from typing import Final
from uuid import UUID

from popote_api.ia.charge import forbidden_kinds
from popote_api.infra.db import Curseur

MAX_WORDS: Final = 100

_MOST_NOTED = (
    "select a.label from public.aliment a"
    " left join public.meal_extra e on e.aliment_id = a.id and e.household_id = a.household_id"
    " where a.household_id = %s"
    " group by a.id, a.label"
    " order by count(e.id) desc, a.label"
    " limit %s"
)


async def household_vocabulary(
    cursor: Curseur, household: UUID, member_names: tuple[str, ...]
) -> tuple[str, ...]:
    """Au plus `MAX_WORDS` libellés, le plus noté d'abord."""
    await cursor.execute(_MOST_NOTED, (household, MAX_WORDS))
    labels = [row["label"] for row in await cursor.fetchall()]
    return tuple(label for label in labels if not forbidden_kinds([label], member_names))
