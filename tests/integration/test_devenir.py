"""Répondre plus tard au devenir d'une part (D20, W13c1) : `POST /parts/{portion_id}/fates`.

Sam a noté autre chose que les lasagnes prévues ; la part attend sa réponse (`part_fate_pending`). N'importe
quel membre du foyer répond : « Au frigo », « Au congélateur », « À la poubelle ». Le choix, les verrous et
les offres sont éprouvés par `tests/db/devenir-d-une-part.test.ts` ; ici, la route.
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

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
CHAMPS_DU_PROBLEME = ("type", "title", "status", "detail", "code")


@dataclass
class Foyer:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID

    def part_en_attente(self, *, etat: str = "au_frais", sortie: bool = False) -> tuple[UUID, int]:
        """Une part bonne trois jours encore, prévue hier soir pour Sam, qui a mangé autre chose."""
        ligne = self.fabrique.admin.execute(
            "with jour as (select private.jour_de_paris(public.maintenant()) as aujourdhui)"
            " insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g,"
            " fat_g, state, taken_out_on, due_on)"
            " select %s, 'Lasagnes aux légumes', 340, 480, 31, 5, 40, 15, %s,"
            " case when %s then aujourdhui - 1 end, aujourdhui + 3 from jour returning id, version",
            (self.foyer, etat, sortie),
        ).fetchone()
        assert ligne is not None
        self.fabrique.admin.execute(
            "insert into public.part_fate_pending"
            " (portion_id, household_id, person_id, day, meal, created_at)"
            " values (%s, %s, %s, private.jour_de_paris(public.maintenant()) - 1, 'diner', now())",
            (ligne[0], self.foyer, self.sam),
        )
        return ligne[0], ligne[1]

    async def repond(
        self, personne: UUID, part: UUID, corps: dict[str, Any], cle: UUID | None = None
    ) -> httpx.Response:
        entetes = (
            cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'}
        )
        return await self.client.post(f"/api/v1/parts/{part}/fates", json=corps, headers=entetes)

    def etat(self, part: UUID) -> tuple[Any, ...] | None:
        return self.fabrique.admin.execute(
            "select location, state from public.portion where id = %s", (part,)
        ).fetchone()

    def en_attente(self, part: UUID) -> bool:
        ligne = self.fabrique.admin.execute(
            "select exists (select 1 from public.part_fate_pending where portion_id = %s)", (part,)
        ).fetchone()
        assert ligne is not None
        return bool(ligne[0])


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, eve)


def devenir(version: int, fate: str) -> dict[str, Any]:
    return {"id": str(uuid4()), "version": version, "fate": fate}


def du_probleme(reponse: httpx.Response) -> dict[str, Any]:
    return {champ: reponse.json()[champ] for champ in CHAMPS_DU_PROBLEME}


async def test_lea_met_la_part_de_sam_au_frigo_et_le_prochain_repas_vide_de_sam_est_offert(
    foyer: Foyer,
) -> None:
    lasagnes, version = foyer.part_en_attente()
    corps = devenir(version, "fridge")
    cle = uuid4()

    premiere = await foyer.repond(foyer.lea, lasagnes, corps, cle)
    rejouee = await foyer.repond(foyer.lea, lasagnes, corps, cle)
    renvoyee = await foyer.repond(foyer.lea, lasagnes, corps)

    assert premiere.status_code == 201, premiere.text
    assert premiere.json().keys() == {"outcome", "offer", "week_patch"}
    assert premiere.json()["outcome"] == "done"
    assert premiere.json()["offer"] | {"day": None, "meal": None} == {
        "portion_id": str(lasagnes),
        "person_id": str(foyer.sam),
        "day": None,
        "meal": None,
        "slot_version": 0,
    }
    assert (rejouee.status_code, rejouee.json()) == (201, premiere.json())
    assert renvoyee.status_code == 200
    assert (renvoyee.json()["outcome"], renvoyee.json()["offer"]) == ("already_done", None)
    assert foyer.etat(lasagnes) == ("frigo", "au_frais")
    assert not foyer.en_attente(lasagnes)


async def test_a_la_poubelle_la_part_est_jetee_sans_offre(foyer: Foyer) -> None:
    lasagnes, version = foyer.part_en_attente()

    reponse = await foyer.repond(foyer.sam, lasagnes, devenir(version, "trash"))

    assert reponse.status_code == 201, reponse.text
    assert reponse.json()["offer"] is None
    assert foyer.etat(lasagnes) == ("frigo", "jetee")


async def test_une_part_changee_depuis_la_lecture_est_un_409_avec_la_fiche(foyer: Foyer) -> None:
    lasagnes, version = foyer.part_en_attente()

    reponse = await foyer.repond(foyer.sam, lasagnes, devenir(version + 1, "trash"))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees")
    assert [part["portion_id"] for part in reponse.json()["dish"]["portions"]] == [str(lasagnes)]
    assert foyer.en_attente(lasagnes)


async def test_au_congelateur_une_part_sortie_est_un_409_part_non_eligible_qui_dit_pourquoi(
    foyer: Foyer,
) -> None:
    curry, version = foyer.part_en_attente(etat="decongelee", sortie=True)

    reponse = await foyer.repond(foyer.sam, curry, devenir(version, "freezer"))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_non_eligible")
    assert reponse.json()["parts"] == [{"portion_id": str(curry), "reason": "taken_out"}]
    assert reponse.json()["dish"] is not None
    assert foyer.etat(curry) == ("frigo", "decongelee")
    assert foyer.en_attente(curry)


async def test_la_part_d_un_autre_foyer_se_lit_comme_une_inconnue(foyer: Foyer) -> None:
    lasagnes, version = foyer.part_en_attente()

    d_ailleurs = await foyer.repond(foyer.eve, lasagnes, devenir(version, "trash"))
    inconnue = await foyer.repond(foyer.sam, uuid4(), devenir(version, "trash"))

    assert (inconnue.status_code, inconnue.json()["code"]) == (404, "introuvable")
    assert du_probleme(d_ailleurs) == du_probleme(inconnue)
    assert foyer.en_attente(lasagnes)


@pytest.mark.parametrize("ecart", [{"version": 0}, {"version": 2**31}, {"fate": "keep"}, {"fate": None}])
async def test_un_corps_hors_contrat_est_un_422(foyer: Foyer, ecart: dict[str, Any]) -> None:
    lasagnes, version = foyer.part_en_attente()

    reponse = await foyer.repond(foyer.sam, lasagnes, devenir(version, "trash") | ecart)

    assert reponse.status_code == 422
    assert foyer.en_attente(lasagnes)
