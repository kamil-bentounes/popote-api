"""La limite de l'assistant du foyer (P9, migration 0323) : une lecture de `public.ia_limite()`, qui ne décide
de rien ici. Sous la session de la personne : la fonction ne lit que son foyer (`current_household()`), et
rend Popote au repos sur toute erreur, jamais disponible."""

from dataclasses import dataclass
from typing import Final, LiteralString

from popote_api.infra.db import Curseur
from popote_api.schemas.assistant import AssistantLimit

# `seconds_to_back` à l'horloge de la base, celle qui a fixé `back_at` : un `Retry-After` qui ne dérive pas.
READ: Final[LiteralString] = (
    "select available, mode, cause, back_at, remaining_day_pct, remaining_month_pct, day_back_at,"
    " month_back_at, warn_below_pct,"
    " ceil(extract(epoch from back_at - public.maintenant()))::bigint as seconds_to_back"
    " from public.ia_limite()"
)


@dataclass(frozen=True)
class Reading:
    limit: AssistantLimit
    # Nul avec `back_at` ; jamais sous 1 : un repos ou une fenêtre qui finit après maintenant.
    seconds_to_back: int | None


async def read(cursor: Curseur) -> Reading:
    await cursor.execute(READ)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # une fonction qui rend une table d'une ligne, toujours
    seconds_to_back = row.pop("seconds_to_back")
    return Reading(AssistantLimit.model_validate(row), seconds_to_back)
