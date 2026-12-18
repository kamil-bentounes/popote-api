"""`GET /me/fridge`, `GET /dishes/{id}` et ses `selections` : le frigo et la fiche d'un plat (W8c, S7, S8).

Sam et Léa ont un foyer ; Eve, un autre. Comme pour la semaine, l'horloge de l'application est figée loin du
vrai jour : seule celle de la base compte. Le contenu (porte, bulle, cartes, gestes permis, ordre des parts)
est éprouvé par `tests/db/frigo-etat.test.ts` ; ici, les routes.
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
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique

from popote_api.formats import PARIS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

FRIDGE = "/api/v1/me/fridge"
LASAGNES = "Lasagnes aux légumes"
HORLOGE_DE_L_APPLICATION = datetime(2020, 1, 1, 10, 0, tzinfo=PARIS)
CODE = re.compile(r"^[a-z][a-z_]*$")
JOUR = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
UUID_TEXTE = re.compile(r"^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$")


def plat(dish: UUID) -> str:
    return f"/api/v1/dishes/{dish}"


def selections(dish: UUID) -> str:
    return f"/api/v1/dishes/{dish}/selections"


@dataclass
class Frigo:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    autre: UUID
    eve: UUID

    async def lit(
        self, chemin: str, personne: UUID, params: dict[str, Any] | None = None, **entetes: str
    ) -> httpx.Response:
        session = self.fabrique.session(personne)
        return await self.client.get(chemin, params=params, headers=cookie(session) | entetes)

    def jour_de_la_base(self) -> date:
        jour: date = self.valeur("select private.jour_de_paris(public.maintenant())")
        return jour

    def valeur(self, requete: str, *parametres: object) -> Any:
        ligne = self.fabrique.admin.execute(requete, parametres).fetchone()
        assert ligne is not None
        return ligne[0]

    def parts(
        self,
        label: str,
        nombre: int,
        *,
        recette: UUID | None = None,
        foyer: UUID | None = None,
        perimee_depuis: int | None = None,
    ) -> list[UUID]:
        """`nombre` parts au frigo, bonnes trois jours, ou à jeter depuis `perimee_depuis` jours."""
        jours = 3 if perimee_depuis is None else -perimee_depuis
        ids = [uuid4() for _ in range(nombre)]
        for identifiant in ids:
            self.fabrique.admin.execute(
                "insert into public.portion (id, household_id, recipe_id, label, grams, kcal, protein_g,"
                " fiber_g, carb_g, fat_g, expires_at)"
                " values (%s, %s, %s, %s, 340, 480, 31, 5, 40, 15, now() + %s * interval '1 day')",
                (identifiant, foyer or self.foyer, recette, label, jours),
            )
        return ids

    def plat_de(self, part: UUID) -> UUID:
        dish: UUID = self.valeur("select dish_id from public.portion where id = %s", part)
        return dish


@pytest.fixture
async def frigo(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Frigo]:
    app = application_de_test(base, monkeypatch)
    app.state.horloge = lambda: HORLOGE_DE_L_APPLICATION
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    async with client_de(app) as client:
        yield Frigo(client, fabrique, foyer, sam, lea, autre, eve)


def recette_en_photo(frigo: Frigo) -> UUID:
    recette = frigo.fabrique.recette(frigo.foyer)
    with frigo.fabrique.admin.transaction():
        # La photo vient d'ordinaire de la page de la recette ; ici, posée telle quelle, sans son déclencheur.
        frigo.fabrique.admin.execute("set local session_replication_role = replica")
        frigo.fabrique.admin.execute(
            "update public.recipe set image_url = 'https://images.test/lasagnes.jpg' where id = %s",
            (recette,),
        )
    return recette


def chaines(valeur: Any) -> list[str]:
    if isinstance(valeur, str):
        return [valeur]
    if isinstance(valeur, dict):
        return [c for v in valeur.values() for c in chaines(v)]
    if isinstance(valeur, list):
        return [c for v in valeur for c in chaines(v)]
    return []


async def test_le_frigo_rend_la_porte_la_bulle_et_chaque_lieu(frigo: Frigo) -> None:
    recette = recette_en_photo(frigo)
    parts = frigo.parts(LASAGNES, 3, recette=recette)
    yaourts = uuid4()
    frigo.fabrique.admin.execute(
        "insert into public.stock_item (id, household_id, label, quantity, unit, location)"
        " values (%s, %s, 'Yaourts', 4, 'pot', 'placard')",
        (yaourts, frigo.foyer),
    )
    jours_restants = (
        frigo.valeur("select due_on from public.portion where id = %s", parts[0]) - frigo.jour_de_la_base()
    ).days
    cuites_le: date = frigo.valeur("select cooked_on from public.portion where id = %s", parts[0])

    reponse = await frigo.lit(FRIDGE, frigo.sam)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert set(corps) == {"server_now", "door", "bubble", "places"}
    # La porte est le calcul de la tuile d'« Aujourd'hui », appelé tel quel.
    assert corps["door"] == frigo.valeur("select private.etat_du_frigo(%s, public.maintenant())", frigo.foyer)
    assert corps["door"]["portions"] == 3
    assert corps["bubble"] == {"kind": "all_fresh"}
    assert corps["places"] == {
        "fridge": {
            "dishes": [
                {
                    "dish_id": str(frigo.plat_de(parts[0])),
                    "short_name": "Lasagnes aux légumes",
                    "image_id": str(recette),
                    "portions": 3,
                    "to_discard": 0,
                    "urgency": {"code": "days_left", "days": jours_restants},
                    "take_out": None,
                    "cooked_on": cuites_le.isoformat(),
                }
            ],
            "products": [],
        },
        "freezer": {"dishes": [], "products": []},
        "pantry": {
            "products": [
                {
                    "product_id": str(yaourts),
                    "version": 1,
                    "label": "Yaourts",
                    "quantity": 4,
                    "unit": "pot",
                    "due_on": None,
                    "to_check": False,
                }
            ]
        },
    }


async def test_arrive_par_le_rappel_le_frigo_dit_qu_il_n_y_a_rien_a_sortir(frigo: Frigo) -> None:
    reponse = await frigo.lit(FRIDGE, frigo.sam, {"arrival": "take_out_reminder"})
    assert (reponse.status_code, reponse.json()["bubble"]) == (200, {"kind": "nothing_to_take_out"})


async def test_une_arrivee_inconnue_est_refusee(frigo: Frigo) -> None:
    reponse = await frigo.lit(FRIDGE, frigo.sam, {"arrival": "push"})
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_le_frigo_garde_son_etiquette_malgre_l_heure_puis_change_avec_lui(frigo: Frigo) -> None:
    premiere = await frigo.lit(FRIDGE, frigo.sam)
    etiquette = premiere.headers["etag"]
    assert (premiere.headers["cache-control"], etiquette[0]) == ("no-store", '"')

    relecture = await frigo.lit(FRIDGE, frigo.sam, **{"If-None-Match": etiquette})
    assert (relecture.status_code, relecture.content, relecture.headers["etag"]) == (304, b"", etiquette)
    autre_lecture = await frigo.lit(FRIDGE, frigo.sam)
    assert autre_lecture.json()["server_now"] != premiere.json()["server_now"]
    assert autre_lecture.headers["etag"] == etiquette

    frigo.parts("Chili", 1)
    apres = await frigo.lit(FRIDGE, frigo.sam, **{"If-None-Match": etiquette})
    assert apres.status_code == 200
    assert apres.json()["door"]["portions"] == 1
    assert apres.headers["etag"] != etiquette


@pytest.mark.serie("verrouille la table portion")
async def test_une_lecture_du_frigo_en_echec_rend_503_jamais_un_frigo_vide(frigo: Frigo) -> None:
    frigo.parts(LASAGNES, 2)
    session = frigo.fabrique.session(frigo.sam)
    with connecte(DSN_ADMIN) as bloqueur:
        bloqueur.execute("lock table public.portion in access exclusive mode")
        reponse = await frigo.client.get(FRIDGE, headers=cookie(session))
    assert (reponse.status_code, reponse.json()["code"]) == (503, "reessayer")


async def test_aucune_chaine_du_frigo_n_est_un_texte_redige(frigo: Frigo) -> None:
    frigo.parts(LASAGNES, 2, recette=recette_en_photo(frigo))
    frigo.parts(LASAGNES, 1, perimee_depuis=2)
    corps = (await frigo.lit(FRIDGE, frigo.sam)).json()

    autorisees: list[Callable[[str], bool]] = [
        lambda c: CODE.match(c) is not None,
        lambda c: JOUR.match(c) is not None,
        lambda c: INSTANT.match(c) is not None,
        lambda c: UUID_TEXTE.match(c) is not None,
        lambda c: c == LASAGNES,
    ]
    inattendues = [c for c in chaines(corps) if not any(autorisee(c) for autorisee in autorisees)]
    assert inattendues == [], inattendues
    assert corps["bubble"]["kind"] == "discard"


async def test_un_autre_foyer_lit_son_frigo_et_rien_du_mien(frigo: Frigo) -> None:
    frigo.parts(LASAGNES, 2)
    reponse = await frigo.lit(FRIDGE, frigo.eve)

    assert reponse.status_code == 200
    assert reponse.json()["door"]["state"] == "empty"
    for interdit in ("Lasagnes", str(frigo.foyer)):
        assert interdit not in reponse.text


async def test_la_fiche_rend_le_plat_et_chaque_part_avec_son_repas_et_ses_gestes(frigo: Frigo) -> None:
    recette = recette_en_photo(frigo)
    # La part prévue a le plus petit identifiant : à date égale, la fiche doit la ranger après la libre
    # parce qu'elle est prévue, et non selon les identifiants tirés au hasard.
    prevue, libre = sorted(frigo.parts(LASAGNES, 2, recette=recette))
    demain = frigo.jour_de_la_base() + timedelta(days=1)
    frigo.fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
        " values (%s, %s, %s, 'diner', 'prevu', %s)",
        (frigo.foyer, frigo.sam, demain, prevue),
    )
    dish = frigo.plat_de(prevue)
    aujourdhui = frigo.jour_de_la_base()

    def part(identifiant: UUID, planned_on: dict[str, Any] | None) -> dict[str, Any]:
        due_on: date = frigo.valeur("select due_on from public.portion where id = %s", identifiant)
        cooked_on: date = frigo.valeur("select cooked_on from public.portion where id = %s", identifiant)
        return {
            "portion_id": str(identifiant),
            "version": frigo.valeur("select version from public.portion where id = %s", identifiant),
            "for_person_id": None,
            "grams": 340,
            "kcal": 480,
            "protein_g": 31,
            "place": "fridge",
            "state": "fridge",
            "due_on": due_on.isoformat(),
            "urgency": {"code": "days_left", "days": (due_on - aujourdhui).days},
            "planned_on": planned_on,
            "cooked_on": cooked_on.isoformat(),
            "values_unknown": False,
            "values_estimated": False,
            "allowed": {
                "eat": True,
                "freeze": "check",
                "take_out": False,
                "discard": True,
                "correct": True,
                "remove": True,
                "ate_expired": False,
            },
            "take_out_releases_meal": False,
        }

    reponse = await frigo.lit(plat(dish), frigo.lea)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["dish"] == {
        "dish_id": str(dish),
        "label": LASAGNES,
        "short_name": "Lasagnes aux légumes",
        "image_id": str(recette),
        "recipe_id": str(recette),
        "bought": False,
        "cooked_on": frigo.valeur("select cooked_on from public.portion where id = %s", prevue).isoformat(),
    }
    repas = {
        "day": demain.isoformat(),
        "meal": "dinner",
        "person_id": str(frigo.sam),
        "slot_version": frigo.valeur("select version from public.meal_slot where portion_id = %s", prevue),
    }
    assert corps["portions"] == [part(libre, None), part(prevue, repas)]
    assert reponse.headers["cache-control"] == "no-store"


async def test_le_frigo_et_la_fiche_disent_le_jour_de_cuisson_de_chaque_part(frigo: Frigo) -> None:
    ancienne, recente = frigo.parts(LASAGNES, 2)
    cuite_le: date = frigo.valeur("select cooked_on from public.portion where id = %s", recente)
    avant: date = cuite_le - timedelta(days=2)
    frigo.fabrique.admin.execute("update public.portion set cooked_on = %s where id = %s", (avant, ancienne))
    dish = frigo.plat_de(ancienne)

    carte = (await frigo.lit(FRIDGE, frigo.sam)).json()["places"]["fridge"]["dishes"][0]
    fiche = (await frigo.lit(plat(dish), frigo.sam)).json()

    # La carte dit le jour de la plus ancienne : le plat était au frigo dès ce jour-là, pas toutes ses parts.
    assert carte["cooked_on"] == avant.isoformat()
    assert {p["portion_id"]: p["cooked_on"] for p in fiche["portions"]} == {
        str(ancienne): avant.isoformat(),
        str(recente): cuite_le.isoformat(),
    }


async def test_la_fiche_dit_la_part_dont_les_valeurs_sont_inconnues(frigo: Frigo) -> None:
    inconnue, connue = frigo.parts(LASAGNES, 2)
    frigo.fabrique.admin.execute(
        "update public.portion set kcal = 0, protein_g = 0, values_unknown = true where id = %s", (inconnue,)
    )

    fiche = (await frigo.lit(plat(frigo.plat_de(inconnue)), frigo.sam)).json()

    assert {p["portion_id"]: (p["kcal"], p["values_unknown"]) for p in fiche["portions"]} == {
        str(inconnue): (0, True),
        str(connue): (480, False),
    }


async def test_la_fiche_dit_la_part_aux_valeurs_estimees(frigo: Frigo) -> None:
    estimee, lue = frigo.parts(LASAGNES, 2)
    frigo.fabrique.admin.execute(
        "update public.portion set values_estimated = true where id = %s", (estimee,)
    )

    fiche = (await frigo.lit(plat(frigo.plat_de(estimee)), frigo.sam)).json()

    assert {p["portion_id"]: p["values_estimated"] for p in fiche["portions"]} == {
        str(estimee): True,
        str(lue): False,
    }


async def test_la_fiche_ne_donne_pas_de_poids_a_une_part_achetee_sans_poids(frigo: Frigo) -> None:
    sans_poids, pesee = frigo.parts(LASAGNES, 2)
    # Acheté sans poids, une part garde `grams` à 1 (0270) : la fiche ne doit pas en faire « 1 g ».
    frigo.fabrique.admin.execute(
        "update public.portion set grams = 1, weight_known = false where id = %s", (sans_poids,)
    )

    reponse = await frigo.lit(plat(frigo.plat_de(sans_poids)), frigo.sam)

    assert reponse.status_code == 200
    poids = {p["portion_id"]: p["grams"] for p in reponse.json()["portions"]}
    assert poids == {str(sans_poids): None, str(pesee): 340}


async def test_la_fiche_rend_304_sur_la_meme_etiquette_puis_200_apres_un_changement(frigo: Frigo) -> None:
    (part,) = frigo.parts(LASAGNES, 1)
    dish = frigo.plat_de(part)
    premiere = await frigo.lit(plat(dish), frigo.sam)
    etiquette = premiere.headers["etag"]

    relecture = await frigo.lit(plat(dish), frigo.sam, **{"If-None-Match": etiquette})
    assert (relecture.status_code, relecture.content) == (304, b"")

    frigo.fabrique.admin.execute(
        "update public.portion set for_user_id = %s where id = %s", (frigo.lea, part)
    )
    apres = await frigo.lit(plat(dish), frigo.sam, **{"If-None-Match": etiquette})
    assert (apres.status_code, apres.json()["portions"][0]["for_person_id"]) == (200, str(frigo.lea))


async def test_un_plat_d_un_autre_foyer_est_introuvable_comme_un_plat_inconnu(frigo: Frigo) -> None:
    (chez_eve,) = frigo.parts(LASAGNES, 1, foyer=frigo.autre)
    (mange,) = frigo.parts("Chili", 1)
    frigo.fabrique.admin.execute("update public.portion set state = 'mangee' where id = %s", (mange,))

    reponses = [
        await frigo.lit(chemin, frigo.sam, params)
        for dish in (frigo.plat_de(chez_eve), uuid4(), frigo.plat_de(mange))
        for chemin, params in ((plat(dish), None), (selections(dish), {"gesture": "eat", "count": 1}))
    ]

    assert {(r.status_code, r.json()["code"], r.json()["detail"]) for r in reponses} == {
        (404, "introuvable", "Ce plat n'existe pas.")
    }
    assert all(LASAGNES not in r.text for r in reponses)


async def test_jeter_une_part_choisit_la_perimee_avant_les_bonnes(frigo: Frigo) -> None:
    # Critère 43 : une part périmée et trois bonnes, « Jeter » sur une seule prend la périmée.
    bonnes = frigo.parts(LASAGNES, 3)
    (perimee,) = frigo.parts(LASAGNES, 1, perimee_depuis=1)
    dish = frigo.plat_de(bonnes[0])
    assert frigo.plat_de(perimee) == dish

    reponse = await frigo.lit(selections(dish), frigo.sam, {"gesture": "discard", "count": 1})

    assert reponse.status_code == 200
    version = frigo.valeur("select version from public.portion where id = %s", perimee)
    assert reponse.json() == {"portions": [{"portion_id": str(perimee), "version": version}]}
    assert reponse.headers["cache-control"] == "no-store"


async def test_une_selection_sans_part_eligible_est_vide(frigo: Frigo) -> None:
    dish = frigo.plat_de(frigo.parts(LASAGNES, 1)[0])
    reponse = await frigo.lit(selections(dish), frigo.sam, {"gesture": "take_out", "count": 1})
    assert (reponse.status_code, reponse.json()) == (200, {"portions": []})


@pytest.mark.parametrize(
    "params",
    [
        {"gesture": "cook", "count": 1},
        {"gesture": "eat", "count": 0},
        {"gesture": "eat", "count": 51},
        {"gesture": "eat"},
        {"count": 1},
    ],
)
async def test_une_selection_mal_demandee_est_refusee(frigo: Frigo, params: dict[str, Any]) -> None:
    dish = frigo.plat_de(frigo.parts(LASAGNES, 1)[0])
    reponse = await frigo.lit(selections(dish), frigo.sam, params)
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


@pytest.mark.parametrize("chemin", ["fridge", "dish", "selections"])
async def test_sans_foyer_puis_sans_session_la_lecture_est_refusee(frigo: Frigo, chemin: str) -> None:
    dish = frigo.plat_de(frigo.parts(LASAGNES, 1)[0])
    url, params = {
        "fridge": (FRIDGE, None),
        "dish": (plat(dish), None),
        "selections": (selections(dish), {"gesture": "eat", "count": 1}),
    }[chemin]

    sans_foyer = await frigo.lit(url, frigo.fabrique.compte(), params)
    sans_session = await frigo.client.get(url, params=params)

    assert (sans_foyer.status_code, sans_foyer.json()["code"]) == (403, "aucun_foyer")
    assert (sans_session.status_code, sans_session.json()["code"]) == (401, "pas_de_session")
