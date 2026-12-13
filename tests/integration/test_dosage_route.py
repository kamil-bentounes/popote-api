"""`GET /me/habits/{habit_id}/dosage` : une habitude dosée au reste du jour (plan « Aujourd'hui », P6, A10d).

`public.dosage_d_une_habitude` (0242) a ses propres tests (`tests/db/dosage-habitude.test.ts`) et le calcul
les siens (`tests/unit/test_dosage.py`) ; ici, ce que la route en rend : le jour du serveur, le reste du jour
qu'elle passe au calcul, la journée d'après depuis les sommes exactes, et les refus. Popote au repos se joue
en test unitaire (`test_habitudes_statuts.py`) : remplacer sa disponibilité dérangerait les autres bancs.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI

from popote_api.formats import PARIS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

HABITUDES = "/api/v1/me/habits"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
CHAMPS_DU_PROBLEME = ("type", "title", "status", "detail", "code")


@dataclass
class Foyer:
    app: FastAPI
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    # Le jour de l'horloge de l'application, figée : trois jours avant celui de la base.
    jour: date

    def aliment(self, label: str, kcal: float, proteines: float, unite: str, unite_g: float) -> UUID:
        ligne = self.fabrique.admin.execute(
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, %s, %s, %s, %s, %s) returning id",
            (self.foyer, label, kcal, proteines, unite, unite_g),
        ).fetchone()
        assert ligne is not None
        return UUID(str(ligne[0]))

    async def habitude(self, personne: UUID, lignes: list[tuple[UUID, int]]) -> UUID:
        identifiant = uuid4()
        corps = {
            "id": str(identifiant),
            "name": "Mon dessert",
            "items": [{"food_id": str(aliment), "usual_quantity": quantite} for aliment, quantite in lignes],
        }
        en_tetes = cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
        reponse = await self.client.post(HABITUDES, json=corps, headers=en_tetes)
        assert reponse.status_code == 201, reponse.text
        return identifiant

    async def dosage(self, personne: UUID, habitude: UUID | str) -> httpx.Response:
        return await self.client.get(
            f"{HABITUDES}/{habitude}/dosage", headers=cookie(self.fabrique.session(personne))
        )

    def objectifs(self, personne: UUID, kcal: int, proteines: int) -> None:
        """En vigueur dès minuit (Paris) du jour du serveur : un objectif ne vaut qu'à partir de son jour."""
        self.fabrique.admin.execute(
            "insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g,"
            " carb_g, fat_g, valid_from) values (%s, %s, %s, %s, 30, 250, 70,"
            " %s::date::timestamp at time zone 'Europe/Paris')",
            (personne, self.foyer, kcal, proteines, self.jour),
        )

    def mange(self, personne: UUID, kcal: float, proteines: float, jour: date | None = None) -> None:
        """Un repas noté ce jour-là (par défaut, celui du serveur), en un extra d'une case mangée."""
        case = self.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at)"
            " values (%s, %s, %s, 'dejeuner', 'mange', now()) returning id",
            (self.foyer, personne, jour or self.jour),
        ).fetchone()
        assert case is not None
        self.fabrique.admin.execute(
            "insert into public.meal_extra (household_id, meal_slot_id, label, grams, kcal, protein_g,"
            " fiber_g, carb_g, fat_g, planifie) values (%s, %s, 'Déjeuner', 400, %s, %s, 1, 1, 1, false)",
            (self.foyer, case[0], kcal, proteines),
        )


@pytest.fixture
async def foyer(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, popote_available: str
) -> AsyncIterator[Foyer]:
    del popote_available  # Popote disponible : le miroir le dit (0322, 0323)
    app = application_de_test(base, monkeypatch)
    jour = datetime.now(PARIS).date() - timedelta(days=3)
    instant = datetime.combine(jour, time(20), PARIS)
    app.state.horloge = lambda: instant
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    eve = fabrique.personne(fabrique.foyer()).id
    async with client_de(app) as client:
        yield Foyer(app, client, fabrique, foyer, sam, lea, eve, jour)


@pytest.fixture
async def dessert(foyer: Foyer) -> tuple[UUID, UUID, UUID]:
    """« Mon dessert » de Sam : 2 pots de fromage blanc (80 kcal, 8 g le pot de 100 g), 40 g de granola."""
    fromage_blanc = foyer.aliment("Fromage blanc", 80, 8, "pot", 100)
    granola = foyer.aliment("Granola", 400, 10, "g", 1)
    return await foyer.habitude(foyer.sam, [(fromage_blanc, 2), (granola, 40)]), fromage_blanc, granola


def du_probleme(reponse: httpx.Response) -> dict[str, Any]:
    return {champ: reponse.json()[champ] for champ in CHAMPS_DU_PROBLEME}


async def test_l_exemple_du_plan_s_ajuste_au_reste_du_jour_du_serveur(
    foyer: Foyer, dessert: tuple[UUID, UUID, UUID]
) -> None:
    habitude, fromage_blanc, granola = dessert
    foyer.objectifs(foyer.sam, 2000, 100)
    foyer.mange(foyer.sam, 1720, 60)
    # Le jour de la base n'est pas celui du serveur : ce repas ne compte pas.
    foyer.mange(foyer.sam, 900, 30, foyer.jour + timedelta(days=3))

    reponse = await foyer.dosage(foyer.sam, habitude)

    assert reponse.status_code == 200, reponse.text
    assert reponse.json() == {
        "day": foyer.jour.isoformat(),
        "mode": "adjusted",
        "fits": True,
        "items": [
            {
                "food_id": str(fromage_blanc),
                "name": "Fromage blanc",
                "unit": "pot",
                "step": 1,
                "usual_quantity": 2,
                "quantity": 2,
                "kcal": 160,
                "protein_g": 16.0,
            },
            {
                "food_id": str(granola),
                "name": "Granola",
                "unit": "g",
                "step": 5,
                "usual_quantity": 40,
                "quantity": 30,
                "kcal": 120,
                "protein_g": 3.0,
            },
        ],
        "totals": {"kcal": 280, "protein_g": 19.0},
        "day_after": {"energy": {"value": 2000, "goal": 2000}, "protein": {"value": 79, "goal": 100}},
        "remaining_before": {"energy": 280, "protein": 40},
    }


async def test_la_journee_d_apres_s_arrondit_une_fois_depuis_les_sommes_exactes(foyer: Foyer) -> None:
    # 60,4 g mangés se lisent 60 ; 30 g d'un granola à 11 g font 3,3 g : 79,7 g ensuite, lus 80, jamais 79.
    fromage_blanc = foyer.aliment("Fromage blanc", 80, 8, "pot", 100)
    granola = foyer.aliment("Granola protéiné", 400, 11, "g", 1)
    habitude = await foyer.habitude(foyer.sam, [(fromage_blanc, 2), (granola, 40)])
    foyer.objectifs(foyer.sam, 2000, 100)
    foyer.mange(foyer.sam, 1719.6, 60.4)

    corps = (await foyer.dosage(foyer.sam, habitude)).json()

    assert (corps["totals"], corps["remaining_before"]) == (
        {"kcal": 280, "protein_g": 19.3},
        {"energy": 280, "protein": 40},
    )
    assert corps["day_after"] == {
        "energy": {"value": 2000, "goal": 2000},
        "protein": {"value": 80, "goal": 100},
    }


async def test_sans_objectifs_les_quantites_habituelles_et_rien_a_comparer(
    foyer: Foyer, dessert: tuple[UUID, UUID, UUID]
) -> None:
    habitude, _, _ = dessert
    foyer.mange(foyer.sam, 1720, 60)

    corps = (await foyer.dosage(foyer.sam, habitude)).json()

    assert (corps["mode"], corps["fits"], [item["quantity"] for item in corps["items"]]) == (
        "usual",
        True,
        [2, 40],
    )
    assert corps["totals"] == {"kcal": 320, "protein_g": 20.0}
    assert corps["day_after"] == {
        "energy": {"value": 2040, "goal": None},
        "protein": {"value": 80, "goal": None},
    }
    assert corps["remaining_before"] is None


async def test_meme_au_plus_bas_l_habitude_deborde_le_dosage_le_dit(
    foyer: Foyer, dessert: tuple[UUID, UUID, UUID]
) -> None:
    habitude, _, _ = dessert
    foyer.objectifs(foyer.sam, 2000, 100)
    foyer.mange(foyer.sam, 1950, 90)

    corps = (await foyer.dosage(foyer.sam, habitude)).json()

    assert (corps["mode"], corps["fits"], [item["quantity"] for item in corps["items"]]) == (
        "minimum",
        False,
        [1, 5],
    )
    assert corps["remaining_before"] == {"energy": 50, "protein": 10}


async def test_l_habitude_d_un_autre_ou_inconnue_rend_le_meme_404(
    foyer: Foyer, dessert: tuple[UUID, UUID, UUID]
) -> None:
    habitude, _, _ = dessert

    de_lea, d_eve, inconnue = [
        await foyer.dosage(personne, cible)
        for personne, cible in ((foyer.lea, habitude), (foyer.eve, habitude), (foyer.sam, uuid4()))
    ]

    assert du_probleme(de_lea)["status"] == 404
    assert du_probleme(de_lea)["code"] == "habitude_introuvable"
    assert du_probleme(de_lea) == du_probleme(d_eve) == du_probleme(inconnue)
    assert de_lea.json().keys() == inconnue.json().keys()
    assert "dessert" not in de_lea.text.casefold()


async def test_un_aliment_passe_au_gramme_rend_409_jamais_2_g(
    foyer: Foyer, dessert: tuple[UUID, UUID, UUID]
) -> None:
    habitude, fromage_blanc, _ = dessert
    foyer.fabrique.admin.execute(
        "update public.aliment set unite = 'g', unite_g = 1 where id = %s", (fromage_blanc,)
    )

    reponse = await foyer.dosage(foyer.sam, habitude)

    assert (reponse.status_code, reponse.json()["code"]) == (409, "habitude_obsolete")
    assert "back_at" not in reponse.json()


async def test_sans_foyer_le_dosage_est_refuse(foyer: Foyer) -> None:
    reponse = await foyer.dosage(foyer.fabrique.compte(), uuid4())

    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_un_identifiant_qui_n_en_est_pas_un_rend_422(foyer: Foyer) -> None:
    reponse = await foyer.dosage(foyer.sam, "mon-dessert")

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert [erreur["parameter"] for erreur in reponse.json()["errors"]] == [
        {"name": "habit_id", "in": "path"}
    ]
