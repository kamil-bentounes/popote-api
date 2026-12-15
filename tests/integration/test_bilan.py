"""`GET /me/review` : le bilan des 7 ou 28 derniers jours, jusqu'à hier, pour moi ou pour l'autre membre.

L'heure est celle de la base : les jours joués se comptent depuis son jour. Le découpage des jours (heures
d'été, objectif changé un mercredi à 15 h, jours marqués) est éprouvé par `tests/db/bilan-jours.test.ts` ;
ici, la route : les chiffres et la phrase (`domain/review.py`), la garde du foyer, l'étiquette.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie, corps_sans_instance
from _fabrique import Fabrique

from popote_api.formats import PARIS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

REVIEW = "/api/v1/me/review"
SAM_GOAL = {"energy_kcal": 2000, "protein_g": 120}


@dataclass
class Bilan:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    aujourdhui: date

    async def lit(self, personne: UUID, **params: str) -> httpx.Response:
        return await self.client.get(REVIEW, params=params, headers=cookie(self.fabrique.session(personne)))

    def jour(self, ecart: int) -> date:
        """Le jour `ecart` jours avant aujourd'hui."""
        return self.aujourdhui - timedelta(days=ecart)

    def objectif(self, personne: UUID, energy: int, protein: int, depuis: date) -> None:
        self.fabrique.admin.execute(
            "insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g,"
            " carb_g, fat_g, valid_from)"
            " values (%s, %s, %s, %s, 30, 250, 70, %s::timestamp at time zone 'Europe/Paris')",
            (personne, self.foyer, energy, protein, depuis),
        )

    def repas(self, personne: UUID, jour: date, meal: str, energy: int = 0, protein: int = 0) -> None:
        """Un repas noté, dans le foyer de la personne : une part mangée de ces valeurs, ou « rien »."""
        ligne = self.fabrique.admin.execute(
            "select household_id from public.user_profile where id = %s", (personne,)
        ).fetchone()
        assert ligne is not None
        foyer = ligne[0]
        portion, state = None, "saute"
        if energy or protein:
            state = "mange"
            portion = uuid4()
            self.fabrique.admin.execute(
                "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g,"
                " carb_g, fat_g) values (%s, %s, 'Barquette', 340, %s, %s, 5, 40, 15)",
                (portion, foyer, energy, protein),
            )
        self.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id,"
            " eaten_at) values (%s, %s, %s, %s, %s, %s, case when %s = 'mange' then now() end)",
            (foyer, personne, jour, meal, state, portion, state),
        )

    def jour_complet(self, personne: UUID, ecart: int, energy: int, protein: int) -> None:
        """Le midi porte tout ; le soir, « rien » : un jour complet de ces valeurs."""
        self.repas(personne, self.jour(ecart), "dejeuner", energy, protein)
        self.repas(personne, self.jour(ecart), "diner")

    def jetee_hier(self) -> None:
        with self.fabrique.admin.transaction():
            # Le déclencheur date le jet de `public.maintenant()` : hier midi, à Paris.
            self.fabrique.admin.execute(
                "select set_config('popote.maintenant', %s, true)",
                (datetime.combine(self.jour(1), time(12), tzinfo=PARIS).isoformat(),),
            )
            self.fabrique.admin.execute(
                "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g,"
                " fat_g, state) values (%s, 'Barquette', 340, 480, 31, 5, 40, 15, 'jetee')",
                (self.foyer,),
            )


@pytest.fixture
async def bilan(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Bilan]:
    app = application_de_test(base, monkeypatch)
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    ligne = fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
    assert ligne is not None
    async with client_de(app) as client:
        yield Bilan(client, fabrique, foyer, sam, lea, eve, ligne[0])


def days(corps: dict[str, Any]) -> list[str]:
    return [jour["day"] for jour in corps["days"]]


def le_jour(corps: dict[str, Any], jour: date) -> dict[str, Any]:
    (trouve,) = (d for d in corps["days"] if d["day"] == jour.isoformat())
    resultat: dict[str, Any] = trouve
    return resultat


async def test_sans_rien_les_7_jours_jusqu_a_hier_pour_moi(bilan: Bilan) -> None:
    reponse = await bilan.lit(bilan.sam)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps.pop("server_now")
    assert corps == {
        "person_id": str(bilan.sam),
        "period": "last_7_days",
        "days": [
            {
                "day": bilan.jour(ecart).isoformat(),
                "complete": False,
                "marked": False,
                "energy_kcal": 0,
                "protein_g": 0,
                "goal": None,
                "in_goals": None,
            }
            for ecart in range(7, 0, -1)
        ],
        "complete_days": 0,
        "averages": {"energy_kcal": None, "protein_g": None, "goal": None, "variable_goal": False},
        "in_goals": {"days": 0, "out_of": 0},
        "streak": {"days": 0, "counts_today": False},
        "discarded": 0,
        "phrase": "no_complete_day",
    }


async def test_4_semaines_jusqu_a_hier(bilan: Bilan) -> None:
    corps = (await bilan.lit(bilan.sam, period="last_28_days")).json()
    assert corps["period"] == "last_28_days"
    assert days(corps) == [bilan.jour(ecart).isoformat() for ecart in range(28, 0, -1)]


async def test_7_jours_complets_avant_aujourd_hui_font_une_belle_semaine(bilan: Bilan) -> None:
    # Critère 53 : aujourd'hui vide ne fait pas dire « Rien à mesurer encore ».
    bilan.objectif(bilan.sam, 2000, 120, bilan.jour(60))
    for ecart in range(1, 8):
        bilan.jour_complet(bilan.sam, ecart, 1900, 130)

    corps = (await bilan.lit(bilan.sam)).json()

    assert corps["complete_days"] == 7
    assert corps["averages"] == {
        "energy_kcal": 1900,
        "protein_g": 130,
        "goal": SAM_GOAL,
        "variable_goal": False,
    }
    assert corps["in_goals"] == {"days": 7, "out_of": 7}
    assert {jour["in_goals"] for jour in corps["days"]} == {True}
    assert corps["phrase"] == "great_week"
    assert corps["streak"] == {"days": 7, "counts_today": False}


async def test_2_jours_complets_sur_7_c_est_peu(bilan: Bilan) -> None:
    bilan.jour_complet(bilan.sam, 2, 1900, 130)
    bilan.jour_complet(bilan.sam, 5, 1900, 130)

    corps = (await bilan.lit(bilan.sam)).json()

    assert (corps["complete_days"], corps["phrase"]) == (2, "few_complete_days")


async def test_un_yaourt_seul_ne_compte_pas_rien_rien_et_un_yaourt_compte_tel_quel(bilan: Bilan) -> None:
    # Critère 9.
    bilan.repas(bilan.sam, bilan.jour(3), "collation", 60, 4)
    bilan.repas(bilan.sam, bilan.jour(2), "dejeuner")
    bilan.repas(bilan.sam, bilan.jour(2), "diner")
    bilan.repas(bilan.sam, bilan.jour(2), "collation", 60, 4)

    corps = (await bilan.lit(bilan.sam)).json()

    assert le_jour(corps, bilan.jour(3))["complete"] is False
    assert le_jour(corps, bilan.jour(2)) | {"day": None} == {
        "day": None,
        "complete": True,
        "marked": False,
        "energy_kcal": 60,
        "protein_g": 4,
        "goal": None,
        "in_goals": None,
    }
    assert (corps["complete_days"], corps["averages"]["energy_kcal"], corps["averages"]["protein_g"]) == (
        1,
        60,
        4,
    )


async def test_153_sur_160_g_n_est_pas_dans_les_objectifs(bilan: Bilan) -> None:
    # Critère 34.
    bilan.objectif(bilan.sam, 2400, 160, bilan.jour(60))
    bilan.jour_complet(bilan.sam, 1, 2300, 153)

    corps = (await bilan.lit(bilan.sam)).json()

    assert le_jour(corps, bilan.jour(1))["in_goals"] is False
    assert corps["in_goals"] == {"days": 0, "out_of": 1}


async def test_un_objectif_regle_en_cours_de_semaine_sort_les_jours_d_avant_du_sur_n(bilan: Bilan) -> None:
    # Critère 54 : réglé il y a cinq jours, il vaut dès ce jour-là ; les deux jours d'avant n'ont rien.
    bilan.objectif(bilan.sam, 2000, 120, bilan.jour(5))
    for ecart in range(1, 8):
        bilan.jour_complet(bilan.sam, ecart, 1900, 130)

    corps = (await bilan.lit(bilan.sam)).json()

    assert [jour["goal"] for jour in corps["days"]] == [None, None, *[SAM_GOAL] * 5]
    assert [jour["in_goals"] for jour in corps["days"]] == [None, None, *[True] * 5]
    assert (corps["complete_days"], corps["in_goals"]) == (7, {"days": 5, "out_of": 5})
    # La moyenne prend les sept jours : à côté d'elle, l'objectif a changé dans la période.
    assert (corps["averages"]["goal"], corps["averages"]["variable_goal"]) == (None, True)


async def test_un_objectif_change_juge_chaque_jour_contre_le_sien(bilan: Bilan) -> None:
    # Critère 10 : 2 300 kcal dépassent l'ancien objectif, pas le nouveau.
    bilan.objectif(bilan.sam, 2000, 120, bilan.jour(60))
    bilan.objectif(bilan.sam, 2600, 120, bilan.jour(3))
    for ecart in range(1, 8):
        bilan.jour_complet(bilan.sam, ecart, 2300, 130)

    corps = (await bilan.lit(bilan.sam)).json()

    assert [jour["in_goals"] for jour in corps["days"]] == [False] * 4 + [True] * 3
    assert corps["in_goals"] == {"days": 3, "out_of": 7}
    assert corps["averages"] == {"energy_kcal": 2300, "protein_g": 130, "goal": None, "variable_goal": True}
    # Les écarts : quatre jours à +300, trois à -300.
    assert corps["phrase"] == "energy_above"


async def test_un_jour_marque_reste_incomplet_hors_des_moyennes(bilan: Bilan) -> None:
    bilan.jour_complet(bilan.sam, 1, 1900, 130)
    bilan.jour_complet(bilan.sam, 2, 900, 30)
    bilan.fabrique.admin.execute(
        "insert into public.day_not_noted (person_id, day, created_at) values (%s, %s, now())",
        (bilan.sam, bilan.jour(2)),
    )

    corps = (await bilan.lit(bilan.sam)).json()

    assert le_jour(corps, bilan.jour(2)) | {"day": None} == {
        "day": None,
        "complete": False,
        "marked": True,
        "energy_kcal": 900,
        "protein_g": 30,
        "goal": None,
        "in_goals": None,
    }
    assert (corps["complete_days"], corps["averages"]["energy_kcal"]) == (1, 1900)


async def test_la_serie_compte_rien_et_le_foyer_compte_ses_parts_jetees(bilan: Bilan) -> None:
    bilan.repas(bilan.sam, bilan.jour(2), "dejeuner", 600, 30)
    bilan.repas(bilan.sam, bilan.jour(1), "diner")
    bilan.repas(bilan.sam, bilan.jour(0), "dejeuner")
    bilan.jetee_hier()

    corps = (await bilan.lit(bilan.sam)).json()

    assert corps["streak"] == {"days": 3, "counts_today": True}
    assert corps["discarded"] == 1


async def test_sam_lit_le_bilan_de_lea_tel_qu_elle_le_lit(bilan: Bilan) -> None:
    # Critère 55 et D13 : en lecture ; il n'y a rien à écrire ici.
    bilan.objectif(bilan.lea, 1800, 90, bilan.jour(60))
    bilan.jour_complet(bilan.lea, 1, 1700, 95)
    bilan.jour_complet(bilan.sam, 1, 2500, 100)

    de_lea = await bilan.lit(bilan.lea)
    par_sam = await bilan.lit(bilan.sam, person_id=str(bilan.lea))

    assert par_sam.status_code == 200
    assert par_sam.json() | {"server_now": None} == de_lea.json() | {"server_now": None}
    assert par_sam.json()["person_id"] == str(bilan.lea)
    assert le_jour(par_sam.json(), bilan.jour(1))["energy_kcal"] == 1700
    assert par_sam.headers["etag"] == de_lea.headers["etag"]
    soi = await bilan.lit(bilan.sam, person_id=str(bilan.sam))
    assert soi.json() | {"server_now": None} == (await bilan.lit(bilan.sam)).json() | {"server_now": None}


@pytest.mark.parametrize("inconnu", ["eve", "personne"])
async def test_une_personne_hors_du_foyer_est_introuvable(bilan: Bilan, inconnu: str) -> None:
    person_id = bilan.eve if inconnu == "eve" else uuid4()
    bilan.jour_complet(bilan.eve, 1, 1700, 95)

    reponse = await bilan.lit(bilan.sam, person_id=str(person_id))

    assert reponse.status_code == 404
    assert reponse.json()["code"] == "introuvable"
    assert "1700" not in corps_sans_instance(reponse)


async def test_l_etiquette_ignore_l_heure_et_rend_304(bilan: Bilan) -> None:
    bilan.jour_complet(bilan.sam, 1, 1900, 130)
    premiere = await bilan.lit(bilan.sam)
    etag = premiere.headers["etag"]

    seconde = await bilan.client.get(
        REVIEW, headers=cookie(bilan.fabrique.session(bilan.sam)) | {"If-None-Match": etag}
    )

    assert seconde.status_code == 304
    bilan.jour_complet(bilan.sam, 2, 1900, 130)
    assert (await bilan.lit(bilan.sam)).headers["etag"] != etag


@pytest.mark.parametrize("params", [{"period": "last_3_days"}, {"person_id": "lea"}])
async def test_un_parametre_inconnu_est_un_422(bilan: Bilan, params: dict[str, str]) -> None:
    assert (await bilan.lit(bilan.sam, **params)).status_code == 422
