"""Le texte intégral : la recherche même de l'outil `chercher_recettes`, `public.ia_lit_recettes` (texte
intégral français et trigrammes sur le titre), appelée sur le catalogue mesuré.

Le catalogue entre dans `public.recipe` par une transaction qui n'est jamais validée : la base garde ses
lignes, et une recette qu'elle avait déjà ne peut fausser le classement sans paraître dans les résultats, où
elle arrête la mesure. Chaque recette y entre avec un nombre de parts : sans lui, `ia_lit_recettes` tait une
recette du catalogue commun.
"""

from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager

from psycopg import AsyncConnection

from popote_api.ia.evals.recherche.corpus import Recipe

SERVINGS = 4


class ForeignRecipeError(RuntimeError):
    pass


class FullTextSearch:
    def __init__(self, connection: AsyncConnection[tuple[str]], corpus: Collection[str]) -> None:
        self._connection = connection
        self._corpus = frozenset(corpus)

    @classmethod
    @asynccontextmanager
    async def over(cls, dsn: str, corpus: Collection[Recipe]) -> AsyncIterator["FullTextSearch"]:
        async with await AsyncConnection[tuple[str]].connect(dsn) as connection:
            try:
                async with (
                    connection.cursor() as cursor,
                    cursor.copy("copy public.recipe (id, title, yield_servings) from stdin") as copy,
                ):
                    for recipe in corpus:
                        await copy.write_row((recipe.id, recipe.title, SERVINGS))
                yield cls(connection, [recipe.id for recipe in corpus])
            finally:
                await connection.rollback()

    async def search(self, query: str) -> list[str]:
        cursor = await self._connection.execute(
            "select found ->> 'id' from jsonb_array_elements(public.ia_lit_recettes(%s) -> 'recipes')"
            " with ordinality as recipes(found, rank) order by rank",
            (query,),
        )
        ranking = [row[0] for row in await cursor.fetchall()]
        if foreign := len(set(ranking) - self._corpus):
            raise ForeignRecipeError(
                f"{foreign} recette(s) hors du catalogue parmi les résultats : une base sans recette"
            )
        return ranking
