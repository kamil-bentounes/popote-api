"""`/api/v1/me/preferences` et `/api/v1/me/device-preferences` de bout en bout (G4, R7)."""

from datetime import datetime
from uuid import uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import en_tant_que, seme_foyer

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
PREFERENCES = "/api/v1/me/preferences"


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def cle() -> dict[str, str]:
    return {"Idempotency-Key": f'"{uuid4()}"'}


async def lis(client: httpx.AsyncClient, session: SessionDeTest) -> httpx.Response:
    return await client.get(PREFERENCES, headers=cookie(session))


async def regle(
    client: httpx.AsyncClient,
    session: SessionDeTest,
    chemin: str,
    enabled: object,
    entetes: dict[str, str] | None = None,
) -> httpx.Response:
    return await client.put(
        chemin,
        json={"enabled": enabled},
        headers=cookie(session) | ECRITURE | (cle() if entetes is None else entetes),
    )


async def test_tout_est_faux_par_defaut_et_la_lecture_est_conditionnelle(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    reponse = await lis(client, session)
    assert reponse.status_code == 200
    assert reponse.json() == {"person": {"speak_replies": False}, "device": {"hands_free": False}}
    assert reponse.headers["cache-control"] == "no-store"
    etag = reponse.headers["etag"]
    deja_vue = await client.get(PREFERENCES, headers=cookie(session) | {"If-None-Match": etag})
    assert deja_vue.status_code == 304
    await regle(client, session, f"{PREFERENCES}/speak_replies", True)
    changee = await client.get(PREFERENCES, headers=cookie(session) | {"If-None-Match": etag})
    assert changee.status_code == 200
    assert changee.headers["etag"] != etag


async def test_un_put_rend_l_etat_ecrit_et_les_cartes_qu_il_change(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    reponse = await regle(client, session, f"{PREFERENCES}/speak_replies", True)
    assert reponse.status_code == 200
    corps = reponse.json()
    assert {k: corps[k] for k in ("key", "enabled")} == {"key": "speak_replies", "enabled": True}
    # Aucune carte de « Réglages » ne montre une préférence : le patch n'en change aucune.
    assert corps["patch"]["cards"] == {}
    assert datetime.fromisoformat(corps["patch"]["server_now"]).tzinfo is not None
    assert (await lis(client, session)).json()["person"] == {"speak_replies": True}
    eteinte = await regle(client, session, f"{PREFERENCES}/speak_replies", False)
    assert eteinte.json()["enabled"] is False
    assert (await lis(client, session)).json()["person"] == {"speak_replies": False}


async def test_le_rejeu_rend_la_meme_reponse_sans_refaire_l_effet(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    entetes = cle()
    premier = await regle(client, session, f"{PREFERENCES}/speak_replies", True, entetes)
    await regle(client, session, f"{PREFERENCES}/speak_replies", False)
    rejeu = await regle(client, session, f"{PREFERENCES}/speak_replies", True, entetes)
    assert rejeu.status_code == 200
    assert rejeu.json() == premier.json()
    assert (await lis(client, session)).json()["person"] == {"speak_replies": False}


async def test_un_put_sans_cle_est_refuse(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    for chemin in (f"{PREFERENCES}/speak_replies", "/api/v1/me/device-preferences/hands_free"):
        reponse = await regle(client, session, chemin, True, {})
        assert reponse.status_code == 400
        assert reponse.json()["code"] == "cle_idempotence_manquante"


async def test_la_preference_de_l_appareil_est_celle_de_la_session(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    telephone, ordinateur = fabrique.session(sam.id), fabrique.session(sam.id)
    reponse = await regle(client, telephone, "/api/v1/me/device-preferences/hands_free", True)
    assert reponse.status_code == 200
    assert {k: reponse.json()[k] for k in ("key", "enabled")} == {"key": "hands_free", "enabled": True}
    assert (await lis(client, telephone)).json()["device"] == {"hands_free": True}
    assert (await lis(client, ordinateur)).json()["device"] == {"hands_free": False}


async def test_la_preference_de_l_appareil_part_avec_sa_session(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    telephone = fabrique.session(sam.id)
    await regle(client, telephone, "/api/v1/me/device-preferences/hands_free", True)
    deconnexion = await client.delete("/api/v1/me/sessions/current", headers=cookie(telephone) | ECRITURE)
    assert deconnexion.status_code == 204
    assert (await lis(client, telephone)).status_code == 401
    assert (await lis(client, fabrique.session(sam.id))).json()["device"] == {"hands_free": False}


@pytest.mark.parametrize(
    "chemin",
    [
        f"{PREFERENCES}/hands_free",
        f"{PREFERENCES}/show_first_name",
        f"{PREFERENCES}/by_mail",
        "/api/v1/me/device-preferences/speak_replies",
        f"/api/v1/me/device-preferences/{'x' * 41}",
    ],
)
async def test_une_cle_inconnue_est_un_404(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, chemin: str
) -> None:
    session = fabrique.session(sam.id)
    reponse = await regle(client, session, chemin, True)
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "preference_introuvable"
    assert (await lis(client, session)).json() == {
        "person": {"speak_replies": False},
        "device": {"hands_free": False},
    }


@pytest.mark.parametrize(
    "chemin",
    [f"{PREFERENCES}/%00", f"{PREFERENCES}/speak_replies%0A", "/api/v1/me/device-preferences/HANDS_FREE"],
)
async def test_une_cle_mal_formee_est_refusee_avant_la_base(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, chemin: str
) -> None:
    # Un octet nul n'atteindrait même pas la base : psycopg le refuse, sans code SQL, en `500`.
    reponse = await regle(client, fabrique.session(sam.id), chemin, True)
    assert reponse.status_code == 422
    assert {"name": "key", "in": "path"} in [e.get("parameter") for e in reponse.json()["errors"]]


@pytest.mark.parametrize(
    "corps", [{}, {"enabled": "true"}, {"enabled": 1}, {"enabled": True, "person_id": "x"}]
)
async def test_un_corps_mal_forme_est_un_422(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, corps: dict[str, object]
) -> None:
    reponse = await client.put(
        f"{PREFERENCES}/speak_replies",
        json=corps,
        headers=cookie(fabrique.session(sam.id)) | ECRITURE | cle(),
    )
    assert reponse.status_code == 422


async def test_lea_ne_lit_ni_ne_change_celles_de_sam(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    lea = fabrique.personne(sam.foyer_id)
    session_de_sam = fabrique.session(sam.id)
    await regle(client, session_de_sam, f"{PREFERENCES}/speak_replies", True)
    await regle(client, session_de_sam, "/api/v1/me/device-preferences/hands_free", True)
    session_de_lea = fabrique.session(lea.id)
    assert (await lis(client, session_de_lea)).json() == {
        "person": {"speak_replies": False},
        "device": {"hands_free": False},
    }
    await regle(client, session_de_lea, f"{PREFERENCES}/speak_replies", False)
    assert (await lis(client, session_de_sam)).json() == {
        "person": {"speak_replies": True},
        "device": {"hands_free": True},
    }


async def test_lea_partie_atteint_ses_preferences(client: httpx.AsyncClient, fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    admin = fabrique.admin
    with admin.transaction():
        en_tant_que(admin, graine.a.id)
        assert admin.execute("select issue from public.quitte_le_foyer()").fetchone() == ("ok",)
    session = fabrique.session(graine.a.id)
    assert (await regle(client, session, f"{PREFERENCES}/speak_replies", True)).status_code == 200
    assert (await regle(client, session, "/api/v1/me/device-preferences/hands_free", True)).status_code == 200
    assert (await lis(client, session)).json() == {
        "person": {"speak_replies": True},
        "device": {"hands_free": True},
    }


async def test_sans_session_rien_ne_passe(client: httpx.AsyncClient) -> None:
    assert (await client.get(PREFERENCES)).status_code == 401
    reponse = await client.put(
        f"{PREFERENCES}/speak_replies", json={"enabled": True}, headers=ECRITURE | cle()
    )
    assert reponse.status_code == 401
