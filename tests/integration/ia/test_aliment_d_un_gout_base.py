"""L'aliment qu'un goût retient (`proposer_fait`) est le premier de `reference` dans `public.ia_lit_aliment` :
l'aliment que le nom désigne, jamais un plat qui le contient (« je n'aime pas les champignons » retenait
« Champignons à la grecque »). Aliments inventés, posés dans une transaction jamais validée : la base n'en
garde rien, et aucun aliment du référentiel ne porte leur nom."""

from collections.abc import AsyncIterator

import psycopg
import pytest
from _connexions import DSN_ADMIN
from psycopg.rows import DictRow, dict_row

pytestmark = pytest.mark.integration

INVENTED: str = """
    insert into public.food (source, source_code, name)
    select 'ciqual', 'essai-' || gen_random_uuid(), name from unnest(%s::text[]) as name
"""


@pytest.fixture
async def connection() -> AsyncIterator[psycopg.AsyncConnection[DictRow]]:
    async with await psycopg.AsyncConnection.connect(DSN_ADMIN, row_factory=dict_row) as connection:
        try:
            yield connection
        finally:
            await connection.rollback()


@pytest.mark.parametrize(
    ("foods", "said", "expected"),
    [
        (["Assiette de zorglons", "Zorglons à la grecque", "Zorglon, cru"], "zorglons", "Zorglon, cru"),
        (["Zorglons à la grecque", "Zorglon, cru"], "les zorglons", "Zorglon, cru"),
        (
            ["Zorglon, cèpe, cru", "Zorglon, tout type, cru", "Zorglon, tout type, appertisé, égoutté"],
            "zorglon",
            "Zorglon, tout type, cru",
        ),
        (["Tourte aux zorglons", "Zorglons de mer, cuits"], "zorglons", "Zorglons de mer, cuits"),
        (["Zorglon, coulis (purée de zorglons mi-réduite)", "Zorglon, cru"], "zorglons", "Zorglon, cru"),
    ],
    ids=["pas-le-plat", "sans-l-article", "le-plus-general", "qui-commence-par-lui", "le-plus-court"],
)
async def test_un_gout_retient_l_aliment_que_le_nom_designe(
    connection: psycopg.AsyncConnection[DictRow], foods: list[str], said: str, expected: str
) -> None:
    await connection.execute(INVENTED, (foods,))

    cursor = await connection.execute("select public.ia_lit_aliment(%s) as result", (said,))
    row = await cursor.fetchone()

    assert row is not None
    assert row["result"]["reference"][0]["name"] == expected
