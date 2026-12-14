"""`GET /me/week` : l'écran « Semaine » en une lecture. Sam et Léa ont un foyer ; Eve, un autre.

L'heure est celle de la base, jamais celle de l'application : la fixture fige l'horloge de l'application loin
du vrai jour, et la route ne doit pas s'en apercevoir. Les jours joués se comptent donc depuis le jour de la
base. Le contenu (cases, cartes, bulle) est éprouvé par `tests/db/semaine-etat.test.ts` ; ici, la route.
"""

import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI

from popote_api.domain.meal_schedule import next_change
from popote_api.formats import PARIS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

WEEK = "/api/v1/me/week"
LASAGNES = "Lasagnes aux légumes"
# Une heure de l'application qui ne tombe jamais d'accord avec celle de la base.
HORLOGE_DE_L_APPLICATION = datetime(2020, 1, 1, 10, 0, tzinfo=PARIS)
CODE = re.compile(r"^[a-z][a-z_]*$")
JOUR = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
UUID_TEXTE = re.compile(r"^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$")
BASE64URL = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass
class Semaine:
    app: FastAPI
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID

    async def lit(self, personne: UUID, **entetes: str) -> httpx.Response:
        session = self.fabrique.session(personne)
        return await self.client.get(WEEK, headers=cookie(session) | entetes)

    def prenom(self, personne: UUID) -> str:
        return f"personne-{personne.hex[:6]}"

    def jour_de_la_base(self) -> date:
        ligne = self.fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
        assert ligne is not None
        jour: date = ligne[0]
        return jour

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

    def case(self, personne: UUID, jour: date, meal: str, portion: UUID) -> UUID:
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.meal_slot (id, household_id, user_profile_id, day, meal, state, portion_id)"
            " values (%s, %s, %s, %s, %s, 'prevu', %s)",
            (identifiant, self.foyer, personne, jour, meal, portion),
        )
        return identifiant

    def colonne(self, requete: str, identifiant: UUID) -> Any:
        ligne = self.fabrique.admin.execute(requete, (identifiant,)).fetchone()
        assert ligne is not None
        return ligne[0]


@pytest.fixture
async def semaine(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Semaine]:
    app = application_de_test(base, monkeypatch)
    app.state.horloge = lambda: HORLOGE_DE_L_APPLICATION
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    async with client_de(app) as client:
        yield Semaine(app, client, fabrique, foyer, sam, lea, eve)


def lasagnes_de_sam_et_de_lea_demain_soir(semaine: Semaine) -> tuple[date, UUID, list[UUID]]:
    """Sam et Léa ont prévu les lasagnes demain soir ; une part reste libre. La recette a une photo."""
    recette = semaine.fabrique.recette(semaine.foyer)
    with semaine.fabrique.admin.transaction():
        # La photo vient d'ordinaire de la page de la recette ; ici, posée telle quelle, sans son déclencheur.
        semaine.fabrique.admin.execute("set local session_replication_role = replica")
        semaine.fabrique.admin.execute(
            "update public.recipe set image_url = 'https://images.test/lasagnes.jpg' where id = %s",
            (recette,),
        )
    parts = semaine.parts(LASAGNES, 3, recette)
    demain = semaine.jour_de_la_base() + timedelta(days=1)
    semaine.case(semaine.sam, demain, "diner", parts[0])
    semaine.case(semaine.lea, demain, "diner", parts[1])
    return demain, recette, parts


def chaines(valeur: Any) -> list[str]:
    if isinstance(valeur, str):
        return [valeur]
    if isinstance(valeur, dict):
        return [c for v in valeur.values() for c in chaines(v)]
    if isinstance(valeur, list):
        return [c for v in valeur for c in chaines(v)]
    return []


def repas_de(corps: dict[str, Any], jour: date, meal: str) -> dict[str, Any]:
    (le_jour,) = (d for d in corps["days"] if d["day"] == jour.isoformat())
    (le_repas,) = (m for m in le_jour["meals"] if m["meal"] == meal)
    resultat: dict[str, Any] = le_repas
    return resultat


async def test_la_semaine_rend_la_capture_de_reference(semaine: Semaine) -> None:
    demain, recette, parts = lasagnes_de_sam_et_de_lea_demain_soir(semaine)
    plat = semaine.colonne("select dish_id from public.portion where id = %s", parts[0])
    version_de = "select version from public.meal_slot where portion_id = %s"

    reponse = await semaine.lit(semaine.sam)

    assert reponse.status_code == 200
    corps = reponse.json()
    aujourdhui = demain - timedelta(days=1)
    assert set(corps) == {"today", "server_now", "valid_until", "me", "people", "days", "bubble", "fresh"}
    assert (corps["today"], corps["me"]) == (aujourdhui.isoformat(), str(semaine.sam))
    assert corps["people"] == [
        {"person_id": str(semaine.sam), "first_name": semaine.prenom(semaine.sam), "color_slot": 1},
        {"person_id": str(semaine.lea), "first_name": semaine.prenom(semaine.lea), "color_slot": 2},
    ]
    assert [d["day"] for d in corps["days"]] == [
        (aujourdhui + timedelta(days=n)).isoformat() for n in range(-7, 7)
    ]
    assert {(d["editable"], d["marked"]) for d in corps["days"]} == {(True, False)}
    assert [m["meal"] for d in corps["days"] for m in d["meals"]] == ["lunch", "dinner"] * 14

    def case_de(personne: UUID, part: UUID) -> dict[str, Any]:
        return {
            "person_id": str(personne),
            "version": semaine.colonne(version_de, part),
            "state": "planned",
            "needs_noting": False,
            "plan": {
                "kind": "portion",
                "dish": {"dish_id": str(plat), "short_name": "Lasagnes légumes", "image_id": str(recette)},
                "portion_id": str(part),
                "for_person_id": None,
                "label": LASAGNES,
            },
            "set_by": None,
            "skipped": False,
        }

    assert repas_de(corps, demain, "dinner") == {
        "meal": "dinner",
        "passed": False,
        "slots": [case_de(semaine.sam, parts[0]), case_de(semaine.lea, parts[1])],
        "cards": [
            {
                "person_ids": [str(semaine.sam), str(semaine.lea)],
                "kind": "portion",
                "dish_id": str(plat),
                "from_other": [],
                "label": None,
            }
        ],
    }
    assert repas_de(corps, demain, "lunch")["slots"][0] == {
        "person_id": str(semaine.sam),
        "version": 0,
        "state": "nothing_planned",
        "needs_noting": False,
        "plan": None,
        "set_by": None,
        "skipped": False,
    }
    # Deux des trois parts neuves sont placées à la main : une seule reste à placer.
    assert corps["bubble"] == {"kind": "fresh_portions", "count": 1}
    assert corps["fresh"]["count"] == 1


async def test_l_heure_est_celle_de_la_base_jamais_celle_de_l_application(semaine: Semaine) -> None:
    avant = datetime.now(PARIS)
    corps = (await semaine.lit(semaine.sam)).json()
    apres = datetime.now(PARIS)

    server_now = datetime.fromisoformat(corps["server_now"])
    assert avant - timedelta(seconds=5) <= server_now <= apres + timedelta(seconds=5)
    assert datetime.fromisoformat(corps["valid_until"]) == next_change(server_now)
    assert corps["today"] == semaine.jour_de_la_base().isoformat()


async def test_la_semaine_ne_se_garde_nulle_part_et_porte_une_etiquette_forte(semaine: Semaine) -> None:
    reponse = await semaine.lit(semaine.sam)
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.headers["etag"].startswith('"')


async def test_la_meme_etiquette_rend_304_malgre_l_heure_puis_une_ecriture_rend_200(semaine: Semaine) -> None:
    premiere = await semaine.lit(semaine.sam)
    etiquette = premiere.headers["etag"]

    relecture = await semaine.lit(semaine.sam, **{"If-None-Match": etiquette})
    assert (relecture.status_code, relecture.content, relecture.headers["etag"]) == (304, b"", etiquette)

    autre_lecture = await semaine.lit(semaine.sam)
    assert autre_lecture.json()["server_now"] != premiere.json()["server_now"]
    assert autre_lecture.headers["etag"] == etiquette

    aujourdhui = semaine.jour_de_la_base()
    semaine.case(semaine.sam, aujourdhui + timedelta(days=2), "dejeuner", semaine.parts("Chili", 1)[0])
    apres = await semaine.lit(semaine.sam, **{"If-None-Match": etiquette})
    assert apres.status_code == 200
    assert repas_de(apres.json(), aujourdhui + timedelta(days=2), "lunch")["slots"][0]["state"] == "planned"
    assert apres.headers["etag"] != etiquette


async def test_le_curseur_des_parts_neuves_est_opaque(semaine: Semaine) -> None:
    rien = (await semaine.lit(semaine.sam)).json()
    assert rien["fresh"] == {"count": 0, "cursor": None}

    semaine.parts("Chili", 1)
    premier = (await semaine.lit(semaine.sam)).json()["fresh"]
    semaine.parts("Curry", 1)
    second = (await semaine.lit(semaine.sam)).json()["fresh"]

    assert (premier["count"], second["count"]) == (1, 2)
    for curseur in (premier["cursor"], second["cursor"]):
        assert BASE64URL.match(curseur), curseur
        assert INSTANT.search(curseur) is None
    assert premier["cursor"] != second["cursor"]


async def test_sans_foyer_la_lecture_est_refusee(semaine: Semaine) -> None:
    reponse = await semaine.lit(semaine.fabrique.compte())
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_sans_session_la_lecture_est_refusee(semaine: Semaine) -> None:
    reponse = await semaine.client.get(WEEK)
    assert (reponse.status_code, reponse.json()["code"]) == (401, "pas_de_session")


async def test_aucune_chaine_n_est_un_texte_redige(semaine: Semaine) -> None:
    lasagnes_de_sam_et_de_lea_demain_soir(semaine)
    corps = (await semaine.lit(semaine.sam)).json()
    curseur = corps["fresh"]["cursor"]

    autorisees: list[Callable[[str], bool]] = [
        lambda c: CODE.match(c) is not None,
        lambda c: JOUR.match(c) is not None,
        lambda c: INSTANT.match(c) is not None,
        lambda c: UUID_TEXTE.match(c) is not None,
        lambda c: c == curseur,
        lambda c: (
            c in {LASAGNES, "Lasagnes légumes", semaine.prenom(semaine.sam), semaine.prenom(semaine.lea)}
        ),
    ]
    inattendues = [c for c in chaines(corps) if not any(autorisee(c) for autorisee in autorisees)]
    assert inattendues == [], inattendues


async def test_un_autre_foyer_lit_sa_semaine_et_rien_de_la_mienne(semaine: Semaine) -> None:
    lasagnes_de_sam_et_de_lea_demain_soir(semaine)
    reponse = await semaine.lit(semaine.eve)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert (corps["me"], corps["fresh"]["count"]) == (str(semaine.eve), 0)
    for interdit in (
        semaine.prenom(semaine.sam),
        semaine.prenom(semaine.lea),
        "Lasagnes",
        str(semaine.foyer),
    ):
        assert interdit not in reponse.text
