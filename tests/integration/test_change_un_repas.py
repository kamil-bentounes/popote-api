"""Changer un repas de la semaine (W12, S3, § 5.2) : `GET /meal-choices`, la liste « Un autre plat »,
`POST /meal-changes`, la feuille du repas, et `POST /meal-moves`, glisser une carte sur un autre repas.

Sam et Léa ont un foyer ; Eve, un autre. Tout se lit et s'écrit à l'heure de la base : les cas s'y comptent
depuis son jour, et changent des repas d'après aujourd'hui, jamais celui du moment. L'ordre des plats, le
choix de la part, les refus et les verrous sont éprouvés par `tests/db/change-un-repas.test.ts` ; ici, les
routes.
"""

import json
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
CHANGES = "/api/v1/meal-changes"
MOVES = "/api/v1/meal-moves"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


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

    async def change(self, personne: UUID, corps: Any, cle: UUID | None = None) -> httpx.Response:
        return await self._ecrit(CHANGES, personne, corps, cle)

    async def deplace(self, personne: UUID, corps: Any, cle: UUID | None = None) -> httpx.Response:
        return await self._ecrit(MOVES, personne, corps, cle)

    async def _ecrit(self, route: str, personne: UUID, corps: Any, cle: UUID | None) -> httpx.Response:
        entetes = (
            cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'}
        )
        return await self.client.post(route, json=corps, headers=entetes)

    def part(
        self,
        label: str,
        *,
        dans: int,
        pour: UUID | None = None,
        foyer: UUID | None = None,
        lieu: str = "frigo",
    ) -> UUID:
        """Une part au frigo (ou au congélateur), bonne encore `dans` jours."""
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g, carb_g,"
            " fat_g, for_user_id, due_on, location, frozen_at)"
            " values (%s, %s, %s, 340, 480, 31, 5, 40, 15, %s,"
            " private.jour_de_paris(public.maintenant()) + %s, %s,"
            " case when %s = 'congelateur' then now() end)",
            (identifiant, foyer or self.foyer, label, pour, dans, lieu, lieu),
        )
        return identifiant

    def plat(self, part: UUID) -> str:
        ligne = self.fabrique.admin.execute(
            "select dish_id from public.portion where id = %s", (part,)
        ).fetchone()
        assert ligne is not None
        return str(ligne[0])

    def case(
        self,
        personne: UUID,
        jour: date,
        part: UUID | None = None,
        etat: str = "prevu",
        *,
        away: bool = False,
        repas: str = "diner",
    ) -> int:
        """La case de `jour` (le soir sauf mention), et sa version."""
        ligne = self.fabrique.admin.execute(
            "insert into public.meal_slot"
            " (household_id, user_profile_id, day, meal, state, eaten_at, portion_id, away)"
            " values (%s, %s, %s, %s, %s, case when %s = 'mange' then now() end, %s, %s)"
            " returning version",
            (self.foyer, personne, jour, repas, etat, etat, part, away),
        ).fetchone()
        assert ligne is not None
        version: int = ligne[0]
        return version

    def cases(self) -> list[tuple[Any, ...]]:
        return self.fabrique.admin.execute(
            "select user_profile_id, day, meal, state, portion_id, away from public.meal_slot"
            " where household_id = %s order by day, meal, user_profile_id",
            (self.foyer,),
        ).fetchall()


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


def repas(reponse: dict[str, Any], jour: date, personne: UUID) -> dict[str, Any]:
    """Le repas du soir de `jour` de `personne`, tel que le morceau de semaine rendu le montre."""
    journee = next(d for d in reponse["week_patch"]["days"] if d["day"] == jour.isoformat())
    soir = next(m for m in journee["meals"] if m["meal"] == "dinner")
    case: dict[str, Any] = next(s for s in soir["slots"] if s["person_id"] == str(personne))
    return case


def changement(jour: date, *convives: dict[str, Any], meal: str = "dinner") -> dict[str, Any]:
    return {"id": str(uuid4()), "day": jour.isoformat(), "meal": meal, "persons": list(convives)}


def convive(personne: UUID, plan: dict[str, Any], version: int = 0) -> dict[str, Any]:
    return {"person_id": str(personne), "slot_version": version, "plan": plan}


async def test_sam_seul_la_part_de_lea_redevient_libre(foyer: Foyer) -> None:
    """Critère 4."""
    demain = foyer.aujourdhui() + timedelta(days=1)
    gratin = foyer.part("Gratin dauphinois", dans=3)
    de_lea = foyer.part("Gratin dauphinois", dans=3)
    foyer.case(foyer.sam, demain, gratin)
    version = foyer.case(foyer.lea, demain, de_lea)

    reponse = await foyer.change(
        foyer.sam, changement(demain, convive(foyer.lea, {"kind": "empty"}, version))
    )

    assert reponse.status_code == 201
    corps = reponse.json()
    assert (corps["outcome"], corps["meals"]) == ("done", [{"day": demain.isoformat(), "meal": "dinner"}])
    assert corps["consequences"] == [
        {"code": "part_released", "person_id": str(foyer.lea), "dish_id": foyer.plat(de_lea)}
    ]
    assert repas(corps, demain, foyer.lea)["state"] == "nothing_planned"
    assert repas(corps, demain, foyer.sam)["state"] == "planned"
    choix = await foyer.choix(foyer.sam, demain_soir(foyer, person_id=str(foyer.lea)))
    assert [c["portion_id"] for c in choix.json()["choices"]] == [str(de_lea)]


async def test_autre_chose_garde_le_libelle_net(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)

    reponse = await foyer.change(
        foyer.sam, changement(demain, convive(foyer.sam, {"kind": "other", "label": " \tResto\u0007 "}))
    )

    assert reponse.status_code == 201
    assert repas(reponse.json(), demain, foyer.sam)["plan"] == {"kind": "other", "label": "Resto"}


async def test_une_part_congelee_dit_quand_la_sortir(foyer: Foyer) -> None:
    jour = foyer.aujourdhui() + timedelta(days=2)
    chili = foyer.part("Chili sin carne", dans=60, lieu="congelateur")

    reponse = await foyer.change(
        foyer.sam,
        changement(jour, convive(foyer.sam, {"kind": "portion", "dish_id": foyer.plat(chili)}), meal="lunch"),
    )

    assert reponse.status_code == 201
    assert reponse.json()["consequences"] == [
        {
            "code": "take_out_needed",
            "dish_id": foyer.plat(chili),
            "day": jour.isoformat(),
            "meal": "lunch",
            "take_out_on": (jour - timedelta(days=1)).isoformat(),
        }
    ]


async def test_le_rejeu_a_trois_niveaux_n_ecrit_jamais_deux_fois(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    part = foyer.part("Gratin dauphinois", dans=3)
    corps, cle = (
        changement(demain, convive(foyer.sam, {"kind": "portion", "dish_id": foyer.plat(part)})),
        uuid4(),
    )
    premiere = await foyer.change(foyer.sam, corps, cle)
    cases = foyer.cases()

    meme_cle = await foyer.change(foyer.sam, corps, cle)
    autre_cle = await foyer.change(foyer.sam, corps)
    # Rechargée, la page a perdu la clé et l'identifiant : la version d'avant n'est plus celle de la case.
    recharge = await foyer.change(foyer.sam, corps | {"id": str(uuid4())})

    assert premiere.status_code == 201
    assert (meme_cle.status_code, meme_cle.content) == (201, premiere.content)
    assert (autre_cle.status_code, autre_cle.json()["outcome"], autre_cle.json()["consequences"]) == (
        200,
        "already_done",
        [],
    )
    assert (recharge.status_code, recharge.json()["code"]) == (409, "semaine_changee")
    assert repas(recharge.json(), demain, foyer.sam)["version"] == 1
    assert foyer.cases() == cases


async def test_l_identifiant_d_un_autre_contenu_est_pris(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    corps = changement(demain, convive(foyer.sam, {"kind": "away"}))
    assert (await foyer.change(foyer.sam, corps)).status_code == 201

    reponse = await foyer.change(foyer.lea, corps | {"persons": [convive(foyer.lea, {"kind": "away"})]})

    assert (reponse.status_code, reponse.json()["code"]) == (409, "identifiant_deja_utilise")


async def test_plus_de_part_dit_pour_qui_et_rend_la_semaine(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    gratin = foyer.part("Gratin dauphinois", dans=3)
    foyer.case(foyer.sam, demain, gratin)
    cases = foyer.cases()

    reponse = await foyer.change(
        foyer.sam, changement(demain, convive(foyer.lea, {"kind": "portion", "dish_id": foyer.plat(gratin)}))
    )

    assert reponse.status_code == 409
    corps = reponse.json()
    assert (corps["code"], corps["person_ids"], corps["dish_id"]) == (
        "plus_de_part",
        [str(foyer.lea)],
        foyer.plat(gratin),
    )
    assert repas(corps, demain, foyer.lea)["state"] == "nothing_planned"
    assert foyer.cases() == cases


async def test_la_seule_part_va_a_qui_elle_est_destinee_avant_un_autre_convive(foyer: Foyer) -> None:
    """verif-banc T3-42 : la seule part, marquée pour l'un, n'est pas prise par le convive trié avant lui."""
    demain = foyer.aujourdhui() + timedelta(days=1)
    avant, destinataire = sorted((foyer.sam, foyer.lea), key=str)
    riz = foyer.part("Riz poulet", dans=3, pour=destinataire)
    plan = {"kind": "portion", "dish_id": foyer.plat(riz)}
    cases = foyer.cases()

    refus = await foyer.change(
        destinataire, changement(demain, convive(avant, plan), convive(destinataire, plan))
    )

    assert refus.status_code == 409
    assert (refus.json()["code"], refus.json()["person_ids"]) == ("plus_de_part", [str(avant)])
    assert foyer.cases() == cases
    pour_elle = await foyer.change(destinataire, changement(demain, convive(destinataire, plan)))
    assert pour_elle.status_code == 201
    assert repas(pour_elle.json(), demain, destinataire)["plan"]["portion_id"] == str(riz)


async def test_un_repas_note_ne_se_change_pas(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    version = foyer.case(foyer.lea, demain, etat="mange")

    reponse = await foyer.change(foyer.sam, changement(demain, convive(foyer.lea, {"kind": "away"}, version)))

    assert reponse.status_code == 409
    corps = reponse.json()
    assert (corps["code"], corps["person_ids"]) == ("repas_note", [str(foyer.lea)])
    assert repas(corps, demain, foyer.lea)["state"] == "eaten_other"


async def test_une_part_ne_se_pose_pas_apres_sa_date(foyer: Foyer) -> None:
    jour = foyer.aujourdhui() + timedelta(days=3)
    part = foyer.part("Lasagnes aux légumes", dans=2)

    reponse = await foyer.change(
        foyer.sam, changement(jour, convive(foyer.sam, {"kind": "portion", "dish_id": foyer.plat(part)}))
    )

    assert reponse.status_code == 422
    corps = reponse.json()
    assert (corps["code"], corps["dish_id"], corps["due_on"]) == (
        "trop_tard",
        foyer.plat(part),
        (jour - timedelta(days=1)).isoformat(),
    )
    assert "week_patch" not in corps
    assert foyer.cases() == []


@pytest.mark.parametrize(
    ("jours", "meal", "status", "code"),
    [(-1, "dinner", 422, "repas_passe"), (7, "lunch", 422, "cible_impossible")],
)
async def test_un_repas_passe_ou_trop_lointain_ne_se_change_pas(
    foyer: Foyer, jours: int, meal: str, status: int, code: str
) -> None:
    jour = foyer.aujourdhui() + timedelta(days=jours)

    reponse = await foyer.change(foyer.sam, changement(jour, convive(foyer.sam, {"kind": "away"}), meal=meal))

    assert (reponse.status_code, reponse.json()["code"]) == (status, code)


async def test_le_repas_d_une_personne_d_un_autre_foyer_ne_se_change_pas(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)

    reponse = await foyer.change(foyer.sam, changement(demain, convive(foyer.eve, {"kind": "away"})))

    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")


@pytest.mark.parametrize(
    "envoi",
    [
        {"persons": []},
        {"meal": "diner"},
        {"persons": [{"person_id": "S", "slot_version": 0, "plan": {"kind": "resto"}}]},
        {"persons": [{"person_id": "S", "slot_version": -1, "plan": {"kind": "away"}}]},
        {"persons": [{"person_id": "S", "slot_version": 0, "plan": {"kind": "away", "label": "Resto"}}]},
        {"persons": [{"person_id": "S", "slot_version": 0, "plan": {"kind": "other", "label": "x" * 81}}]},
        {"persons": [{"person_id": "S", "slot_version": 0, "plan": {"kind": "other", "label": "\u0007 "}}]},
        {"persons": [{"person_id": "S", "slot_version": 0, "plan": {"kind": "portion"}}]},
        {"persons": [{"person_id": "S", "slot_version": 0, "plan": {"kind": "away"}}] * 3},
        {"persons": [{"person_id": "S", "slot_version": 0, "plan": {"kind": "away"}}] * 2},
        {"household_id": "H"},
    ],
)
async def test_le_corps_est_une_liste_blanche(foyer: Foyer, envoi: dict[str, Any]) -> None:
    corps = changement(foyer.aujourdhui() + timedelta(days=1)) | envoi
    for convive_ in corps["persons"]:
        convive_["person_id"] = str(foyer.sam)

    reponse = await foyer.change(foyer.sam, corps)

    assert reponse.status_code == 422
    assert foyer.cases() == []


def bout(jour: date, *convives: tuple[UUID, int], meal: str = "dinner") -> dict[str, Any]:
    """Un bout du déplacement : un repas, et la version lue de la case de chaque convive."""
    personnes = [{"person_id": str(personne), "slot_version": version} for personne, version in convives]
    return {"day": jour.isoformat(), "meal": meal, "persons": personnes}


def deplacement(depart: dict[str, Any], arrivee: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(uuid4()), "from": depart, "to": arrivee}


async def test_le_curry_glisse_sur_mardi_midi_s_y_pose_et_se_sort_la_veille(foyer: Foyer) -> None:
    """Critère 5."""
    mercredi = foyer.aujourdhui() + timedelta(days=3)
    mardi = mercredi - timedelta(days=1)
    curry = foyer.part("Curry de pois chiches", dans=60, lieu="congelateur")
    version = foyer.case(foyer.sam, mercredi, curry)

    reponse = await foyer.deplace(
        foyer.sam,
        deplacement(bout(mercredi, (foyer.sam, version)), bout(mardi, (foyer.sam, 0), meal="lunch")),
    )

    assert reponse.status_code == 201
    corps = reponse.json()
    assert (corps["outcome"], corps["meals"]) == (
        "done",
        [{"day": mercredi.isoformat(), "meal": "dinner"}, {"day": mardi.isoformat(), "meal": "lunch"}],
    )
    assert corps["consequences"] == [
        {
            "code": "take_out_needed",
            "dish_id": foyer.plat(curry),
            "day": mardi.isoformat(),
            "meal": "lunch",
            "take_out_on": (mardi - timedelta(days=1)).isoformat(),
        }
    ]
    assert repas(corps, mercredi, foyer.sam)["state"] == "nothing_planned"
    assert [(jour, meal, part) for _, jour, meal, _, part, _ in foyer.cases()] == [
        (mardi, "dejeuner", curry),
        (mercredi, "diner", None),
    ]


async def test_sur_un_repas_occupe_les_deux_cartes_s_echangent(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    apres_demain = demain + timedelta(days=1)
    gratin = foyer.part("Gratin dauphinois", dans=5)
    curry = foyer.part("Curry de pois chiches", dans=5)
    depart = foyer.case(foyer.sam, demain, gratin)
    arrivee = foyer.case(foyer.sam, apres_demain, curry)

    reponse = await foyer.deplace(
        foyer.lea, deplacement(bout(demain, (foyer.sam, depart)), bout(apres_demain, (foyer.sam, arrivee)))
    )

    assert (reponse.status_code, reponse.json()["consequences"]) == (201, [])
    assert [part for *_, part, _ in foyer.cases()] == [curry, gratin]


async def test_le_rejeu_d_un_deplacement_a_trois_niveaux_ne_deplace_qu_une_fois(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    version = foyer.case(foyer.sam, demain, foyer.part("Gratin dauphinois", dans=5))
    corps, cle = (
        deplacement(bout(demain, (foyer.sam, version)), bout(demain, (foyer.sam, 0), meal="lunch")),
        uuid4(),
    )
    premiere = await foyer.deplace(foyer.sam, corps, cle)
    cases = foyer.cases()

    meme_cle = await foyer.deplace(foyer.sam, corps, cle)
    autre_cle = await foyer.deplace(foyer.sam, corps)
    recharge = await foyer.deplace(foyer.sam, corps | {"id": str(uuid4())})

    assert premiere.status_code == 201
    assert (meme_cle.status_code, meme_cle.content) == (201, premiere.content)
    assert (autre_cle.status_code, autre_cle.json()["outcome"]) == (200, "already_done")
    assert (recharge.status_code, recharge.json()["code"]) == (409, "semaine_changee")
    assert repas(recharge.json(), demain, foyer.sam)["state"] == "nothing_planned"
    assert foyer.cases() == cases


async def test_pas_possible_pour_lea_si_son_repas_vise_est_pas_la(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    apres_demain = demain + timedelta(days=1)
    de_sam = foyer.case(foyer.sam, demain, foyer.part("Gratin dauphinois", dans=5))
    de_lea = foyer.case(foyer.lea, demain, foyer.part("Gratin dauphinois", dans=5))
    pas_la = foyer.case(foyer.lea, apres_demain, away=True)
    cases = foyer.cases()

    reponse = await foyer.deplace(
        foyer.sam,
        deplacement(
            bout(demain, (foyer.sam, de_sam), (foyer.lea, de_lea)),
            bout(apres_demain, (foyer.sam, 0), (foyer.lea, pas_la)),
        ),
    )

    assert reponse.status_code == 409
    corps = reponse.json()
    assert (corps["code"], corps["person_ids"]) == ("repas_note", [str(foyer.lea)])
    assert repas(corps, apres_demain, foyer.lea)["state"] == "away"
    assert foyer.cases() == cases


async def test_une_part_ne_se_deplace_pas_apres_sa_date(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    lasagnes = foyer.part("Lasagnes aux légumes", dans=2)
    version = foyer.case(foyer.sam, demain, lasagnes)

    reponse = await foyer.deplace(
        foyer.sam,
        deplacement(bout(demain, (foyer.sam, version)), bout(demain + timedelta(days=1), (foyer.sam, 0))),
    )

    assert reponse.status_code == 422
    corps = reponse.json()
    assert (corps["code"], corps["dish_id"], corps["due_on"]) == (
        "trop_tard",
        foyer.plat(lasagnes),
        (demain + timedelta(days=1)).isoformat(),
    )
    assert "week_patch" not in corps


@pytest.mark.parametrize(
    ("jours", "meal", "code"),
    [(-1, "dinner", "repas_passe"), (7, "lunch", "cible_impossible"), (1, "dinner", "cible_impossible")],
)
async def test_une_carte_ne_va_ni_sur_un_repas_passe_ni_au_dela_de_la_semaine_ni_sur_elle_meme(
    foyer: Foyer, jours: int, meal: str, code: str
) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    version = foyer.case(foyer.sam, demain, foyer.part("Gratin dauphinois", dans=5))
    cases = foyer.cases()

    reponse = await foyer.deplace(
        foyer.sam,
        deplacement(
            bout(demain, (foyer.sam, version)),
            bout(foyer.aujourdhui() + timedelta(days=jours), (foyer.sam, 0), meal=meal),
        ),
    )

    assert (reponse.status_code, reponse.json()["code"]) == (422, code)
    assert foyer.cases() == cases


async def test_le_repas_d_une_personne_d_un_autre_foyer_ne_se_deplace_pas(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)

    reponse = await foyer.deplace(
        foyer.sam, deplacement(bout(demain, (foyer.eve, 1)), bout(demain, (foyer.eve, 0), meal="lunch"))
    )

    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")


@pytest.mark.parametrize(
    "envoi",
    [
        {"from_": {"day": "J", "meal": "dinner", "persons": [{"person_id": "S", "slot_version": 1}]}},
        {"to": None},
        {"to": {"day": "J", "meal": "diner", "persons": [{"person_id": "S", "slot_version": 0}]}},
        {"to": {"day": "J", "meal": "lunch", "persons": []}},
        {"to": {"day": "J", "meal": "lunch", "persons": [{"person_id": "S", "slot_version": -1}]}},
        {"to": {"day": "J", "meal": "lunch", "persons": [{"person_id": "S", "slot_version": 0}] * 2}},
        {"to": {"day": "J", "meal": "lunch", "persons": [{"person_id": "L", "slot_version": 0}]}},
        {"to": {"day": "J", "meal": "lunch", "persons": [{"person_id": "S", "slot_version": 0, "plan": {}}]}},
        {"household_id": "H"},
    ],
)
async def test_le_corps_d_un_deplacement_est_une_liste_blanche(foyer: Foyer, envoi: dict[str, Any]) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)
    version = foyer.case(foyer.sam, demain, foyer.part("Gratin dauphinois", dans=5))
    cases = foyer.cases()
    corps = (
        deplacement(bout(demain, (foyer.sam, version)), bout(demain, (foyer.sam, 0), meal="lunch")) | envoi
    )
    lisible = (
        json.dumps(corps)
        .replace('"J"', f'"{demain.isoformat()}"')
        .replace('"S"', f'"{foyer.sam}"')
        .replace('"L"', f'"{foyer.lea}"')
    )

    reponse = await foyer.deplace(foyer.sam, json.loads(lisible))

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert foyer.cases() == cases
