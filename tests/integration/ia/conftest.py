from collections.abc import AsyncIterator

import pytest
from _connexions import DSN_API
from _ia import settings  # noqa: F401  # fixture reprise du module partagé

from popote_api.infra.db import TAILLE_MAX_GRAPHE, Base, Pool, cree_pool


@pytest.fixture
async def base(pools: tuple[Pool, Pool]) -> AsyncIterator[Base]:
    """La `Base` de l'application avec son troisième pool, celui des points de contrôle."""
    graph = cree_pool(DSN_API, TAILLE_MAX_GRAPHE)
    await graph.open(wait=False)
    try:
        yield Base(*pools, graphe=graph)
    finally:
        await graph.close()
