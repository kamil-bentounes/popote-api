"""Le contexte du foyer d'un tour (plan 0.5 IA, I7b) : une lecture, `public.ia_lit_contexte()` (0320), à
chaque tour et sous la session de la personne ; aucun cache, qui survivrait à un changement de foyer.

La lecture rend la journée de la personne, les plats du frigo qui périment et les 10 faits les plus récents
qu'elle voit (0324, I11d) ; on en garde une projection en liste blanche, sans identifiant, délimitée comme
donnée et tenue dans environ 700 jetons.
"""

from typing import Final, Literal, Self
from uuid import UUID

from popote_api.ia import faits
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


class KnownFact(Projection):
    provenance = Provenance.HOUSEHOLD

    fact: str
    scope: Literal["moi", "foyer"]


class KnownFacts(Projection):
    """Ce que la personne ou le foyer a validé que Popote retienne, le libellé fait par le serveur ; `total`
    compte aussi ceux laissés de côté."""

    provenance = Provenance.HOUSEHOLD

    facts: tuple[KnownFact, ...]
    total: int

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        return cls(
            facts=tuple(
                KnownFact(
                    fact=faits.label(fact["category"], fact["food"] or fact["value"]),
                    scope="moi" if fact["scope"] == "mine" else "foyer",
                )
                # La lecture rend 10 faits au plus, pour 5 lignes des autres listes.
                for fact in data["facts"][: rows * 2]
            ),
            total=data["facts_total"],
        )


async def read_household_context(base: Base, person: UUID) -> str:
    async with base.personne(person) as cursor:
        await cursor.execute("select public.ia_lit_contexte() as result")
        row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("une lecture de l'assistant rend toujours une ligne")
    return household_context(row["result"])


def household_context(data: Data) -> str:
    """La projection de `ia_lit_contexte()`, telle que le modèle la lit."""
    return fit(
        lambda rows: (Day.of(data["today"], rows), Expiring.of(data, rows), KnownFacts.of(data, rows)),
        CONTEXT_LIMITS,
    ).content
