"""Les routes sont bâties au démarrage du cycle de vie, pas par la première requête.

FastAPI bâtit les routes d'un routeur inclus (modèles, dépendances, validateurs) à la première requête qui le
parcourt : plus d'une seconde de calcul sur un poste, la boucle bloquée. Au quota de l'essai (280 mvCPU),
une instance neuve faisait attendre ses 25 premières lectures de recettes 4,4 s au p95, contre 0,8 s une
fois bâties.
"""

import time

import httpx
from _commun import reglages

from popote_api.main import create_app

# Un chemin qu'aucune route ne prend : la requête parcourt tous les routeurs inclus.
UNKNOWN_PATH = "/api/v1/route-introuvable"


async def request_cpu(client: httpx.AsyncClient) -> float:
    start = time.process_time()
    response = await client.get(UNKNOWN_PATH)
    assert response.status_code in {401, 404}, response.text
    return time.process_time() - start


async def test_the_first_request_costs_what_the_next_one_costs() -> None:
    app = create_app(reglages("local"))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        first = await request_cpu(client)
        next_one = await request_cpu(client)

    # Bâtir les routes coûte des centaines de fois une requête : la marge absorbe le bruit de la mesure.
    assert first < 5 * next_one + 0.05, (first, next_one)
