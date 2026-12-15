"""Les fixtures des tests contre la base : foyers de test, pools, `Base`. Reprises par les conftest."""

from collections.abc import AsyncIterator, Iterator

import psycopg
import pytest
from _connexions import (
    DSN_ADMIN,
    DSN_API,
    DSN_API_DISTANT,
    DSN_INTERNAL,
    DSN_INTERNAL_DISTANT,
    pose_les_mots_de_passe_locaux,
)
from _fabrique import Fabrique

from popote_api.infra.db import TAILLE_MAX_CONNEXION, TAILLE_MAX_GRAPHE, Base, Pool, cree_pool

# Le projet de la pile locale. `Base` pose `iss` comme PostgREST : `tg_recipe_photo` en tire l'adresse
# publique des photos de plats.
PROJET_LOCAL = "http://127.0.0.1:54321"
ATTENTE_SOUS_CHARGE_S = 10.0


@pytest.fixture(scope="session", autouse=True)
def mots_de_passe_locaux() -> None:
    """Pose les mots de passe locaux, seulement quand aucune adresse distante n'est fournie."""
    if DSN_API_DISTANT or DSN_INTERNAL_DISTANT:
        if not (DSN_API_DISTANT and DSN_INTERNAL_DISTANT):
            pytest.fail("POPOTE_TEST_DSN_API et POPOTE_TEST_DSN_INTERNAL vont ensemble")
        return
    pose_les_mots_de_passe_locaux()


@pytest.fixture
def fabrique() -> Iterator[Fabrique]:
    """Des foyers et des personnes de test ; ils sont retirés à la fin du test, même s'il échoue."""
    with psycopg.connect(DSN_ADMIN, autocommit=True) as admin:
        fabrique = Fabrique(admin)
        try:
            yield fabrique
        finally:
            fabrique.nettoie()


@pytest.fixture
async def pools() -> AsyncIterator[tuple[Pool, Pool]]:
    """Les deux pools, ouverts, tels que l'application les bâtit ; `Base` les enveloppe dans le test.

    Seule l'attente d'une connexion change : sous la charge des tests parallèles, ouvrir la première connexion
    dépasse parfois les 2 s de la production, et le test prendrait un 503 qui n'est pas le sien."""
    api = cree_pool(DSN_API, 5, attente_s=ATTENTE_SOUS_CHARGE_S)
    interne = cree_pool(DSN_INTERNAL, 2, attente_s=ATTENTE_SOUS_CHARGE_S)
    await api.open(wait=False)
    await interne.open(wait=False)
    try:
        yield api, interne
    finally:
        await api.close()
        await interne.close()


@pytest.fixture
async def pool_de_connexion() -> AsyncIterator[Pool]:
    """Le pool de `Base.connexion()`, ouvert, tel que l'application le bâtit (même attente que `pools`)."""
    pool = cree_pool(DSN_API, TAILLE_MAX_CONNEXION, attente_s=ATTENTE_SOUS_CHARGE_S)
    await pool.open(wait=False)
    try:
        yield pool
    finally:
        await pool.close()


@pytest.fixture
async def base(pools: tuple[Pool, Pool], pool_de_connexion: Pool) -> AsyncIterator[Base]:
    """La `Base` de l'application, avec ses deux autres pools : celui de `connexion()`, et celui des points de
    contrôle de l'assistant, que lisent aussi l'export et l'effacement d'un fil."""
    graph = cree_pool(DSN_API, TAILLE_MAX_GRAPHE, attente_s=ATTENTE_SOUS_CHARGE_S)
    await graph.open(wait=False)
    try:
        yield Base(*pools, emetteur=f"{PROJET_LOCAL}/auth/v1", graphe=graph, connexion=pool_de_connexion)
    finally:
        await graph.close()
