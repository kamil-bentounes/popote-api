"""`/api/v1/me/push-settings` : un interrupteur par sujet de l'écran, les quatre toujours (P-A5)."""

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne

from popote_api.api import push_reglages
from popote_api.infra.db import Base
from popote_api.push.types import Monde

pytestmark = pytest.mark.integration

REGLAGES = "/api/v1/me/push-settings"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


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


def interrupteurs(budget: bool = True) -> dict[str, object]:
    return {
        "items": [
            {"world": "fridge", "enabled": True},
            {"world": "week", "enabled": True},
            {"world": "budget", "enabled": budget},
            {"world": "household", "enabled": True},
        ]
    }


def reglage(reponse: httpx.Response) -> tuple[str, bool]:
    corps = reponse.json()
    return corps["world"], corps["enabled"]


def lignes(fabrique: Fabrique, personne: Personne) -> list[tuple[object, ...]]:
    return fabrique.admin.execute(
        "select world, enabled from public.push_setting where person_id = %s order by world", (personne.id,)
    ).fetchall()


class TestUnInterrupteur:
    async def test_sans_choix_il_vaut_la_valeur_par_defaut_du_monde(
        self,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        moi: Personne,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert (await lit(client, fabrique, moi)).json() == interrupteurs()
        monkeypatch.setitem(push_reglages.MONDE_ACTIF_PAR_DEFAUT, Monde.BUDGET, False)
        assert (await lit(client, fabrique, moi)).json() == interrupteurs(budget=False)

    async def test_le_choix_de_la_personne_l_emporte_et_se_relit(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await regle(client, fabrique, moi, "budget", {"enabled": False})
        assert reponse.status_code == 200
        assert reglage(reponse) == ("budget", False)
        assert (await lit(client, fabrique, moi)).json() == interrupteurs(budget=False)
        assert lignes(fabrique, moi) == [("budget", False)]

    async def test_regler_deux_fois_la_meme_valeur_rend_le_meme_resultat(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        premiere = await regle(client, fabrique, moi, "budget", {"enabled": False})
        seconde = await regle(client, fabrique, moi, "budget", {"enabled": False})
        assert (premiere.status_code, reglage(premiere)) == (seconde.status_code, reglage(seconde))
        assert lignes(fabrique, moi) == [("budget", False)]

    async def test_rallumer_remet_le_monde(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        await regle(client, fabrique, moi, "budget", {"enabled": False})
        reponse = await regle(client, fabrique, moi, "budget", {"enabled": True})
        assert reglage(reponse) == ("budget", True)
        assert lignes(fabrique, moi) == [("budget", True)]

    # La cuisine et l'essai sont des sujets des envois, pas des interrupteurs.
    @pytest.mark.parametrize("monde", ["kitchen", "test", "jardin", "BUDGET"])
    async def test_un_monde_hors_des_quatre_est_introuvable(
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
        assert (await lit(client, fabrique, conjoint)).json() == interrupteurs()
        assert lignes(fabrique, conjoint) == []
