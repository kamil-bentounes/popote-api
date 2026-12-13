"""G20a : `GET /api/v1/me/data-contents`, ce que contient le téléchargement, tiré du registre de l'export.

Les trois listes sont les mêmes pour tout le monde et ne portent rien de la personne : une personne partie
du foyer les lit, et sans preuve récente, puisqu'elles décrivent l'export sans en donner une ligne. Données
inventées.
"""

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne
from _suppression import seme_foyer
from test_quitter_le_foyer_sql import quitte

from popote_api.domain.export_registry import (
    HOUSEHOLD_CONTENTS,
    NEVER_FROM_THE_OTHER_MEMBER,
    PERSONAL_CONTENTS,
)
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ROUTE = "/api/v1/me/data-contents"
ATTENDU = {
    "personal": [content.value for content in PERSONAL_CONTENTS],
    "household": [content.value for content in HOUSEHOLD_CONTENTS],
    "never_other": [content.value for content in NEVER_FROM_THE_OTHER_MEMBER],
}


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def foyer_de_deux(fabrique: Fabrique) -> tuple[Personne, Personne]:
    graine = seme_foyer(fabrique, a_deux=True, cloture=False)
    assert graine.b is not None
    return graine.a, graine.b


async def test_les_trois_listes_sont_celles_du_registre_pour_chacun(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, b = foyer_de_deux
    reponse_a = await client.get(ROUTE, headers=cookie(fabrique.session(a.id)))
    reponse_b = await client.get(ROUTE, headers=cookie(fabrique.session(b.id)))

    assert reponse_a.status_code == 200
    assert reponse_a.json() == ATTENDU
    assert reponse_b.content == reponse_a.content
    assert reponse_b.headers["etag"] == reponse_a.headers["etag"]
    for personne in (a, b):
        assert str(personne.id) not in reponse_a.text
        assert str(personne.foyer_id) not in reponse_a.text


async def test_une_personne_partie_du_foyer_les_lit(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    quitte(fabrique.admin, a.id)
    reponse = await client.get(ROUTE, headers=cookie(fabrique.session(a.id)))
    assert reponse.status_code == 200
    assert reponse.json() == ATTENDU


async def test_elles_se_lisent_sans_preuve_recente(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    session = fabrique.session(foyer_de_deux[0].id)
    fabrique.admin.execute(
        "update public.login_session set reauth_at = now() - interval '1 day' where id = %s", (session.id,)
    )
    reponse = await client.get(ROUTE, headers=cookie(session))
    assert reponse.status_code == 200
    assert reponse.json() == ATTENDU


async def test_le_meme_etag_rend_304_sans_corps(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    session = fabrique.session(foyer_de_deux[0].id)
    etag = (await client.get(ROUTE, headers=cookie(session))).headers["etag"]

    seconde = await client.get(ROUTE, headers=cookie(session) | {"If-None-Match": etag})

    assert seconde.status_code == 304
    assert seconde.content == b""
    assert seconde.headers["etag"] == etag


async def test_sans_session_rien_ne_sort(client: httpx.AsyncClient) -> None:
    reponse = await client.get(ROUTE)
    assert reponse.status_code == 401
    assert "personal" not in reponse.text
