"""G19 : `GET /api/v1/me/data-retention` (R10) et `GET /api/v1/about`.

Le registre est le même pour tout le monde : une personne connectée le lit, qu'elle ait un foyer ou qu'elle
l'ait quitté, et il ne porte rien d'elle. À propos rend la version de l'API qui tourne et les trois dernières
nouveautés. Données inventées.
"""

from typing import Any

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne
from _suppression import seme_foyer
from test_quitter_le_foyer_sql import quitte

from popote_api.domain.news import NEWS_FILE, latest_news
from popote_api.domain.retention import RETENTIONS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

REGISTRE = "/api/v1/me/data-retention"
A_PROPOS = "/api/v1/about"
VERSION = "3f2a9c1"


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch, version=VERSION))


@pytest.fixture
def foyer_de_deux(fabrique: Fabrique) -> tuple[Personne, Personne]:
    graine = seme_foyer(fabrique, a_deux=True, cloture=False)
    assert graine.b is not None
    return graine.a, graine.b


def _attendu() -> list[dict[str, Any]]:
    return [
        {
            "thing": ligne.thing.value,
            "duration": {"unit": ligne.duration.unit.value, "value": ligne.duration.value},
            "on_account_deletion": ligne.on_account_deletion.value,
            "in_backups_days": ligne.in_backups_days,
        }
        for ligne in RETENTIONS
    ]


async def test_le_registre_est_le_meme_pour_chacun_et_ne_dit_rien_de_la_personne(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, b = foyer_de_deux
    reponse_a = await client.get(REGISTRE, headers=cookie(fabrique.session(a.id)))
    reponse_b = await client.get(REGISTRE, headers=cookie(fabrique.session(b.id)))

    assert reponse_a.status_code == 200
    assert reponse_a.json() == {"items": _attendu()}
    assert reponse_b.content == reponse_a.content
    assert reponse_b.headers["etag"] == reponse_a.headers["etag"]
    for personne in (a, b):
        assert str(personne.id) not in reponse_a.text
        assert str(personne.foyer_id) not in reponse_a.text


async def test_une_personne_partie_du_foyer_lit_le_registre(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    quitte(fabrique.admin, a.id)
    reponse = await client.get(REGISTRE, headers=cookie(fabrique.session(a.id)))
    assert reponse.status_code == 200
    assert reponse.json() == {"items": _attendu()}


@pytest.mark.parametrize("route", [REGISTRE, A_PROPOS])
async def test_le_meme_etag_rend_304_sans_corps(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne], route: str
) -> None:
    session = fabrique.session(foyer_de_deux[0].id)
    premiere = await client.get(route, headers=cookie(session))
    etag = premiere.headers["etag"]

    seconde = await client.get(route, headers=cookie(session) | {"If-None-Match": etag})

    assert seconde.status_code == 304
    assert seconde.content == b""
    assert seconde.headers["etag"] == etag


@pytest.mark.parametrize("route", [REGISTRE, A_PROPOS])
async def test_sans_session_rien_ne_sort(client: httpx.AsyncClient, route: str) -> None:
    reponse = await client.get(route)
    assert reponse.status_code == 401
    assert "items" not in reponse.text and "news" not in reponse.text


async def test_a_propos_rend_la_version_qui_tourne_et_les_trois_dernieres_nouveautes(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    reponse = await client.get(A_PROPOS, headers=cookie(fabrique.session(foyer_de_deux[0].id)))

    assert reponse.status_code == 200
    assert reponse.json() == {
        "api_version": VERSION,
        "news": [{"id": n.id, "date": n.date.isoformat(), "text": n.text} for n in latest_news(NEWS_FILE)],
    }
    assert len(reponse.json()["news"]) == 3


async def test_a_propos_change_d_etag_avec_la_version(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    session = fabrique.session(foyer_de_deux[0].id)
    avant = await client_de(application_de_test(base, monkeypatch, version="a1")).get(
        A_PROPOS, headers=cookie(session)
    )
    apres = await client_de(application_de_test(base, monkeypatch, version="b2")).get(
        A_PROPOS, headers=cookie(session) | {"If-None-Match": avant.headers["etag"]}
    )
    assert apres.status_code == 200
    assert apres.json()["api_version"] == "b2"
