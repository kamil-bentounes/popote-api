"""`GET /days/{day}` : le détail d'un jour, pour moi ou pour l'autre membre (plan « Semaine et Frigo », W10).

`public.jour_detail` rend le jour à l'heure de la base, et rien pour une personne hors du foyer. Ce qu'elle
range (les blocs, les codes d'état, l'objectif de ce jour-là, la saisie de l'autre lue sans la RLS) est
éprouvé par `tests/db/jour-detail.test.ts` ; ici, la route : la forme de la réponse, la garde du foyer,
ce qui se change, l'étiquette.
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

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


@dataclass
class Jour:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    aujourdhui: date

    async def lit(self, lecteur: UUID, day: date, **params: str) -> httpx.Response:
        return await self.client.get(
            f"/api/v1/days/{day.isoformat()}", params=params, headers=cookie(self.fabrique.session(lecteur))
        )

    def jour(self, ecart: int) -> date:
        """Le jour `ecart` jours avant aujourd'hui (après, si `ecart` est négatif)."""
        return self.aujourdhui - timedelta(days=ecart)

    async def note(self, personne: UUID, day: date, meal: str, *items: dict[str, Any]) -> UUID:
        """Note un repas (`lunch`, `dinner`) comme « Aujourd'hui » ; rend l'identifiant de la saisie."""
        entree = uuid4()
        corps = {
            "id": str(entree),
            "day": day.isoformat(),
            "meal": meal,
            "habit_id": None,
            "items": list(items),
        }
        reponse = await self.client.post(
            "/api/v1/me/meal-entries",
            json=corps,
            headers=cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
        )
        assert reponse.status_code == 201, reponse.text
        return entree

    async def rien(self, personne: UUID, day: date, meal: str) -> UUID:
        """Répond « Rien » au rattrapage d'un repas sans case ; rend l'identifiant de la saisie écrite."""
        corps = {
            "id": str(uuid4()),
            "person_id": str(personne),
            "day": day.isoformat(),
            "meal": meal,
            "slot_version": 0,
            "answer": "nothing",
        }
        reponse = await self.client.post(
            "/api/v1/catch-up-answers",
            json=corps,
            headers=cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
        )
        assert reponse.status_code == 201, reponse.text
        ligne = self.fabrique.admin.execute(
            "select id from public.meal_entry where person_id = %s and day = %s and kind = 'nothing'",
            (personne, day),
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    async def annule(self, personne: UUID, saisie: dict[str, Any]) -> httpx.Response:
        return await self.client.post(
            f"/api/v1/me/meal-entries/{saisie['id']}/cancellations",
            json={"entry_version": saisie["version"]},
            headers=cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
        )

    def part(self, label: str, kcal: int, protein: int) -> UUID:
        ligne = self.fabrique.admin.execute(
            "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
            " expires_at) values (%s, %s, 340, %s, %s, 5, 40, 15, now() + interval '3 days') returning id",
            (self.foyer, label, kcal, protein),
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def plat_de(self, portion: UUID) -> UUID:
        ligne = self.fabrique.admin.execute(
            "select dish_id from public.portion where id = %s", (portion,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def version_de(self, portion: UUID) -> int:
        ligne = self.fabrique.admin.execute(
            "select version from public.portion where id = %s", (portion,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def case(self, personne: UUID, day: date, meal: str, portion: UUID | None = None) -> UUID:
        ligne = self.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
            " values (%s, %s, %s, %s, 'prevu', %s) returning id",
            (self.foyer, personne, day, meal, portion),
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def extra_d_avant(self, slot: UUID, label: str, kcal: int, protein: int) -> UUID:
        """Un extra écrit par l'ancienne appli : sans saisie."""
        ligne = self.fabrique.admin.execute(
            "insert into public.meal_extra (household_id, meal_slot_id, label, grams, kcal, protein_g)"
            " values (%s, %s, %s, null, %s, %s) returning id",
            (self.foyer, slot, label, kcal, protein),
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def yaourt(self) -> UUID:
        ligne = self.fabrique.admin.execute(
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, 'Yaourt nature', 80, 8, 'pot', 100) returning id",
            (self.foyer,),
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def objectif(self, personne: UUID, energy: int, protein: int, depuis: date) -> None:
        self.fabrique.admin.execute(
            "insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g,"
            " carb_g, fat_g, valid_from)"
            " values (%s, %s, %s, %s, 30, 250, 70, %s::timestamp at time zone 'Europe/Paris')",
            (personne, self.foyer, energy, protein, depuis),
        )

    def extras(self, entree: UUID) -> list[UUID]:
        return [
            ligne[0]
            for ligne in self.fabrique.admin.execute(
                "select extra_id from public.meal_entry_line where entry_id = %s order by item_index",
                (entree,),
            ).fetchall()
        ]


@pytest.fixture
async def jour(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Jour]:
    app = application_de_test(base, monkeypatch)
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(fabrique.foyer()).id
    ligne = fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
    assert ligne is not None
    async with client_de(app) as client:
        yield Jour(client, fabrique, foyer, sam, lea, eve, ligne[0])


def un_yaourt(aliment: UUID, pots: int) -> dict[str, Any]:
    return {"type": "food", "food_id": str(aliment), "quantity": {"amount": pots, "unit": "pot"}}


def un_kebab() -> dict[str, Any]:
    return {
        "type": "free",
        "label": "Kebab-frites",
        "kcal": 950,
        "protein_g": 38,
        "grams": None,
        "estimated": True,
    }


async def test_hier_ses_trois_blocs_ses_lignes_et_ses_jauges_contre_l_objectif(jour: Jour) -> None:
    hier = jour.jour(1)
    jour.objectif(jour.sam, 2000, 120, jour.jour(10))
    gratin = jour.part("Gratin <i>maison</i>", 480, 31)
    jour.case(jour.sam, hier, "dejeuner", gratin)
    midi = await jour.note(jour.sam, hier, "lunch", {"type": "planned_dish", "portion_id": str(gratin)})
    dessert = await jour.note(jour.sam, hier, "lunch", un_yaourt(jour.yaourt(), 2))
    soir = await jour.note(jour.sam, hier, "dinner", un_kebab())
    cafe = jour.extra_d_avant(jour.case(jour.sam, hier, "petit_dejeuner"), "<b>Café</b> & lait", 40, 2)
    (yaourt,) = jour.extras(dessert)
    (kebab,) = jour.extras(soir)

    reponse = await jour.lit(jour.sam, hier)

    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    corps = reponse.json()
    assert corps.pop("server_now")
    slot = {"person_id": str(jour.sam), "needs_noting": False, "set_by": str(jour.sam), "skipped": False}
    plan_du_gratin = {
        "kind": "portion",
        "dish": {
            "dish_id": str(jour.plat_de(gratin)),
            "short_name": "Gratin <i>maison</i>",
            "image_id": None,
        },
        "portion_id": str(gratin),
        "for_person_id": None,
        "label": "Gratin <i>maison</i>",
    }

    def version(bloc: str) -> int:
        valeur: int = corps["blocks"][bloc]["meal"]["version"]
        assert valeur >= 1
        return valeur

    assert corps == {
        "person_id": str(jour.sam),
        "day": hier.isoformat(),
        "future": False,
        "editable": True,
        "complete": True,
        "marked": False,
        "gauges": {"energy_kcal": 1630, "protein_g": 87, "goal": {"energy_kcal": 2000, "protein_g": 120}},
        "blocks": {
            "lunch": {
                "meal": slot | {"version": version("lunch"), "state": "eaten", "plan": plan_du_gratin},
                "nothing_entry": None,
                "lines": [
                    {
                        "line_id": str(gratin),
                        "kind": "portion",
                        "provenance": "portion",
                        "label": "Gratin <i>maison</i>",
                        "quantity": None,
                        "kcal": 480,
                        "protein_g": 31.0,
                        "estimated": False,
                        "values_unknown": False,
                        "entry_id": str(midi),
                        "line_version": 1,
                        "editable": True,
                    },
                    {
                        "line_id": str(yaourt),
                        "kind": "food",
                        "provenance": "known_food",
                        "label": "Yaourt nature \N{MULTIPLICATION SIGN} 2 pots",
                        "quantity": {"amount": 2, "unit": "pot"},
                        "kcal": 160,
                        "protein_g": 16.0,
                        "estimated": False,
                        "values_unknown": False,
                        "entry_id": str(dessert),
                        "line_version": 1,
                        "editable": True,
                    },
                ],
            },
            "dinner": {
                "meal": slot
                | {
                    "version": version("dinner"),
                    "state": "eaten_other",
                    "plan": {"kind": "other", "label": "Kebab-frites"},
                },
                "nothing_entry": None,
                "lines": [
                    {
                        "line_id": str(kebab),
                        "kind": "free",
                        "provenance": "estimate",
                        "label": "Kebab-frites",
                        "quantity": None,
                        "kcal": 950,
                        "protein_g": 38.0,
                        "estimated": True,
                        "values_unknown": False,
                        "entry_id": str(soir),
                        "line_version": 1,
                        "editable": True,
                    }
                ],
            },
            "rest": {
                "lines": [
                    {
                        "line_id": str(cafe),
                        "kind": "free",
                        "provenance": "estimate",
                        "label": "<b>Café</b> & lait",
                        "quantity": None,
                        "kcal": 40,
                        "protein_g": 2.0,
                        "estimated": False,
                        "values_unknown": False,
                        "entry_id": None,
                        "line_version": None,
                        "editable": False,
                    }
                ]
            },
        },
    }


async def test_une_part_aux_valeurs_inconnues_le_dit_sur_sa_ligne_prevue_ou_mangee_en_plus(
    jour: Jour,
) -> None:
    aujourdhui = jour.jour(0)
    gratin = jour.part("Gratin", 480, 31)
    poelee = jour.part("Poêlée express", 0, 0)
    curry = jour.part("Curry", 0, 0)
    jour.fabrique.admin.execute(
        "update public.portion set values_unknown = true, fiber_g = 0, carb_g = 0, fat_g = 0"
        " where id = any(%s)",
        ([poelee, curry],),
    )
    jour.case(jour.sam, aujourdhui, "dejeuner", gratin)
    jour.case(jour.sam, aujourdhui, "diner", poelee)
    await jour.note(jour.sam, aujourdhui, "lunch", {"type": "planned_dish", "portion_id": str(gratin)})
    en_plus = {"type": "chosen_portion", "portion_id": str(curry), "portion_version": jour.version_de(curry)}
    await jour.note(jour.sam, aujourdhui, "lunch", en_plus)
    await jour.note(jour.sam, aujourdhui, "dinner", {"type": "planned_dish", "portion_id": str(poelee)})

    corps = (await jour.lit(jour.sam, aujourdhui)).json()

    def inconnues(bloc: str) -> list[tuple[str, bool]]:
        return [(ligne["label"], ligne["values_unknown"]) for ligne in corps["blocks"][bloc]["lines"]]

    assert inconnues("lunch") == [("Gratin", False), ("Curry", True)]
    assert inconnues("dinner") == [("Poêlée express", True)]


async def test_sam_lit_le_jour_de_lea_tel_qu_elle_le_lit_saisies_comprises(jour: Jour) -> None:
    jour.objectif(jour.lea, 1800, 100, jour.jour(10))
    saisie = await jour.note(jour.lea, jour.jour(1), "lunch", un_kebab())

    par_sam = await jour.lit(jour.sam, jour.jour(1), person_id=str(jour.lea))
    de_lea = await jour.lit(jour.lea, jour.jour(1))

    assert (par_sam.status_code, de_lea.status_code) == (200, 200)
    assert par_sam.headers["etag"] == de_lea.headers["etag"]
    corps = par_sam.json()
    assert corps["person_id"] == str(jour.lea)
    assert corps["gauges"] == {
        "energy_kcal": 950,
        "protein_g": 38,
        "goal": {"energy_kcal": 1800, "protein_g": 100},
    }
    assert [ligne["entry_id"] for ligne in corps["blocks"]["lunch"]["lines"]] == [str(saisie)]


async def test_un_rien_note_se_retire_depuis_le_jour_par_l_un_ou_l_autre(jour: Jour) -> None:
    hier = jour.jour(1)
    saisie = await jour.rien(jour.lea, hier, "lunch")

    corps = (await jour.lit(jour.sam, hier, person_id=str(jour.lea))).json()

    midi = corps["blocks"]["lunch"]
    assert (midi["meal"]["state"], midi["lines"]) == ("nothing_eaten", [])
    assert midi["nothing_entry"] == {"id": str(saisie), "version": 1}
    assert corps["blocks"]["dinner"]["nothing_entry"] is None
    retrait = await jour.annule(jour.sam, midi["nothing_entry"])
    assert retrait.status_code == 200, retrait.text
    relu = (await jour.lit(jour.lea, hier)).json()["blocks"]["lunch"]
    assert (relu["meal"]["state"], relu["nothing_entry"]) == ("nothing_planned", None)


async def test_un_rien_de_l_ancienne_appli_ou_de_plus_de_7_jours_ne_se_retire_pas(jour: Jour) -> None:
    hier, il_y_a_20_jours = jour.jour(1), jour.jour(20)
    jour.fabrique.admin.execute(
        "update public.meal_slot set state = 'saute' where id = %s", (jour.case(jour.sam, hier, "diner"),)
    )
    jour.fabrique.admin.execute(
        "update public.meal_slot set state = 'saute' where id = %s",
        (jour.case(jour.sam, il_y_a_20_jours, "diner"),),
    )
    jour.fabrique.admin.execute(
        "insert into public.meal_entry (id, household_id, person_id, noted_by, day, meal, kind, prev_state,"
        " slot_created, finalisee, contenu)"
        " values (%s, %s, %s, %s, %s, 'diner', 'nothing', 'prevu', false, true, sha256('rien'))",
        (uuid4(), jour.foyer, jour.sam, jour.sam, il_y_a_20_jours),
    )

    for day in (hier, il_y_a_20_jours):
        soir = (await jour.lit(jour.sam, day)).json()["blocks"]["dinner"]
        assert (soir["meal"]["state"], soir["nothing_entry"]) == ("nothing_eaten", None)


async def test_un_jour_a_venir_n_a_pas_de_jauges_et_se_prevoit(jour: Jour) -> None:
    reponse = await jour.lit(jour.sam, jour.jour(-6))

    assert reponse.status_code == 200
    corps = reponse.json()
    assert (corps["future"], corps["editable"], corps["gauges"]) == (True, True, None)
    assert corps["blocks"]["dinner"]["meal"]["state"] == "nothing_planned"


async def test_il_y_a_20_jours_tout_se_lit_et_rien_ne_se_change(jour: Jour) -> None:
    il_y_a_20_jours = jour.jour(20)
    jour.extra_d_avant(jour.case(jour.sam, il_y_a_20_jours, "collation"), "Pomme", 80, 0)

    corps = (await jour.lit(jour.sam, il_y_a_20_jours)).json()

    assert (corps["editable"], corps["gauges"]["energy_kcal"]) == (False, 80)
    assert [(ligne["label"], ligne["editable"]) for ligne in corps["blocks"]["rest"]["lines"]] == [
        ("Pomme", False)
    ]


@pytest.mark.parametrize("hors_du_foyer", ["eve", "inconnue"])
async def test_une_personne_hors_du_foyer_est_introuvable(jour: Jour, hors_du_foyer: str) -> None:
    personne = jour.eve if hors_du_foyer == "eve" else uuid4()

    reponse = await jour.lit(jour.sam, jour.jour(1), person_id=str(personne))

    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    assert str(personne) not in reponse.text


async def test_l_etiquette_ignore_l_heure_rend_304_et_suit_une_note(jour: Jour) -> None:
    premiere = await jour.lit(jour.sam, jour.jour(1))
    etag = premiere.headers["etag"]

    seconde = await jour.client.get(
        f"/api/v1/days/{jour.jour(1).isoformat()}",
        headers=cookie(jour.fabrique.session(jour.sam)) | {"If-None-Match": etag},
    )
    assert seconde.status_code == 304
    await jour.note(jour.sam, jour.jour(1), "dinner", un_kebab())
    assert (await jour.lit(jour.sam, jour.jour(1))).headers["etag"] != etag


@pytest.mark.parametrize(
    ("day", "params"),
    [("2026-02-30", {}), ("hier", {}), ("2026-11-13", {"person_id": "lea"})],
)
async def test_un_jour_ou_une_personne_mal_formes_sont_un_422(
    jour: Jour, day: str, params: dict[str, str]
) -> None:
    reponse = await jour.client.get(
        f"/api/v1/days/{day}", params=params, headers=cookie(jour.fabrique.session(jour.sam))
    )

    assert reponse.status_code == 422
