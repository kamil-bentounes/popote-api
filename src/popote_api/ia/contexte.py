"""Le contexte du foyer d'un tour (plan 0.5 IA, I7b) : une lecture, `public.ia_lit_contexte()` (0320), à
chaque tour et sous la session de la personne ; aucun cache, qui survivrait à un changement de foyer.

La lecture rend la journée de la personne et les plats du frigo qui périment ; on en garde une projection en
liste blanche, sans identifiant, délimitée comme donnée et tenue dans environ 700 jetons.
"""

from typing import Final, Self
from uuid import UUID

from popote_api.ia.charge import Projection, Provenance
from popote_api.ia.outils.lecture import Data, Day, fit
from popote_api.ia.outils.outil import Limits
from popote_api.infra.db import Base

CONTEXT_LIMITS: Final = Limits(rows=5, tokens=700)


class ExpiringDish(Projection):
    provenance = Provenance.HOUSEHOLD

    dish: str
    portions: int
    taken_out: bool
    days_left: int


class Expiring(Projection):
    """Les plats du frigo à manger aujourd'hui ou demain ; `total` compte ceux laissés de côté."""

    provenance = Provenance.HOUSEHOLD

    dishes: tuple[ExpiringDish, ...]
    total: int

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        return cls(
            dishes=tuple(
                ExpiringDish(
                    dish=dish["dish"],
                    portions=dish["portions"],
                    taken_out=dish["taken_out"],
                    days_left=dish["days_left"],
                )
                for dish in data["expiring"][:rows]
            ),
            total=data["expiring_total"],
        )


async def read_household_context(base: Base, person: UUID) -> str:
    async with base.personne(person) as cursor:
        await cursor.execute("select public.ia_lit_contexte() as result")
        row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("une lecture de l'assistant rend toujours une ligne")
    data = row["result"]
    return fit(lambda rows: (Day.of(data["today"], rows), Expiring.of(data, rows)), CONTEXT_LIMITS).content
