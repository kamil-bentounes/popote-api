"""`/api/v1/me/push-settings` : un interrupteur par monde qui gouverne au moins un type du registre."""

from dataclasses import replace

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne

from popote_api.api import push_reglages
from popote_api.infra.db import Base
from popote_api.push.types import DEFINITIONS, Monde, TypeDePush

pytestmark = pytest.mark.integration

REGLAGES = "/api/v1/me/push-settings"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
ESSAI = DEFINITIONS[TypeDePush.ESSAI]
# Deux types du Budget et un sans monde (l'essai) : seul `budget` est réglable.
REGISTRE_AVEC_LE_BUDGET = {
    "budget_a": replace(ESSAI, monde=Monde.BUDGET),
    "budget_b": replace(ESSAI, monde=Monde.BUDGET),
    "test": ESSAI,
}


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def avec_le_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(push_reglages, "DEFINITIONS", REGISTRE_AVEC_LE_BUDGET)


@pytest.fixture
def moi(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


async def lit(client: httpx.AsyncClient, fabrique: Fabrique, personne: Personne) -> httpx.Response:
    return await client.get(REGLAGES, headers=cookie(fabrique.session(personne.id)))


async def regle(
    client: httpx.AsyncClient, fabrique: Fabrique, personne: Personne, monde: str, corps: object
) -> httpx.Response:
    return await client.put(
        f"{REGLAGES}/{monde}", json=corps, headers=cookie(fabrique.session(personne.id)) | ECRITURE
    )


def lignes(fabrique: Fabrique, personne: Personne) -> list[tuple[object, ...]]:
    return fabrique.admin.execute(
        "select world, enabled from public.push_setting where person_id = %s order by world", (personne.id,)
    ).fetchall()


class TestLeRegistreLivre:
    async def test_aucun_monde_n_est_reglable(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await lit(client, fabrique, moi)
        assert reponse.status_code == 200
        assert reponse.json() == {"items": []}

    async def test_regler_un_monde_sans_type_est_introuvable(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await regle(client, fabrique, moi, "budget", {"enabled": False})
        assert reponse.status_code == 404
        assert reponse.json()["code"] == "monde_push_introuvable"
        assert lignes(fabrique, moi) == []


@pytest.mark.usefixtures("avec_le_budget")
class TestUnMondeReglable:
    async def test_sans_choix_il_vaut_la_valeur_par_defaut_du_monde(
        self,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        moi: Personne,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert (await lit(client, fabrique, moi)).json() == {"items": [{"world": "budget", "enabled": True}]}
        monkeypatch.setitem(push_reglages.MONDE_ACTIF_PAR_DEFAUT, Monde.BUDGET, False)
        assert (await lit(client, fabrique, moi)).json() == {"items": [{"world": "budget", "enabled": False}]}

    async def test_le_choix_de_la_personne_l_emporte_et_se_relit(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await regle(client, fabrique, moi, "budget", {"enabled": False})
        assert reponse.status_code == 200
        assert reponse.json() == {"world": "budget", "enabled": False}
        assert (await lit(client, fabrique, moi)).json() == {"items": [{"world": "budget", "enabled": False}]}
        assert lignes(fabrique, moi) == [("budget", False)]

    async def test_regler_deux_fois_la_meme_valeur_rend_le_meme_resultat(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        premiere = await regle(client, fabrique, moi, "budget", {"enabled": False})
        seconde = await regle(client, fabrique, moi, "budget", {"enabled": False})
        assert (premiere.status_code, premiere.json()) == (seconde.status_code, seconde.json())
        assert lignes(fabrique, moi) == [("budget", False)]

    async def test_rallumer_remet_le_monde(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        await regle(client, fabrique, moi, "budget", {"enabled": False})
        reponse = await regle(client, fabrique, moi, "budget", {"enabled": True})
        assert reponse.json() == {"world": "budget", "enabled": True}
        assert lignes(fabrique, moi) == [("budget", True)]

    @pytest.mark.parametrize("monde", ["week", "jardin", "BUDGET"])
    async def test_un_monde_inconnu_ou_sans_type_est_introuvable(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, monde: str
    ) -> None:
        reponse = await regle(client, fabrique, moi, monde, {"enabled": False})
        assert reponse.status_code == 404
        assert reponse.json()["code"] == "monde_push_introuvable"
        assert lignes(fabrique, moi) == []

    @pytest.mark.parametrize("corps", [{"enabled": "false"}, {"enabled": 0}, {"enabled": None}, {}])
    async def test_enabled_doit_etre_un_booleen(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, corps: object
    ) -> None:
        reponse = await regle(client, fabrique, moi, "budget", corps)
        assert reponse.status_code == 422
        assert lignes(fabrique, moi) == []

    async def test_un_champ_de_plus_est_refuse(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await regle(client, fabrique, moi, "budget", {"enabled": False, "world": "week"})
        assert reponse.status_code == 422
        assert lignes(fabrique, moi) == []

    async def test_le_choix_de_l_un_n_est_pas_celui_de_l_autre(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        conjoint = fabrique.personne(moi.foyer_id)
        await regle(client, fabrique, moi, "budget", {"enabled": False})
        assert (await lit(client, fabrique, conjoint)).json() == {
            "items": [{"world": "budget", "enabled": True}]
        }
        assert lignes(fabrique, conjoint) == []
