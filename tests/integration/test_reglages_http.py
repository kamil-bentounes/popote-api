"""`GET /api/v1/me/settings` (R1) de bout en bout : l'état de la base, sous l'`ETag` de son contenu.

Le contenu des cartes est éprouvé en SQL (`test_etat_des_reglages.py`) ; ici, ce que la route y ajoute : la
session de la requête (« cet appareil »), l'ouverture à une personne sans foyer, le `304`, aucune heure dans
le corps et une seule lecture de la base.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, SessionDeTest
from _objectifs import Foyer, deux_membres, quitte_le_foyer
from psycopg import AsyncCursor
from psycopg.rows import dict_row

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

REGLAGES = "/api/v1/me/settings"
CLES_DES_CARTES = {"goals", "notifications", "kitchen", "household", "popote", "help"}


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def foyer(fabrique: Fabrique) -> Foyer:
    return deux_membres(fabrique)


def abonne(fabrique: Fabrique, personne: UUID, session: SessionDeTest) -> None:
    fabrique.admin.execute(
        "insert into public.push_subscription (person_id, session_id, endpoint, endpoint_sha256, p256dh,"
        " auth) values (%s, %s, %s, sha256(convert_to(%s, 'UTF8')), %s, %s)",
        (
            personne,
            session.id,
            f"https://push.example.test/send/{session.id.hex}",
            str(session.id),
            "Z" * 87,
            "A" * 22,
        ),
    )


def etat_en_sql(fabrique: Fabrique, personne: UUID, session: UUID) -> object:
    with fabrique.admin.transaction(force_rollback=True), fabrique.admin.cursor(row_factory=dict_row) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', json_build_object('sub', %s::text)::text, true)",
            (personne,),
        )
        cx.execute("select public.etat_des_reglages(%s) as etat", (session,))
        ligne = cx.fetchone()
    assert ligne is not None
    return ligne["etat"]


async def test_la_route_rend_l_etat_de_la_base_pour_la_session_de_la_requete(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, popote_available: str
) -> None:
    del popote_available  # la carte Popote remplie, pour qu'elle passe aussi par le schéma de la route
    session = fabrique.session(foyer.sam)
    abonne(fabrique, foyer.sam, session)

    reponse = await client.get(REGLAGES, headers=cookie(session))

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps == etat_en_sql(fabrique, foyer.sam, session.id)
    assert corps["cards"]["notifications"] == {"state": "this_device", "devices_activated": 1}
    assert corps["cards"]["popote"] == {"state": "ok", "remaining_pct": 100, "blocking": None}
    assert set(corps["cards"]) == CLES_DES_CARTES
    assert "server_now" not in reponse.text
    assert reponse.headers["etag"].startswith('"')


async def test_depuis_un_autre_appareil_l_abonnement_est_ailleurs(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    abonne(fabrique, foyer.sam, fabrique.session(foyer.sam))

    reponse = await client.get(REGLAGES, headers=cookie(fabrique.session(foyer.sam)))

    assert reponse.json()["cards"]["notifications"] == {"state": "other_device", "devices_activated": 1}


async def test_le_meme_etag_rend_304_sans_corps_et_un_changement_le_change(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, popote_available: str
) -> None:
    # La carte Popote lit l'instance et ses chaînes, que les tests voisins changent : sans leur verrou, les
    # deux lectures verraient deux états.
    del popote_available
    session = fabrique.session(foyer.sam)
    premiere = await client.get(REGLAGES, headers=cookie(session))
    etag = premiere.headers["etag"]

    inchangee = await client.get(REGLAGES, headers=cookie(session) | {"If-None-Match": etag})
    assert inchangee.status_code == 304
    assert inchangee.content == b""

    abonne(fabrique, foyer.sam, session)
    changee = await client.get(REGLAGES, headers=cookie(session) | {"If-None-Match": etag})
    assert changee.status_code == 200
    assert changee.headers["etag"] != etag


async def test_lea_partie_lit_ses_notifications_et_son_aide_seulement(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    quitte_le_foyer(foyer.lea)

    reponse = await client.get(REGLAGES, headers=cookie(fabrique.session(foyer.lea)))

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["person"] == {"first_name": None, "color_slot": None}
    assert corps["household"] is None
    assert {cle for cle, carte in corps["cards"].items() if carte is not None} == {"notifications", "help"}
    assert corps["dots"] == {"to_set": [], "green": []}


async def test_sam_ne_lit_rien_de_lea(client: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer) -> None:
    abonne(fabrique, foyer.lea, fabrique.session(foyer.lea))

    reponse = await client.get(REGLAGES, headers=cookie(fabrique.session(foyer.sam)))

    assert reponse.json()["cards"]["notifications"] == {"state": "off", "devices_activated": 0}
    assert str(foyer.lea) not in reponse.text


@contextmanager
def instructions(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Les instructions qu'envoient la route et ses dépendances, dans l'ordre.

    Sans la sonde du pool (une instruction vide), qui ne part que pour une connexion douteuse (#1241).
    """
    envoyees: list[str] = []
    execute = AsyncCursor.execute

    async def compte(curseur: AsyncCursor[Any], requete: Any, *args: Any, **kwargs: Any) -> AsyncCursor[Any]:
        if str(requete):
            envoyees.append(str(requete))
        return await execute(curseur, requete, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncCursor, "execute", compte)
        yield envoyees


async def test_la_route_ne_lit_la_base_qu_une_fois(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = fabrique.session(foyer.sam)
    with instructions(monkeypatch) as reglages:
        assert (await client.get(REGLAGES, headers=cookie(session))).status_code == 200
    # Une route de la même dépendance qui n'envoie qu'une instruction : la différence est celle de la route.
    with instructions(monkeypatch) as temoin:
        assert (await client.get("/api/v1/me/push-settings", headers=cookie(session))).status_code == 200

    assert len(reglages) == len(temoin)
    assert sum("etat_des_reglages" in instruction for instruction in reglages) == 1
