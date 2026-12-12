"""Changer un repas de la semaine (W12, S3, § 5.2) : d'abord `GET /meal-choices`, la liste « Un autre plat ».

Sam et Léa ont un foyer ; Eve, un autre. La liste se lit à l'heure de la base : les cas s'y comptent depuis
son jour. L'ordre des plats et le choix de la part sont éprouvés par `tests/db/change-un-repas.test.ts` ; ici,
la route.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

CHOICES = "/api/v1/meal-choices"


@dataclass
class Foyer:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    autre: UUID

    async def choix(self, personne: UUID, params: dict[str, Any], **entetes: str) -> httpx.Response:
        session = self.fabrique.session(personne)
        return await self.client.get(CHOICES, params=params, headers=cookie(session) | entetes)

    def aujourdhui(self) -> date:
        ligne = self.fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
        assert ligne is not None
        jour: date = ligne[0]
        return jour

    def part(self, label: str, *, dans: int, pour: UUID | None = None, foyer: UUID | None = None) -> UUID:
        """Une part au frigo, bonne encore `dans` jours."""
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g, carb_g,"
            " fat_g, for_user_id, due_on)"
            " values (%s, %s, %s, 340, 480, 31, 5, 40, 15, %s,"
            " private.jour_de_paris(public.maintenant()) + %s)",
            (identifiant, foyer or self.foyer, label, pour, dans),
        )
        return identifiant


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, eve, autre)


def demain_soir(foyer: Foyer, **autres: object) -> dict[str, Any]:
    return {"day": (foyer.aujourdhui() + timedelta(days=1)).isoformat(), "meal": "dinner", **autres}


async def test_la_liste_rend_les_plats_posables_avec_la_part_choisie(foyer: Foyer) -> None:
    part = foyer.part("Gratin dauphinois", dans=3)
    jour = foyer.aujourdhui()

    reponse = await foyer.choix(foyer.sam, demain_soir(foyer))

    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    choix = reponse.json()["choices"]
    assert [c["portion_id"] for c in choix] == [str(part)]
    assert choix[0] == {
        "dish": {"dish_id": choix[0]["dish"]["dish_id"], "short_name": "Gratin dauphinois", "image_id": None},
        "place": "fridge",
        "portions": 1,
        "urgency": {"code": "days_left", "days": 3},
        "portion_id": str(part),
        "due_on": (jour + timedelta(days=3)).isoformat(),
        "take_out_on": None,
        "still_frozen": False,
    }


async def test_la_liste_porte_un_etag_et_rend_304_tant_qu_elle_ne_change_pas(foyer: Foyer) -> None:
    foyer.part("Gratin dauphinois", dans=3)
    premiere = await foyer.choix(foyer.sam, demain_soir(foyer))
    etag = premiere.headers["etag"]

    inchangee = await foyer.choix(foyer.sam, demain_soir(foyer), **{"If-None-Match": etag})
    foyer.part("Curry de pois chiches", dans=3)
    changee = await foyer.choix(foyer.sam, demain_soir(foyer), **{"If-None-Match": etag})

    assert inchangee.status_code == 304
    assert (changee.status_code, len(changee.json()["choices"])) == (200, 2)


async def test_la_part_choisie_est_celle_de_la_personne_du_repas(foyer: Foyer) -> None:
    foyer.part("Gratin dauphinois", dans=3, pour=foyer.sam)
    de_lea = foyer.part("Gratin dauphinois", dans=3, pour=foyer.lea)

    reponse = await foyer.choix(foyer.sam, demain_soir(foyer, person_id=str(foyer.lea)))

    assert reponse.status_code == 200
    assert [(c["portion_id"], c["portions"]) for c in reponse.json()["choices"]] == [(str(de_lea), 2)]


async def test_le_repas_d_une_personne_d_un_autre_foyer_est_introuvable(foyer: Foyer) -> None:
    foyer.part("Lasagnes aux légumes", dans=3, foyer=foyer.autre)

    for personne in (foyer.eve, uuid4()):
        reponse = await foyer.choix(foyer.sam, demain_soir(foyer, person_id=str(personne)))
        assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
        assert "Lasagnes" not in reponse.text


@pytest.mark.parametrize(("jours", "meal"), [(-1, "dinner"), (7, "lunch")])
async def test_un_repas_passe_ou_trop_lointain_est_une_cible_impossible(
    foyer: Foyer, jours: int, meal: str
) -> None:
    jour = foyer.aujourdhui() + timedelta(days=jours)

    reponse = await foyer.choix(foyer.sam, {"day": jour.isoformat(), "meal": meal})

    assert (reponse.status_code, reponse.json()["code"]) == (422, "cible_impossible")


@pytest.mark.parametrize(
    "params",
    [
        {"meal": "dinner"},
        {"day": "2026-11-16"},
        {"day": "demain", "meal": "dinner"},
        {"day": "2026-11-16", "meal": "diner"},
        {"day": "2026-11-16", "meal": "dinner", "person_id": "lea"},
    ],
)
async def test_les_filtres_sont_une_liste_blanche(foyer: Foyer, params: dict[str, str]) -> None:
    reponse = await foyer.choix(foyer.sam, params)

    assert reponse.status_code == 422
