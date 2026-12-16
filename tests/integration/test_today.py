"""`GET /me/today` : l'écran « Aujourd'hui » en une lecture. Sam et Léa ont un foyer ; Eve, un autre.

Le moment (jour, repas, salutation) se lit sur l'horloge de l'application, que les tests figent ; la base
garde la sienne pour le frigo et la cuisine. Le jour joué est donc celui d'aujourd'hui : les deux s'accordent.
"""

import json
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI

from popote_api.domain.moment import REPAS_BASE
from popote_api.formats import PARIS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

TODAY = "/api/v1/me/today"
LASAGNES = "Lasagnes aux légumes"
CODE = re.compile(r"^[a-z][a-z_]*$")
JOUR = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
UUID_TEXTE = re.compile(r"^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$")


@dataclass
class Ecran:
    app: FastAPI
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    jour: date

    def a(self, heure: int, minute: int = 0, seconde: int = 0, jour: date | None = None) -> None:
        """Fige l'horloge de l'application à cette heure de Paris."""
        instant = datetime.combine(jour or self.jour, time(heure, minute, seconde), PARIS)
        self.app.state.horloge = lambda: instant

    async def lit(self, personne: UUID, **entetes: str) -> httpx.Response:
        session = self.fabrique.session(personne)
        return await self.client.get(TODAY, headers=cookie(session) | entetes)

    def prenom(self, personne: UUID) -> str:
        return f"personne-{personne.hex[:6]}"

    def parts(self, label: str, nombre: int, recette: UUID | None = None) -> list[UUID]:
        ids = [uuid4() for _ in range(nombre)]
        for identifiant in ids:
            self.fabrique.admin.execute(
                "insert into public.portion (id, household_id, recipe_id, label, grams, kcal, protein_g,"
                " fiber_g, carb_g, fat_g, expires_at)"
                " values (%s, %s, %s, %s, 340, 480, 31, 5, 40, 15, now() + interval '3 days')",
                (identifiant, self.foyer, recette, label),
            )
        return ids

    def case(
        self, personne: UUID, meal: str, state: str, portion: UUID | None, jour: date | None = None
    ) -> UUID:
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.meal_slot (id, household_id, user_profile_id, day, meal, state, portion_id,"
            " eaten_at) values (%s, %s, %s, %s, %s, %s, %s, case when %s = 'mange' then now() end)",
            (identifiant, self.foyer, personne, jour or self.jour, meal, state, portion, state),
        )
        return identifiant

    def objectifs(self, personne: UUID, kcal: int, proteines: int) -> None:
        self.fabrique.admin.execute(
            "insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g,"
            " carb_g, fat_g) values (%s, %s, %s, %s, 30, 250, 70)",
            (personne, self.foyer, kcal, proteines),
        )

    def ajoute_un_extra(self, case: UUID, label: str, kcal: int, proteines: int) -> UUID:
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.meal_extra (id, household_id, meal_slot_id, label, grams, kcal, protein_g,"
            " fiber_g, carb_g, fat_g, planifie) values (%s, %s, %s, %s, 100, %s, %s, 1, 1, 1, false)",
            (identifiant, self.foyer, case, label, kcal, proteines),
        )
        return identifiant


@pytest.fixture
async def ecran(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, popote_available: str
) -> AsyncIterator[Ecran]:
    del popote_available  # Popote disponible : le miroir le dit (0322, 0323)
    app = application_de_test(base, monkeypatch)
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    async with client_de(app) as client:
        yield Ecran(app, client, fabrique, foyer, sam, lea, eve, datetime.now(PARIS).date())


def en_utc(jour: date, heure: int) -> str:
    return datetime.combine(jour, time(heure), PARIS).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def prochain_dimanche(jour: date) -> date:
    return jour + timedelta(days=(6 - jour.weekday()) % 7)


def lasagnes_de_sam_et_de_lea(ecran: Ecran) -> tuple[UUID, list[UUID]]:
    """Sam a prévu des lasagnes ce soir ; Léa en a déjà mangé une part. La recette a une photo."""
    recette = ecran.fabrique.recette(ecran.foyer)
    with ecran.fabrique.admin.transaction():
        # La photo vient d'ordinaire de la page de la recette ; ici, posée telle quelle, sans son déclencheur.
        ecran.fabrique.admin.execute("set local session_replication_role = replica")
        ecran.fabrique.admin.execute(
            "update public.recipe set image_url = 'https://images.test/lasagnes.jpg' where id = %s",
            (recette,),
        )
    parts = ecran.parts(LASAGNES, 3, recette)
    ecran.case(ecran.sam, "diner", "prevu", parts[0])
    ecran.case(ecran.lea, "diner", "mange", parts[1])
    return recette, parts


def chaines(valeur: Any) -> list[str]:
    if isinstance(valeur, str):
        return [valeur]
    if isinstance(valeur, dict):
        return [c for v in valeur.values() for c in chaines(v)]
    if isinstance(valeur, list):
        return [c for v in valeur for c in chaines(v)]
    return []


async def test_l_ecran_rend_la_capture_de_reference_champ_par_champ(ecran: Ecran) -> None:
    recette, parts = lasagnes_de_sam_et_de_lea(ecran)
    ecran.objectifs(ecran.sam, 2000, 120)
    ecran.a(19)

    reponse = await ecran.lit(ecran.sam)

    assert reponse.status_code == 200
    assert reponse.json() == {
        "day": ecran.jour.isoformat(),
        "meal": "dinner",
        "greeting": "evening",
        "valid_until": en_utc(ecran.jour + timedelta(days=1), 0),
        "person": {"first_name": ecran.prenom(ecran.sam), "color_slot": 1},
        "streak": {"days": 0, "counts_today": False},
        "meal_row": {
            "state": "planned",
            "dish": {
                "name": LASAGNES,
                "short_name": "Lasagnes légumes",
                "image_id": str(recette),
                "portion_id": str(parts[0]),
            },
            "label": None,
            "last_entry": None,
            "other_ate_planned": {"first_name": ecran.prenom(ecran.lea)},
        },
        "journey": {
            "goals_set": True,
            "energy": {"value": 0, "goal": 2000},
            "protein": {"value": 0, "goal": 120},
        },
        "chore": None,
        "worlds": {
            "week": {"state": "nothing_planned"},
            "fridge": {
                "state": "ok",
                "portions": 2,
                "dishes": 1,
                "to_take_out": 0,
                "to_discard": 0,
                "single_dish": {"short_name": "Lasagnes légumes", "portions": 2},
            },
            "budget": {"state": "not_set"},
            "kitchen": {
                "state": "new_session",
                "highlight": False,
                "suggested_day": prochain_dimanche(ecran.jour).isoformat(),
            },
        },
        "popote": {"available": True, "back_at": None},
    }


async def test_l_ecran_rend_la_chose_a_faire_la_semaine_et_la_derniere_saisie(ecran: Ecran) -> None:
    chili = ecran.parts("Chili con carne", 1)[0]
    ecran.fabrique.admin.execute("update public.portion set due_on = %s where id = %s", (ecran.jour, chili))
    ce_soir = ecran.case(ecran.sam, "diner", "prevu", ecran.parts("Gratin", 1)[0])
    demain = ecran.jour + timedelta(days=1)
    ecran.case(ecran.sam, "dejeuner", "prevu", ecran.parts("Curry", 1)[0], jour=demain)
    saisie = uuid4()
    ecran.fabrique.admin.execute(
        "insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)"
        " values (%s, %s, %s, %s, 'diner', 'addition', true, %s)",
        (saisie, ecran.foyer, ecran.sam, ecran.jour, bytes(32)),
    )
    ecran.fabrique.admin.execute(
        "insert into public.meal_entry_line (entry_id, extra_id, item_index, estimated)"
        " values (%s, %s, 0, true)",
        (saisie, ecran.ajoute_un_extra(ce_soir, "Yaourt", 90, 4)),
    )
    ecran.a(19)

    corps = (await ecran.lit(ecran.sam)).json()

    plat = ecran.fabrique.admin.execute(
        "select dish_id from public.portion where id = %s", (chili,)
    ).fetchone()[0]
    assert corps["chore"] == {
        "kind": "discard",
        "origin": "fridge",
        "due_on": ecran.jour.isoformat(),
        "taken_out_on": None,
        "dish_id": str(plat),
        "dish_short_name": "Chili con carne",
        "portion_ids": [str(chili)],
    }
    assert corps["meal_row"]["last_entry"] == {
        "id": str(saisie),
        "version": 1,
        "kind": "addition",
        "estimated": True,
        "portions": 0,
    }
    assert corps["worlds"]["week"] == {
        "state": "upcoming",
        "next": [{"day": demain.isoformat(), "meal": "lunch", "kind": "portion", "short_name": "Curry"}],
    }
    assert corps["worlds"]["fridge"]["state"] == "to_discard"
    assert corps["journey"]["energy"] == {"value": 90, "goal": None}


async def test_une_cuisine_a_ranger_depuis_plus_d_une_heure_fait_la_tuile_et_la_chose_a_faire(
    ecran: Ecran,
) -> None:
    session = uuid4()
    ecran.fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 10, %s)",
        (session, ecran.foyer, ecran.jour),
    )
    ecran.fabrique.admin.execute(
        "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)"
        " values (%s, %s, 'Chili', 6, 0)",
        (session, ecran.fabrique.recette(ecran.foyer)),
    )
    for etat in ("ready", "cooking", "to_store"):
        ecran.fabrique.admin.execute(
            "update public.cook_session set state = %s where id = %s", (etat, session)
        )
    # « C'est cuit ! » pose le dressage : une barquette par part cuisinée, ce qui reste à ranger.
    ecran.fabrique.admin.execute(
        "update public.cook_session_recipe set cooked = true where session_id = %s", (session,)
    )
    ecran.fabrique.admin.execute("select private.cuisiner_prepare_le_dressage(%s)", (session,))
    fin = ecran.fabrique.admin.execute(
        "update public.cook_session set ended_at = now() - interval '90 minutes' where id = %s"
        " returning ended_at",
        (session,),
    ).fetchone()[0]
    ecran.a(19)

    reponse = await ecran.lit(ecran.lea)

    assert reponse.status_code == 200, reponse.text
    corps = reponse.json()
    assert corps["worlds"]["kitchen"] == {"state": "to_store", "portions": 6, "since_minutes": 90}
    assert corps["chore"]["kind"] == "to_store"
    assert corps["chore"]["session_id"] == str(session)
    assert corps["chore"]["portions"] == 6
    assert datetime.fromisoformat(corps["chore"]["since"]) == fin


def test_les_codes_de_repas_de_l_api_sont_le_miroir_de_ceux_de_la_base(fabrique: Fabrique) -> None:
    for repas, code_de_la_base in REPAS_BASE.items():
        ligne = fabrique.admin.execute(
            "select private.repas_de_la_base(%s), private.repas_de_l_api(%s)", (repas, code_de_la_base)
        ).fetchone()
        assert ligne == (code_de_la_base, repas)


async def test_l_ecran_ne_se_garde_nulle_part_et_porte_une_etiquette_forte(ecran: Ecran) -> None:
    ecran.a(12)
    reponse = await ecran.lit(ecran.sam)
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.headers["etag"].startswith('"')


async def test_la_meme_etiquette_rend_304_puis_une_ecriture_rend_200(ecran: Ecran) -> None:
    ecran.a(12)
    etiquette = (await ecran.lit(ecran.sam)).headers["etag"]

    relecture = await ecran.lit(ecran.sam, **{"If-None-Match": etiquette})
    assert (relecture.status_code, relecture.content, relecture.headers["etag"]) == (304, b"", etiquette)

    ecran.case(ecran.sam, "dejeuner", "prevu", ecran.parts("Chili", 1)[0])
    apres = await ecran.lit(ecran.sam, **{"If-None-Match": etiquette})
    assert apres.status_code == 200
    assert apres.json()["meal_row"]["dish"]["name"] == "Chili"
    assert apres.headers["etag"] != etiquette


async def test_sans_foyer_la_lecture_est_refusee(ecran: Ecran) -> None:
    sans_foyer = ecran.fabrique.compte()
    reponse = await ecran.lit(sans_foyer)
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_sans_session_la_lecture_est_refusee(ecran: Ecran) -> None:
    reponse = await ecran.client.get(TODAY)
    assert (reponse.status_code, reponse.json()["code"]) == (401, "pas_de_session")


async def test_a_15_h_le_repas_et_l_echeance_changent(ecran: Ecran) -> None:
    ecran.case(ecran.sam, "dejeuner", "prevu", ecran.parts("Chili", 1)[0])
    ecran.case(ecran.sam, "diner", "prevu", ecran.parts(LASAGNES, 1)[0])

    ecran.a(14, 59, 59)
    avant = (await ecran.lit(ecran.sam)).json()
    ecran.a(15, 0, 1)
    apres = (await ecran.lit(ecran.sam)).json()

    assert (avant["meal"], avant["meal_row"]["dish"]["name"], avant["valid_until"]) == (
        "lunch", "Chili", en_utc(ecran.jour, 15))  # fmt: skip
    assert (apres["meal"], apres["meal_row"]["dish"]["name"], apres["valid_until"]) == (
        "dinner", LASAGNES, en_utc(ecran.jour, 18))  # fmt: skip
    assert avant["day"] == apres["day"] == ecran.jour.isoformat()


async def test_a_minuit_le_jour_change(ecran: Ecran) -> None:
    demain = ecran.jour + timedelta(days=1)
    ecran.case(ecran.sam, "dejeuner", "prevu", ecran.parts("Chili", 1)[0], jour=demain)

    ecran.a(23, 59, 59)
    avant = (await ecran.lit(ecran.sam)).json()
    ecran.a(0, 0, 1, jour=demain)
    apres = (await ecran.lit(ecran.sam)).json()

    assert (avant["day"], avant["meal"], avant["meal_row"]["state"]) == (
        ecran.jour.isoformat(), "dinner", "nothing_planned")  # fmt: skip
    assert (apres["day"], apres["meal"], apres["greeting"], apres["meal_row"]["dish"]["name"]) == (
        demain.isoformat(), "lunch", "evening", "Chili")  # fmt: skip
    assert apres["valid_until"] == en_utc(demain, 5)


async def test_aucune_chaine_n_est_un_texte_redige(ecran: Ecran) -> None:
    lasagnes_de_sam_et_de_lea(ecran)
    ecran.a(19)
    corps = (await ecran.lit(ecran.sam)).json()

    autorisees: list[Callable[[str], bool]] = [
        lambda c: CODE.match(c) is not None,
        lambda c: JOUR.match(c) is not None,
        lambda c: INSTANT.match(c) is not None,
        lambda c: UUID_TEXTE.match(c) is not None,
        lambda c: c in {LASAGNES, "Lasagnes légumes", ecran.prenom(ecran.sam), ecran.prenom(ecran.lea)},
    ]
    inattendues = [c for c in chaines(corps) if not any(autorisee(c) for autorisee in autorisees)]
    assert inattendues == [], inattendues


async def test_l_autre_membre_ne_voit_rien_de_ma_journee(ecran: Ecran) -> None:
    ecran.a(12)
    avant = (await ecran.lit(ecran.sam)).json()

    ecran.objectifs(ecran.lea, 1800, 90)
    case = ecran.case(ecran.lea, "dejeuner", "mange", None)
    ecran.ajoute_un_extra(case, "Gratin de Léa", 777, 55)
    ecran.fabrique.admin.execute(
        "insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)"
        " values (%s, %s, %s, %s, 'dejeuner', 'meal', true, %s)",
        (uuid4(), ecran.foyer, ecran.lea, ecran.jour, bytes(32)),
    )
    apres = await ecran.lit(ecran.sam)

    assert apres.json() == avant
    assert ecran.prenom(ecran.lea) not in apres.text
    assert "Gratin" not in apres.text


async def test_le_prenom_de_l_autre_ne_sort_que_s_il_a_mange_mon_plat(ecran: Ecran) -> None:
    lasagnes_de_sam_et_de_lea(ecran)
    ecran.a(19)
    corps = (await ecran.lit(ecran.sam)).json()

    assert corps["meal_row"]["other_ate_planned"] == {"first_name": ecran.prenom(ecran.lea)}
    assert json.dumps(corps).count(ecran.prenom(ecran.lea)) == 1


async def test_un_autre_foyer_lit_son_ecran_et_rien_du_mien(ecran: Ecran) -> None:
    lasagnes_de_sam_et_de_lea(ecran)
    ecran.a(19)
    reponse = await ecran.lit(ecran.eve)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert (corps["person"]["first_name"], corps["meal_row"]["state"]) == (
        ecran.prenom(ecran.eve), "nothing_planned")  # fmt: skip
    assert corps["worlds"]["fridge"]["state"] == "empty"
    for interdit in (ecran.prenom(ecran.sam), ecran.prenom(ecran.lea), "Lasagnes", str(ecran.foyer)):
        assert interdit not in reponse.text
