"""L'index des aliments bâti une fois par référentiel : chaque lecture de recette, de ticket ou de liste le
réclame, et le bâtir coûte environ 0,3 s de calcul qui bloque la boucle de l'application.

Les deux appels se font dans une même transaction `repeatable read` : les aliments que les tests voisins
ajoutent en parallèle n'y changent rien.
"""

from collections.abc import AsyncIterator
from uuid import uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN
from psycopg.rows import dict_row

from popote_api.api.food_index import FoodIndexes
from popote_api.domain.recipes.food_recognition import recognize
from popote_api.infra.db import Curseur

pytestmark = pytest.mark.integration


@pytest.fixture
async def snapshot() -> AsyncIterator[Curseur]:
    async with await psycopg.AsyncConnection.connect(DSN_ADMIN, row_factory=dict_row) as connection:
        await connection.set_isolation_level(psycopg.IsolationLevel.REPEATABLE_READ)
        async with connection.cursor() as cursor:
            yield cursor
        await connection.rollback()


async def test_the_index_is_built_once_while_the_foods_stay_the_same(snapshot: Curseur) -> None:
    indexes = FoodIndexes()

    first = await indexes.current(snapshot)

    assert await indexes.current(snapshot) is first


async def test_a_new_food_rebuilds_the_index(snapshot: Curseur) -> None:
    indexes = FoodIndexes()
    first = await indexes.current(snapshot)
    await snapshot.execute(
        "insert into public.food (source, source_code, name) values ('off', %s, 'Zorglubine')",
        (f"test-{uuid4()}",),
    )

    second = await indexes.current(snapshot)

    assert second is not first
    found = recognize("200 g de zorglubine", second)
    assert found is not None
    assert found.candidates[0].name == "Zorglubine"
