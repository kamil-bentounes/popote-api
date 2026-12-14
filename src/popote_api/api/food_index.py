"""L'index des aliments, gardé tant que le référentiel ne change pas.

Le bâtir coûte environ 0,3 s de calcul qui bloque la boucle de l'application : rebâti à chaque lecture, il
retenait toutes les autres requêtes, et leurs connexions avec, jusqu'à vider le pool (`503`). L'empreinte,
calculée par la base, coûte quelques millisecondes et ne transfère qu'une ligne.
"""

from typing import Final, LiteralString

from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood
from popote_api.infra.db import Curseur

FINGERPRINT: Final[LiteralString] = (
    "select md5(string_agg(id::text || ' ' || state || ' ' || name, ',' order by id)) as fingerprint"
    " from public.food"
)
FOODS: Final[LiteralString] = "select id, name, state from public.food"


class FoodIndexes:
    """Le dernier index bâti et l'empreinte du référentiel qu'il couvre."""

    def __init__(self) -> None:
        self._built: tuple[str | None, FoodIndex] | None = None

    async def current(self, cursor: Curseur) -> FoodIndex:
        await cursor.execute(FINGERPRINT)
        row = await cursor.fetchone()
        fingerprint = None if row is None else row["fingerprint"]
        if self._built is not None and self._built[0] == fingerprint:
            return self._built[1]
        await cursor.execute(FOODS)
        foods = [IndexedFood(row["id"], row["name"], row["state"]) for row in await cursor.fetchall()]
        # Rien n'attend entre ce contrôle et la mise en cache : les lectures concurrentes qui ont manqué le
        # même référentiel reprennent celui que la première vient de bâtir au lieu de le rebâtir.
        if self._built is not None and self._built[0] == fingerprint:
            return self._built[1]
        index = FoodIndex(foods)
        self._built = (fingerprint, index)
        return index


FOOD_INDEXES: Final = FoodIndexes()
