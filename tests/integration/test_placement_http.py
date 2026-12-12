"""`GET` et `PUT /me/placement-settings` : les repas qu'une personne remplit (W11a, S2, § 5.1, critère 56).

Le réglage est par personne : Sam règle les siens, Léa ne voit que les siens. Tant que rien n'est réglé, la
lecture rend `null` (le placement compte alors « les soirs » sans rien écrire). Sam et Léa ont un foyer ; Eve,
un autre.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

SETTINGS = "/api/v1/me/placement-settings"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


@dataclass
class Foyer:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID

    async def lit(self, personne: UUID, **entetes: str) -> httpx.Response:
        session = self.fabrique.session(personne)
        return await self.client.get(SETTINGS, headers=cookie(session) | entetes)

    async def regle(self, personne: UUID, corps: Any) -> httpx.Response:
        session = self.fabrique.session(personne)
        entetes = cookie(session) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
        return await self.client.put(SETTINGS, json=corps, headers=entetes)

    def midis_a_remplir(self, personne: UUID) -> object:
        """Les midis vides de demain à après-après-demain que le placement remplirait."""
        ligne = self.fabrique.admin.execute(
            "select count(*) from private.repas_vides(%s, private.jour_de_paris(public.maintenant()) + 1, 3,"
            " public.maintenant()) where meal = 'dejeuner'",
            (personne,),
        ).fetchone()
        assert ligne is not None
        return ligne[0]

    def lignes(self, personne: UUID) -> list[tuple[object, ...]]:
        return self.fabrique.admin.execute(
            "select household_id, lunch, dinner from public.meal_fill_setting where person_id = %s",
            (personne,),
        ).fetchall()


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, eve)


def reglage(*, lunch: bool, dinner: bool) -> dict[str, Any]:
    return {"fill_meals": {"lunch": lunch, "dinner": dinner}}


async def test_rien_n_est_regle_tant_qu_on_n_a_pas_repondu(foyer: Foyer) -> None:
    reponse = await foyer.lit(foyer.sam)
    assert (reponse.status_code, reponse.json()) == (200, {"fill_meals": None})
    assert reponse.headers["cache-control"] == "no-store"


async def test_le_reglage_s_ecrit_se_relit_et_se_change(foyer: Foyer) -> None:
    ecrit = await foyer.regle(foyer.sam, reglage(lunch=True, dinner=False))
    assert (ecrit.status_code, ecrit.json()) == (200, reglage(lunch=True, dinner=False))
    assert (await foyer.lit(foyer.sam)).json() == reglage(lunch=True, dinner=False)

    change = await foyer.regle(foyer.sam, reglage(lunch=True, dinner=True))
    assert (change.status_code, change.json()) == (200, reglage(lunch=True, dinner=True))
    assert foyer.lignes(foyer.sam) == [(foyer.foyer, True, True)]


async def test_le_meme_reglage_rejoue_sans_cle_rend_la_meme_reponse(foyer: Foyer) -> None:
    """`PUT` est idempotent par nature : pas d'`Idempotency-Key`, et le rejouer ne change rien."""
    premiere = await foyer.regle(foyer.sam, reglage(lunch=False, dinner=True))
    seconde = await foyer.regle(foyer.sam, reglage(lunch=False, dinner=True))
    assert (premiere.status_code, premiere.json()) == (seconde.status_code, seconde.json())
    assert foyer.lignes(foyer.sam) == [(foyer.foyer, False, True)]


async def test_ni_midi_ni_soir_est_un_choix(foyer: Foyer) -> None:
    """Qui ne coche rien n'est jamais rempli : la spec ne l'interdit pas, et ce n'est pas « rien réglé »."""
    reponse = await foyer.regle(foyer.sam, reglage(lunch=False, dinner=False))
    assert (reponse.status_code, reponse.json()) == (200, reglage(lunch=False, dinner=False))
    assert (await foyer.lit(foyer.sam)).json() == reglage(lunch=False, dinner=False)


async def test_le_reglage_est_par_personne(foyer: Foyer) -> None:
    await foyer.regle(foyer.sam, reglage(lunch=True, dinner=False))
    assert (await foyer.lit(foyer.lea)).json() == {"fill_meals": None}
    assert (await foyer.lit(foyer.eve)).json() == {"fill_meals": None}
    assert foyer.lignes(foyer.lea) == []


async def test_le_reglage_suit_la_personne_dans_son_nouveau_foyer(foyer: Foyer) -> None:
    await foyer.regle(foyer.sam, reglage(lunch=True, dinner=False))
    autre = foyer.fabrique.foyer()
    foyer.fabrique.admin.execute(
        "update public.user_profile set household_id = %s where id = %s", (autre, foyer.sam)
    )
    await foyer.regle(foyer.sam, reglage(lunch=False, dinner=True))
    assert foyer.lignes(foyer.sam) == [(autre, False, True)]


async def test_le_reglage_compte_pour_les_repas_a_remplir(foyer: Foyer) -> None:
    """Le placement lit ce réglage : sans lui les soirs seuls, avec lui les midis aussi."""
    assert foyer.midis_a_remplir(foyer.sam) == 0
    await foyer.regle(foyer.sam, reglage(lunch=True, dinner=True))
    assert foyer.midis_a_remplir(foyer.sam) == 3


@pytest.mark.parametrize(
    "corps",
    [
        {},
        {"fill_meals": None},
        {"fill_meals": {"lunch": True}},
        {"fill_meals": {"lunch": "oui", "dinner": True}},
        {"fill_meals": {"lunch": 1, "dinner": True}},
        {"fill_meals": {"lunch": True, "dinner": True, "breakfast": True}},
        {"fill_meals": {"lunch": True, "dinner": True}, "person_id": "00000000-0000-0000-0000-000000000000"},
    ],
)
async def test_un_corps_mal_forme_est_refuse_sans_rien_ecrire(foyer: Foyer, corps: dict[str, Any]) -> None:
    reponse = await foyer.regle(foyer.sam, corps)
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert foyer.lignes(foyer.sam) == []


async def test_sans_foyer_le_reglage_est_refuse(foyer: Foyer) -> None:
    compte = foyer.fabrique.compte()
    lu = await foyer.lit(compte)
    assert (lu.status_code, lu.json()["code"]) == (403, "aucun_foyer")
    reponse = await foyer.regle(compte, reglage(lunch=True, dinner=True))
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")
    assert foyer.lignes(compte) == []


async def test_sans_session_rien_ne_se_lit_ni_ne_s_ecrit(foyer: Foyer) -> None:
    lu = await foyer.client.get(SETTINGS)
    entetes = ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
    ecrit = await foyer.client.put(SETTINGS, json=reglage(lunch=True, dinner=True), headers=entetes)
    assert [lu.status_code, ecrit.status_code] == [401, 401]


async def test_la_lecture_porte_une_etiquette_forte_et_rend_304_jusqu_au_changement(foyer: Foyer) -> None:
    premiere = await foyer.lit(foyer.sam)
    etiquette = premiere.headers["etag"]
    assert not etiquette.startswith("W/")
    relue = await foyer.lit(foyer.sam, **{"If-None-Match": etiquette})
    assert (relue.status_code, relue.content) == (304, b"")
    await foyer.regle(foyer.sam, reglage(lunch=True, dinner=True))
    apres = await foyer.lit(foyer.sam, **{"If-None-Match": etiquette})
    assert apres.status_code == 200 and apres.headers["etag"] != etiquette
