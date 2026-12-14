"""« Je ne note pas ce jour » (D22) et les parts prises (D21) : `PUT`/`DELETE /me/day-marks/{day}` et
`POST /me/taken-notices/reads` (W13c2, W13c3).

Sam et Léa ont un foyer ; Eve, un autre. Tout se lit et s'écrit à l'heure de la base. Le marquage, les jours
à renseigner, les avis écrits en mangeant et leurs verrous sont éprouvés par
`tests/db/jour-et-parts-prises.test.ts` ; ici, les routes.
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

MARQUES = "/api/v1/me/day-marks"
LECTURES = "/api/v1/me/taken-notices/reads"
SEMAINE = "/api/v1/me/week"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


@dataclass
class Foyer:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID

    def il_y_a(self, jours: int) -> date:
        ligne = self.fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
        assert ligne is not None
        aujourdhui: date = ligne[0]
        return aujourdhui - timedelta(days=jours)

    def entetes(self, personne: UUID, cle: UUID | None = None) -> dict[str, str]:
        return cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'}

    async def marque(self, personne: UUID, jour: date | str, cle: UUID | None = None) -> httpx.Response:
        return await self.client.put(f"{MARQUES}/{jour}", headers=self.entetes(personne, cle))

    async def demarque(self, personne: UUID, jour: date) -> httpx.Response:
        entetes = cookie(self.fabrique.session(personne)) | ECRITURE
        return await self.client.delete(f"{MARQUES}/{jour}", headers=entetes)

    async def lit(self, personne: UUID, ids: list[Any], cle: UUID | None = None) -> httpx.Response:
        corps = {"ids": [str(i) for i in ids]}
        return await self.client.post(LECTURES, json=corps, headers=self.entetes(personne, cle))

    async def semaine(self, personne: UUID) -> dict[str, Any]:
        reponse = await self.client.get(SEMAINE, headers=cookie(self.fabrique.session(personne)))
        assert reponse.status_code == 200
        corps: dict[str, Any] = reponse.json()
        return corps

    def marques(self, personne: UUID) -> list[date]:
        lignes = self.fabrique.admin.execute(
            "select day from public.day_not_noted where person_id = %s order by day", (personne,)
        ).fetchall()
        return [ligne[0] for ligne in lignes]

    def avis(self, proprio: UUID, foyer: UUID | None = None) -> UUID:
        """Un avis : Sam a mangé la part que le dîner d'aujourd'hui de `proprio` portait."""
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.portion_taken_notice"
            " (id, household_id, owner_id, taken_by, dish_id, day, meal, created_at)"
            " values (%s, %s, %s, %s, gen_random_uuid(), private.jour_de_paris(public.maintenant()), 'diner',"
            " public.maintenant())",
            (identifiant, foyer or self.foyer, proprio, self.sam),
        )
        return identifiant

    def lus(self) -> list[UUID]:
        lignes = self.fabrique.admin.execute(
            "select id from public.portion_taken_notice where read_at is not null and household_id = %s"
            " order by id",
            (self.foyer,),
        ).fetchall()
        return [ligne[0] for ligne in lignes]


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    fabrique.recule_l_arrivee(sam, lea, eve)
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, eve)


async def test_marquer_un_jour_le_sort_de_la_bulle_et_le_rejeu_rend_la_meme_reponse(foyer: Foyer) -> None:
    avant = (await foyer.semaine(foyer.sam))["bubble"]
    cle = uuid4()

    reponse = await foyer.marque(foyer.sam, foyer.il_y_a(2), cle)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps | {"week_patch": None} == {
        "outcome": "done",
        "day": foyer.il_y_a(2).isoformat(),
        "marked": True,
        "week_patch": None,
    }
    assert avant["kind"] == corps["week_patch"]["bubble"]["kind"] == "uncaught_meals"
    assert corps["week_patch"]["bubble"]["count"] == avant["count"] - 2
    assert foyer.marques(foyer.sam) == [foyer.il_y_a(2)]
    assert foyer.marques(foyer.lea) == []
    rejeu = await foyer.marque(foyer.sam, foyer.il_y_a(2), cle)
    assert (rejeu.status_code, rejeu.json()) == (200, corps)
    encore = await foyer.marque(foyer.sam, foyer.il_y_a(2))
    assert (encore.status_code, encore.json()["outcome"]) == (200, "already_done")


async def test_je_le_note_finalement_rend_le_jour_et_se_rejoue_sans_effet(foyer: Foyer) -> None:
    await foyer.marque(foyer.sam, foyer.il_y_a(1))

    reponse = await foyer.demarque(foyer.sam, foyer.il_y_a(1))

    assert reponse.status_code == 200
    assert reponse.json() | {"week_patch": None} == {
        "outcome": "done",
        "day": foyer.il_y_a(1).isoformat(),
        "marked": False,
        "week_patch": None,
    }
    assert foyer.marques(foyer.sam) == []
    encore = await foyer.demarque(foyer.sam, foyer.il_y_a(1))
    assert (encore.status_code, encore.json()["outcome"]) == (200, "already_done")


@pytest.mark.parametrize("jours", [8, -1])
async def test_un_jour_de_plus_de_sept_jours_ou_a_venir_est_un_422_cible_impossible(
    foyer: Foyer, jours: int
) -> None:
    marque = await foyer.marque(foyer.sam, foyer.il_y_a(jours))
    demarque = await foyer.demarque(foyer.sam, foyer.il_y_a(jours))

    for reponse in (marque, demarque):
        assert reponse.status_code == 422
        assert reponse.json()["code"] == "cible_impossible"
    assert foyer.marques(foyer.sam) == []


async def test_un_jour_qui_n_en_est_pas_un_est_un_422(foyer: Foyer) -> None:
    reponse = await foyer.marque(foyer.sam, "2026-02-30")

    assert reponse.status_code == 422


async def test_marquer_sans_cle_d_idempotence_est_un_400(foyer: Foyer) -> None:
    entetes = cookie(foyer.fabrique.session(foyer.sam)) | ECRITURE
    reponse = await foyer.client.put(f"{MARQUES}/{foyer.il_y_a(1)}", headers=entetes)

    assert reponse.status_code == 400
    assert reponse.json()["code"] == "cle_idempotence_manquante"
    assert foyer.marques(foyer.sam) == []


async def test_lea_lit_ses_avis_la_bulle_se_tait_et_le_rejeu_rend_la_meme_reponse(foyer: Foyer) -> None:
    un, deux = foyer.avis(foyer.lea), foyer.avis(foyer.lea)
    bulle = (await foyer.semaine(foyer.lea))["bubble"]
    assert (bulle["kind"], sorted(bulle["ids"])) == ("part_taken", sorted(str(i) for i in (un, deux)))
    cle = uuid4()

    reponse = await foyer.lit(foyer.lea, [un, deux], cle)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["outcome"] == "done"
    assert corps["week_patch"]["bubble"]["kind"] != "part_taken"
    assert foyer.lus() == sorted([un, deux])
    rejeu = await foyer.lit(foyer.lea, [un, deux], cle)
    assert (rejeu.status_code, rejeu.json()) == (200, corps)
    encore = await foyer.lit(foyer.lea, [un])
    assert (encore.status_code, encore.json()["outcome"]) == (200, "already_done")


async def test_un_avis_qui_n_est_pas_a_moi_est_un_404_et_rien_n_est_lu(foyer: Foyer) -> None:
    de_lea = foyer.avis(foyer.lea)

    for personne in (foyer.sam, foyer.eve):
        reponse = await foyer.lit(personne, [de_lea])
        assert reponse.status_code == 404
        assert reponse.json()["code"] == "introuvable"
    assert foyer.lus() == []


@pytest.mark.parametrize(
    "ids",
    [[], ["doublon", "doublon"], ["pas-un-uuid"], [str(uuid4()) for _ in range(51)]],
    ids=["vide", "doublon", "pas_un_uuid", "trop_long"],
)
async def test_une_liste_hors_contrat_est_un_422(foyer: Foyer, ids: list[str]) -> None:
    avis = str(foyer.avis(foyer.lea))
    envoyes = [avis if i == "doublon" else i for i in ids]

    reponse = await foyer.lit(foyer.lea, envoyes)

    assert reponse.status_code == 422
    assert foyer.lus() == []
