"""« Ce que je mange » de bout en bout : `/api/v1/household/food-preferences`, `/api/v1/me/food-preferences`
et `/api/v1/me/allergies` (amendement n° 14)."""

import logging
from uuid import uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import en_tant_que, nombre, seme_foyer

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
DU_FOYER = "/api/v1/household/food-preferences"
GOUTS = "/api/v1/me/food-preferences"
ALLERGIES = "/api/v1/me/allergies"


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def cle() -> dict[str, str]:
    return {"Idempotency-Key": f'"{uuid4()}"'}


def prenom(fabrique: Fabrique, personne: Personne) -> str:
    ligne = fabrique.admin.execute(
        "select display_name from public.user_profile where id = %s", (personne.id,)
    ).fetchone()
    assert ligne is not None
    return str(ligne[0])


def ligne(
    fabrique: Fabrique,
    personne: Personne,
    *,
    is_me: bool = True,
    vegetarian: bool = False,
    more_protein: bool = False,
    allergens: list[str] | None = None,
) -> dict[str, object]:
    return {
        "member_id": str(personne.id),
        "first_name": prenom(fabrique, personne),
        "is_me": is_me,
        "vegetarian": vegetarian,
        "more_protein": more_protein,
        "allergies": {"consented": allergens is not None, "allergens": allergens or []},
    }


async def lis(client: httpx.AsyncClient, session: SessionDeTest) -> httpx.Response:
    return await client.get(DU_FOYER, headers=cookie(session))


async def gout(
    client: httpx.AsyncClient, session: SessionDeTest, cle_du_gout: str, enabled: object
) -> httpx.Response:
    return await client.put(
        f"{GOUTS}/{cle_du_gout}", json={"enabled": enabled}, headers=cookie(session) | ECRITURE | cle()
    )


async def dis(
    client: httpx.AsyncClient,
    session: SessionDeTest,
    corps: dict[str, object],
    entetes: dict[str, str] | None = None,
) -> httpx.Response:
    return await client.put(
        ALLERGIES, json=corps, headers=cookie(session) | ECRITURE | (cle() if entetes is None else entetes)
    )


async def retire(client: httpx.AsyncClient, session: SessionDeTest) -> httpx.Response:
    return await client.delete(ALLERGIES, headers=cookie(session) | ECRITURE | cle())


async def test_rien_n_est_dit_par_defaut_et_la_lecture_est_conditionnelle(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    reponse = await lis(client, session)
    assert reponse.status_code == 200
    assert reponse.json() == {"members": [ligne(fabrique, sam)]}
    assert reponse.headers["cache-control"] == "no-store"
    etag = reponse.headers["etag"]
    assert (await client.get(DU_FOYER, headers=cookie(session) | {"If-None-Match": etag})).status_code == 304
    await gout(client, session, "vegetarian", True)
    changee = await client.get(DU_FOYER, headers=cookie(session) | {"If-None-Match": etag})
    assert changee.status_code == 200


async def test_chaque_ecriture_rend_ma_ligne(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    vegetarien = await gout(client, session, "vegetarian", True)
    assert vegetarien.status_code == 200
    assert vegetarien.json() == ligne(fabrique, sam, vegetarian=True)
    proteine = await gout(client, session, "more_protein", True)
    assert proteine.json() == ligne(fabrique, sam, vegetarian=True, more_protein=True)
    dites = await dis(client, session, {"allergens": ["sesame", "peanut", "sesame"], "consent": True})
    assert dites.status_code == 200
    attendu = ligne(fabrique, sam, vegetarian=True, more_protein=True, allergens=["peanut", "sesame"])
    assert dites.json() == attendu
    assert (await lis(client, session)).json() == {"members": [attendu]}
    retirees = await retire(client, session)
    assert retirees.status_code == 200
    assert retirees.json() == ligne(fabrique, sam, vegetarian=True, more_protein=True)


async def test_aucune_allergie_se_dit_avec_l_accord(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    reponse = await dis(client, fabrique.session(sam.id), {"allergens": [], "consent": True})
    assert reponse.json()["allergies"] == {"consented": True, "allergens": []}


@pytest.mark.parametrize(
    "corps",
    [
        {"allergens": ["egg"]},
        {"allergens": ["egg"], "consent": False},
        {"allergens": ["egg"], "consent": 1},
        {"allergens": ["egg"], "consent": "true"},
        {"allergens": ["egg"], "consent": None},
        {"allergens": ["chocolate"], "consent": True},
        {"allergens": ["EGG"], "consent": True},
        {"allergens": "egg", "consent": True},
        {"allergens": ["egg"] * 15, "consent": True},
        {"consent": True},
        {"allergens": ["egg"], "consent": True, "person_id": "x"},
    ],
)
async def test_sans_accord_explicite_ou_hors_de_la_liste_rien_ne_s_enregistre(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, corps: dict[str, object]
) -> None:
    session = fabrique.session(sam.id)
    reponse = await dis(client, session, corps)
    assert reponse.status_code == 422
    assert (await lis(client, session)).json() == {"members": [ligne(fabrique, sam)]}


@pytest.mark.parametrize("chemin", [f"{GOUTS}/speak_replies", f"{GOUTS}/vegan", f"{GOUTS}/VEGETARIAN"])
async def test_un_gout_inconnu_est_refuse(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, chemin: str
) -> None:
    reponse = await client.put(
        chemin, json={"enabled": True}, headers=cookie(fabrique.session(sam.id)) | ECRITURE | cle()
    )
    assert reponse.status_code == 422
    assert {"name": "key", "in": "path"} in [e.get("parameter") for e in reponse.json()["errors"]]


@pytest.mark.parametrize("corps", [{}, {"enabled": "true"}, {"enabled": 1}, {"enabled": True, "x": 1}])
async def test_un_gout_mal_forme_est_un_422(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, corps: dict[str, object]
) -> None:
    reponse = await client.put(
        f"{GOUTS}/vegetarian", json=corps, headers=cookie(fabrique.session(sam.id)) | ECRITURE | cle()
    )
    assert reponse.status_code == 422


async def test_les_put_exigent_une_cle(client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne) -> None:
    session = fabrique.session(sam.id)
    for chemin, corps in (
        (f"{GOUTS}/vegetarian", {"enabled": True}),
        (ALLERGIES, {"allergens": ["egg"], "consent": True}),
    ):
        reponse = await client.put(chemin, json=corps, headers=cookie(session) | ECRITURE)
        assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")


async def test_le_rejeu_rend_la_meme_reponse_sans_refaire_l_effet(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    entetes = cle()
    premier = await dis(client, session, {"allergens": ["egg"], "consent": True}, entetes)
    await dis(client, session, {"allergens": ["fish"], "consent": True})
    rejeu = await dis(client, session, {"allergens": ["egg"], "consent": True}, entetes)
    assert rejeu.json() == premier.json()
    assert (await lis(client, session)).json()["members"][0]["allergies"]["allergens"] == ["fish"]


async def test_le_retrait_efface_aussi_les_reponses_gardees_qui_portent_les_allergies(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    entetes = cle()
    await dis(client, session, {"allergens": ["egg"], "consent": True}, entetes)
    await gout(client, session, "vegetarian", True)
    parle = await client.put(
        "/api/v1/me/preferences/speak_replies",
        json={"enabled": True},
        headers=cookie(session) | ECRITURE | cle(),
    )
    assert parle.status_code == 200
    gardees = "select count(*) from public.idempotency_key where person_id = %s and path like %s"
    admin = fabrique.admin
    assert nombre(admin, gardees, sam.id, "/api/v1/me/%") == 3
    await retire(client, session)
    # Celles des goûts portent aussi ma ligne, donc mes allergies ; « Popote parle » n'en dit rien et reste.
    assert nombre(admin, gardees, sam.id, "/api/v1/me/%") == 1
    assert nombre(admin, gardees, sam.id, "/api/v1/me/preferences/%") == 1
    # Une vieille clé rejouée après le retrait refait l'écriture : l'accord est redonné, par la personne.
    rejeu = await dis(client, session, {"allergens": ["egg"], "consent": True}, entetes)
    assert rejeu.json()["allergies"] == {"consented": True, "allergens": ["egg"]}


async def test_chacun_voit_ce_que_l_autre_a_dit_et_n_ecrit_que_les_siennes(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    lea = fabrique.personne(sam.foyer_id)
    session_de_sam, session_de_lea = fabrique.session(sam.id), fabrique.session(lea.id)
    await dis(client, session_de_lea, {"allergens": ["milk"], "consent": True})
    await gout(client, session_de_lea, "more_protein", True)
    vu_par_sam = (await lis(client, session_de_sam)).json()["members"]
    assert vu_par_sam == [
        ligne(fabrique, sam),
        ligne(fabrique, lea, is_me=False, more_protein=True, allergens=["milk"]),
    ]
    await retire(client, session_de_sam)
    vu_par_lea = (await lis(client, session_de_lea)).json()["members"]
    assert vu_par_lea[1] == ligne(fabrique, lea, more_protein=True, allergens=["milk"])


async def test_sans_foyer_la_lecture_est_refusee_mais_le_retrait_passe(
    client: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    session = fabrique.session(graine.a.id)
    await dis(client, session, {"allergens": ["egg"], "consent": True})
    admin = fabrique.admin
    with admin.transaction():
        en_tant_que(admin, graine.a.id)
        assert admin.execute("select issue from public.quitte_le_foyer()").fetchone() == ("ok",)
    session = fabrique.session(graine.a.id)
    reponse = await lis(client, session)
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")
    retrait = await retire(client, session)
    assert retrait.status_code == 200
    assert retrait.json() == {
        "member_id": str(graine.a.id),
        "first_name": None,
        "is_me": True,
        "vegetarian": False,
        "more_protein": False,
        "allergies": {"consented": False, "allergens": []},
    }


async def test_les_allergies_ne_s_ecrivent_dans_aucun_journal(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    session = fabrique.session(sam.id)
    await dis(client, session, {"allergens": ["mollusc", "lupin"], "consent": True})
    await lis(client, session)
    await retire(client, session)
    assert "mollusc" not in caplog.text
    assert "lupin" not in caplog.text


async def test_sans_session_rien_ne_passe(client: httpx.AsyncClient) -> None:
    assert (await client.get(DU_FOYER)).status_code == 401
    assert (
        await client.put(f"{GOUTS}/vegetarian", json={"enabled": True}, headers=ECRITURE | cle())
    ).status_code == 401
    assert (
        await client.put(ALLERGIES, json={"allergens": [], "consent": True}, headers=ECRITURE | cle())
    ).status_code == 401
    assert (await client.delete(ALLERGIES, headers=ECRITURE | cle())).status_code == 401
