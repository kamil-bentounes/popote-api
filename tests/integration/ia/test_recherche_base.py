"""La mesure du texte intégral (I23) passe par `public.ia_lit_recettes` sur le catalogue posé dans une
transaction jamais validée : la base n'en garde rien, et une recette qu'elle avait déjà arrête la mesure dès
qu'elle paraît."""

from uuid import uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN

from popote_api.ia.evals.recherche.corpus import Recipe
from popote_api.ia.evals.recherche.fts import SERVINGS, ForeignRecipeError, FullTextSearch

pytestmark = pytest.mark.integration


def _recipe(title: str) -> Recipe:
    return Recipe(id=str(uuid4()), title=title, ingredients=())


async def test_le_texte_integral_classe_le_catalogue_mesure_sans_le_garder() -> None:
    # Des titres qu'aucune autre recette de la base ne porte : le classement ne dépend que d'eux.
    near, far = _recipe("Tarte zorglubienne aux quetsches"), _recipe("Zorglubade de pommes de terre")

    async with FullTextSearch.over(DSN_ADMIN, [near, far]) as full_text:
        assert (await full_text.search("tarte zorglubienne"))[0] == near.id
        assert await full_text.search("blanquette xylophonique") == []

    with psycopg.connect(DSN_ADMIN) as connection:
        kept = connection.execute(
            "select count(*) from public.recipe where id = any(%s::uuid[])", ([near.id, far.id],)
        ).fetchone()
    assert kept == (0,)


async def test_une_recette_hors_du_catalogue_mesure_arrete_la_mesure() -> None:
    measured, foreign = _recipe("Clafoutis zorglubien"), _recipe("Clafoutis zorglubien aux cerises")

    async with await psycopg.AsyncConnection.connect(DSN_ADMIN) as connection:
        try:
            await connection.execute(
                "insert into public.recipe (id, title, yield_servings) values (%s, %s, %s), (%s, %s, %s)",
                (measured.id, measured.title, SERVINGS, foreign.id, foreign.title, SERVINGS),
            )
            with pytest.raises(ForeignRecipeError, match="1 recette"):
                await FullTextSearch(connection, [measured.id]).search("clafoutis zorglubien")
        finally:
            await connection.rollback()
