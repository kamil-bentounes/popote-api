"""`GET /api/v1/household` de bout en bout : session, RLS, rôles, `aucun_foyer`, ETag. Données inventées."""

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.conditionnel import etag_de_contenu
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

URL = "/api/v1/household"


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def test_un_foyer_d_une_personne(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    seule = fabrique.personne(foyer)
    reponse = await application.get(URL, headers=cookie(fabrique.session(seule.id)))
    assert reponse.status_code == 200
    corps = reponse.json()
    assert (corps["id"], corps["seats"]) == (str(foyer), 2)
    assert [(m["id"], m["role"], m["is_me"]) for m in corps["members"]] == [(str(seule.id), "owner", True)]


async def test_un_foyer_de_deux_met_le_responsable_d_abord_et_is_me_pour_une_seule_ligne(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    foyer = fabrique.foyer()
    premiere, seconde = fabrique.personne(foyer), fabrique.personne(foyer)
    for lectrice in (premiere, seconde):
        corps = (await application.get(URL, headers=cookie(fabrique.session(lectrice.id)))).json()
        assert [m["id"] for m in corps["members"]] == [str(premiere.id), str(seconde.id)]
        assert [m["role"] for m in corps["members"]] == ["owner", "member"]
        assert [m["is_me"] for m in corps["members"]] == [
            lectrice.id == premiere.id,
            lectrice.id == seconde.id,
        ]


async def test_un_prenom_vide_est_rendu_null(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    personne = fabrique.personne(fabrique.foyer())
    fabrique.admin.execute("update public.user_profile set display_name = '  ' where id = %s", (personne.id,))
    corps = (await application.get(URL, headers=cookie(fabrique.session(personne.id)))).json()
    assert corps["members"][0]["first_name"] is None


async def test_une_personne_d_un_autre_foyer_ne_lit_que_le_sien(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    moi = fabrique.personne(fabrique.foyer())
    autre = fabrique.personne(fabrique.foyer())
    corps = (await application.get(URL, headers=cookie(fabrique.session(autre.id)))).json()
    assert corps["id"] == str(autre.foyer_id)
    assert str(moi.id) not in str(corps) and str(moi.foyer_id) not in str(corps)


async def test_sans_profil_c_est_403_aucun_foyer(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    personne = fabrique.personne(fabrique.foyer())
    fabrique.admin.execute("delete from public.user_profile where id = %s", (personne.id,))
    reponse = await application.get(URL, headers=cookie(fabrique.session(personne.id)))
    assert reponse.status_code == 403
    assert reponse.json()["code"] == "aucun_foyer"
    assert reponse.json()["detail"] == "Tu n'es dans aucun foyer."


async def test_sans_session_c_est_401(application: httpx.AsyncClient) -> None:
    assert (await application.get(URL)).status_code == 401


async def test_le_foyer_porte_un_etag_fort_sans_cache_et_rend_304(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    session = cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))
    premiere = await application.get(URL, headers=session)
    assert premiere.headers["cache-control"] == "no-store"
    assert premiere.headers["etag"] == etag_de_contenu(premiere.content)
    seconde = await application.get(URL, headers={**session, "If-None-Match": premiere.headers["etag"]})
    assert seconde.status_code == 304
