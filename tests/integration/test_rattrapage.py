"""Rattraper un repas (W13, S4, § 5.3) : `GET /me/catch-up`, les cartes, et `POST /catch-up-answers`, la
réponse à une carte, pour soi ou pour un membre du foyer (A-2).

Sam et Léa ont un foyer ; Eve, un autre. Tout se lit et s'écrit à l'heure de la base : les cas visent des
repas d'avant aujourd'hui, déjà passés. Le choix de la part, les verrous et le devenir des cases sont
éprouvés par `tests/db/rattrape-un-repas.test.ts` ; ici, les routes.
"""

from collections.abc import AsyncIterator, Mapping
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

CARTES = "/api/v1/me/catch-up"
REPONSES = "/api/v1/catch-up-answers"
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

    def aujourdhui(self) -> date:
        ligne = self.fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
        assert ligne is not None
        jour: date = ligne[0]
        return jour

    def il_y_a(self, jours: int) -> date:
        return self.aujourdhui() - timedelta(days=jours)

    async def cartes(self, personne: UUID, pour: UUID | None = None, **entetes: str) -> httpx.Response:
        params = {} if pour is None else {"for_person_id": str(pour)}
        return await self.client.get(
            CARTES, params=params, headers=cookie(self.fabrique.session(personne)) | entetes
        )

    async def cartes_lues(self, personne: UUID, params: Mapping[str, str]) -> httpx.Response:
        """Les cartes lues avec ces paramètres (`for_person_id`, `day`, `meal`)."""
        return await self.client.get(CARTES, params=params, headers=cookie(self.fabrique.session(personne)))

    async def repond(self, personne: UUID, corps: dict[str, Any], cle: UUID | None = None) -> httpx.Response:
        entetes = (
            cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'}
        )
        return await self.client.post(REPONSES, json=corps, headers=entetes)

    def part(self, label: str, *, dans: int, etat: str = "au_frais") -> UUID:
        """Une part au frigo, bonne encore `dans` jours (à jeter dès 0)."""
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g, carb_g,"
            " fat_g, state, due_on) values (%s, %s, %s, 340, 480, 31, 5, 40, 15, %s,"
            " private.jour_de_paris(public.maintenant()) + %s)",
            (identifiant, self.foyer, label, etat, dans),
        )
        return identifiant

    def plat(self, part: UUID) -> str:
        return str(self._une("select dish_id from public.portion where id = %s", part))

    def etat(self, part: UUID) -> str:
        return str(self._une("select state from public.portion where id = %s", part))

    def case(
        self,
        personne: UUID,
        jour: date,
        part: UUID | None = None,
        *,
        repas: str = "diner",
        par: UUID | None = None,
    ) -> int:
        """Une case prévue, par le membre `par` s'il est dit, et sa version."""
        version: int = self._une(
            "insert into public.meal_slot"
            " (household_id, user_profile_id, day, meal, state, portion_id, set_by)"
            " values (%s, %s, %s, %s, 'prevu', %s, %s) returning version",
            self.foyer,
            personne,
            jour,
            repas,
            part,
            par,
        )
        return version

    def rempli_par(self, personne: UUID, jour: date, repas: str = "diner") -> UUID | None:
        """Le membre qui a rempli la case en dernier (`set_by`)."""
        auteur: UUID | None = self._une(
            "select set_by from public.meal_slot where user_profile_id = %s and day = %s and meal = %s",
            personne,
            jour,
            repas,
        )
        return auteur

    def etat_de_la_case(self, personne: UUID, jour: date, repas: str = "diner") -> tuple[Any, ...] | None:
        return self.fabrique.admin.execute(
            "select state, portion_id, catchup_skipped from public.meal_slot"
            " where user_profile_id = %s and day = %s and meal = %s",
            (personne, jour, repas),
        ).fetchone()

    def saisies(self, personne: UUID) -> list[tuple[Any, ...]]:
        return self.fabrique.admin.execute(
            "select day, meal, kind, noted_by from public.meal_entry"
            " where person_id = %s and cancelled_at is null and not tombstone order by created_at, id",
            (personne,),
        ).fetchall()

    def _une(self, requete: str, *valeurs: object) -> Any:
        ligne = self.fabrique.admin.execute(requete, valeurs).fetchone()  # type: ignore[arg-type]
        assert ligne is not None
        return ligne[0]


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


def reponse_a(foyer: Foyer, jour: date, version: int, answer: str, **autres: object) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "person_id": str(foyer.sam),
        "day": jour.isoformat(),
        "meal": "dinner",
        "slot_version": version,
        "answer": answer,
        **autres,
    }


def du_probleme(reponse: httpx.Response) -> dict[str, Any]:
    return {champ: reponse.json()[champ] for champ in CHAMPS_DU_PROBLEME}


def carte(reponse: httpx.Response, jour: date, meal: str = "dinner") -> dict[str, Any]:
    (trouvee,) = [c for c in reponse.json()["meals"] if c["day"] == jour.isoformat() and c["meal"] == meal]
    return trouvee  # type: ignore[no-any-return]


async def test_les_cartes_disent_ce_qui_etait_prevu_du_plus_ancien_au_plus_recent(foyer: Foyer) -> None:
    hier, avant_hier = foyer.il_y_a(1), foyer.il_y_a(2)
    lasagnes = foyer.part("Lasagnes aux légumes", dans=0)
    version = foyer.case(foyer.sam, avant_hier, lasagnes)

    reponse = await foyer.cartes(foyer.sam)

    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    cartes = reponse.json()["meals"]
    ordre = [(c["day"], c["meal"] == "dinner") for c in cartes]
    assert ordre == sorted(ordre)
    assert carte(reponse, avant_hier) == {
        "day": avant_hier.isoformat(),
        "meal": "dinner",
        "slot_version": version,
        "kind": "planned_portion",
        "dish": {"dish_id": foyer.plat(lasagnes), "short_name": "Lasagnes aux légumes", "image_id": None},
        "portion": {
            "portion_id": str(lasagnes),
            "version": carte(reponse, avant_hier)["portion"]["version"],
            "to_discard": True,
            "still_there": True,
        },
        "other_label": None,
    }
    assert carte(reponse, hier) == {
        "day": hier.isoformat(),
        "meal": "dinner",
        "slot_version": 0,
        "kind": "empty",
        "dish": None,
        "portion": None,
        "other_label": None,
    }


async def test_les_cartes_portent_un_etag_et_rendent_304_tant_qu_elles_ne_changent_pas(foyer: Foyer) -> None:
    premiere = await foyer.cartes(foyer.sam)
    etag = premiere.headers["etag"]

    inchangee = await foyer.cartes(foyer.sam, **{"If-None-Match": etag})
    foyer.case(foyer.sam, foyer.il_y_a(1), foyer.part("Gratin dauphinois", dans=2))
    changee = await foyer.cartes(foyer.sam, **{"If-None-Match": etag})

    assert inchangee.status_code == 304
    assert changee.status_code == 200
    assert carte(changee, foyer.il_y_a(1))["kind"] == "planned_portion"


async def test_les_cartes_de_lea_se_lisent_dans_son_foyer_pas_ailleurs(foyer: Foyer) -> None:
    foyer.case(foyer.lea, foyer.il_y_a(1), foyer.part("Gratin dauphinois", dans=2))

    de_lea = await foyer.cartes(foyer.sam, pour=foyer.lea)
    d_ailleurs = await foyer.cartes(foyer.eve, pour=foyer.lea)
    inconnue = await foyer.cartes(foyer.sam, pour=uuid4())

    assert carte(de_lea, foyer.il_y_a(1))["kind"] == "planned_portion"
    assert (inconnue.status_code, inconnue.json()["code"]) == (404, "introuvable")
    assert du_probleme(d_ailleurs) == du_probleme(inconnue)


async def test_un_nouveau_venu_n_a_aucune_carte_d_avant_son_arrivee(foyer: Foyer) -> None:
    nouveau = foyer.fabrique.personne(foyer.foyer).id
    foyer.case(nouveau, foyer.il_y_a(1), foyer.part("Gratin dauphinois", dans=2))

    de_lui = await foyer.cartes(nouveau)
    lu_par_sam = await foyer.cartes(foyer.sam, pour=nouveau)

    assert (de_lui.status_code, de_lui.json()["meals"]) == (200, [])
    assert lu_par_sam.json()["meals"] == []


async def test_oui_mange_note_la_part_d_origine_meme_a_jeter_et_le_rejeu_ne_fait_rien_de_plus(
    foyer: Foyer,
) -> None:
    hier = foyer.il_y_a(1)
    lasagnes = foyer.part("Lasagnes aux légumes", dans=0)
    version = foyer.case(foyer.sam, hier, lasagnes)
    corps = reponse_a(foyer, hier, version, "eaten_planned")
    cle = uuid4()

    premiere = await foyer.repond(foyer.sam, corps, cle)
    rejouee = await foyer.repond(foyer.sam, corps, cle)
    renvoyee = await foyer.repond(foyer.sam, corps)

    assert premiere.status_code == 201, premiere.text
    assert premiere.json()["outcome"] == "done"
    assert premiere.json()["day_complete"] is False
    assert premiere.json()["week_patch"]["today"] == foyer.aujourdhui().isoformat()
    assert (rejouee.status_code, rejouee.json()) == (201, premiere.json())
    assert (renvoyee.status_code, renvoyee.json()["outcome"]) == (200, "already_done")
    assert foyer.etat(lasagnes) == "mangee"
    assert foyer.etat_de_la_case(foyer.sam, hier) == ("mange", lasagnes, False)
    assert foyer.saisies(foyer.sam) == [(hier, "diner", "meal", foyer.sam)]


async def test_la_reponse_dit_qui_a_rempli_la_case_et_je_ne_sais_plus_n_y_touche_pas(foyer: Foyer) -> None:
    hier, avant_hier = foyer.il_y_a(1), foyer.il_y_a(2)
    gratin = foyer.case(foyer.sam, avant_hier, foyer.part("Gratin dauphinois", dans=2), par=foyer.lea)
    soir = foyer.case(foyer.sam, hier, par=foyer.lea)
    midi = foyer.case(foyer.sam, hier, repas="dejeuner", par=foyer.lea)

    reponses = [
        await foyer.repond(foyer.sam, reponse_a(foyer, avant_hier, gratin, "eaten_planned")),
        await foyer.repond(foyer.sam, reponse_a(foyer, hier, soir, "nothing")),
        await foyer.repond(foyer.sam, reponse_a(foyer, hier, midi, "skip", meal="lunch")),
        await foyer.repond(foyer.lea, reponse_a(foyer, avant_hier, 0, "nothing", meal="lunch")),
    ]

    assert [reponse.status_code for reponse in reponses] == [201] * 4, [reponse.text for reponse in reponses]
    assert [
        foyer.rempli_par(foyer.sam, avant_hier),
        foyer.rempli_par(foyer.sam, hier),
        foyer.rempli_par(foyer.sam, hier, "dejeuner"),
        foyer.rempli_par(foyer.sam, avant_hier, "dejeuner"),
    ] == [foyer.sam, foyer.sam, foyer.lea, foyer.lea]


async def test_le_meme_id_pour_une_autre_reponse_est_un_409_identifiant_deja_utilise(foyer: Foyer) -> None:
    hier = foyer.il_y_a(1)
    corps = reponse_a(foyer, hier, 0, "skip")
    assert (await foyer.repond(foyer.sam, corps)).status_code == 201

    reponse = await foyer.repond(foyer.sam, corps | {"answer": "nothing"})

    assert (reponse.status_code, reponse.json()["code"]) == (409, "identifiant_deja_utilise")
    assert "week_patch" not in reponse.json()


async def test_rien_aux_deux_repas_complete_le_jour_je_ne_sais_plus_jamais(foyer: Foyer) -> None:
    hier, avant_hier = foyer.il_y_a(1), foyer.il_y_a(2)

    midi = await foyer.repond(foyer.sam, reponse_a(foyer, hier, 0, "nothing", meal="lunch"))
    soir = await foyer.repond(foyer.sam, reponse_a(foyer, hier, 0, "nothing"))
    ne_sait_plus = await foyer.repond(foyer.sam, reponse_a(foyer, avant_hier, 0, "skip", meal="lunch"))
    rien = await foyer.repond(foyer.sam, reponse_a(foyer, avant_hier, 0, "nothing"))

    assert [r.json()["day_complete"] for r in (midi, soir, ne_sait_plus, rien)] == [False, True, False, False]
    assert foyer.etat_de_la_case(foyer.sam, hier) == ("saute", None, False)
    assert foyer.etat_de_la_case(foyer.sam, avant_hier, "dejeuner") == ("prevu", None, True)
    cartes = await foyer.cartes(foyer.sam)
    assert {(c["day"], c["meal"]) for c in cartes.json()["meals"]}.isdisjoint(
        {(hier.isoformat(), "lunch"), (hier.isoformat(), "dinner"), (avant_hier.isoformat(), "lunch")}
    )


async def test_un_repas_passe_par_je_ne_sais_plus_se_relit_seul_et_se_note_encore(foyer: Foyer) -> None:
    hier = foyer.il_y_a(1)
    gratin = foyer.part("Gratin dauphinois", dans=2)
    foyer.case(foyer.sam, hier, gratin)
    lue = carte(await foyer.cartes(foyer.sam), hier)
    oublie = await foyer.repond(foyer.sam, reponse_a(foyer, hier, lue["slot_version"], "skip"))
    assert oublie.status_code == 201, oublie.text

    toutes = await foyer.cartes(foyer.sam)
    seule = await foyer.cartes_lues(foyer.sam, {"day": hier.isoformat(), "meal": "dinner"})

    assert (hier.isoformat(), "dinner") not in {(c["day"], c["meal"]) for c in toutes.json()["meals"]}
    assert seule.status_code == 200
    assert [(c["day"], c["meal"], c["kind"]) for c in seule.json()["meals"]] == [
        (hier.isoformat(), "dinner", "planned_portion")
    ]
    version = seule.json()["meals"][0]["slot_version"]
    mange = await foyer.repond(foyer.sam, reponse_a(foyer, hier, version, "eaten_planned"))
    assert mange.status_code == 201, mange.text
    assert foyer.etat_de_la_case(foyer.sam, hier) == ("mange", gratin, False)


async def test_une_seule_carte_ne_rend_que_ce_repas_s_il_est_encore_a_noter(foyer: Foyer) -> None:
    hier, il_y_a_huit = foyer.il_y_a(1), foyer.il_y_a(8)
    marque = foyer.il_y_a(2)
    for jour in (hier, marque):
        await foyer.repond(foyer.sam, reponse_a(foyer, jour, 0, "skip", meal="lunch"))
    await foyer.repond(foyer.sam, reponse_a(foyer, hier, 0, "nothing"))
    foyer.fabrique.admin.execute(
        "insert into public.day_not_noted (person_id, day, created_at) values (%s, %s, now())",
        (foyer.sam, marque),
    )
    foyer.fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, catchup_skipped)"
        " values (%s, %s, %s, 'dejeuner', 'prevu', true)",
        (foyer.foyer, foyer.sam, il_y_a_huit),
    )

    async def seule(jour: date, repas: str, pour: UUID | None = None) -> list[tuple[str, str]]:
        pour_qui = {} if pour is None else {"for_person_id": str(pour)}
        reponse = await foyer.cartes_lues(foyer.sam, {"day": jour.isoformat(), "meal": repas} | pour_qui)
        assert reponse.status_code == 200, reponse.text
        return [(c["day"], c["meal"]) for c in reponse.json()["meals"]]

    assert await seule(hier, "lunch") == [(hier.isoformat(), "lunch")]
    assert await seule(hier, "dinner") == []
    assert await seule(marque, "lunch") == []
    assert await seule(il_y_a_huit, "lunch") == []
    assert await seule(foyer.aujourdhui() + timedelta(days=1), "dinner") == []
    assert await seule(hier, "lunch", pour=foyer.lea) == [(hier.isoformat(), "lunch")]


@pytest.mark.parametrize(
    "seul", [{"day": "2026-09-01"}, {"meal": "dinner"}, {"day": "2026-09-01", "meal": "goûter"}]
)
async def test_un_jour_sans_repas_ou_un_repas_inconnu_est_un_422(foyer: Foyer, seul: dict[str, str]) -> None:
    reponse = await foyer.cartes_lues(foyer.sam, seul)

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_sam_rattrape_le_repas_de_lea_eve_ne_le_trouve_pas(foyer: Foyer) -> None:
    hier = foyer.il_y_a(1)
    corps = reponse_a(foyer, hier, 0, "nothing", person_id=str(foyer.lea))

    d_ailleurs = await foyer.repond(foyer.eve, corps)
    inconnue = await foyer.repond(foyer.sam, corps | {"id": str(uuid4()), "person_id": str(uuid4())})
    du_foyer = await foyer.repond(foyer.sam, corps | {"id": str(uuid4())})

    assert (inconnue.status_code, inconnue.json()["code"]) == (404, "introuvable")
    assert du_probleme(d_ailleurs) == du_probleme(inconnue)
    assert du_foyer.status_code == 201, du_foyer.text
    assert foyer.saisies(foyer.lea) == [(hier, "diner", "nothing", foyer.sam)]


async def test_une_case_changee_depuis_la_lecture_est_un_409_avec_la_semaine(foyer: Foyer) -> None:
    hier = foyer.il_y_a(1)
    version = foyer.case(foyer.sam, hier, foyer.part("Gratin dauphinois", dans=2))

    reponse = await foyer.repond(foyer.sam, reponse_a(foyer, hier, version + 1, "eaten_planned"))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "semaine_changee")
    assert reponse.json()["week_patch"]["today"] == foyer.aujourdhui().isoformat()
    assert foyer.saisies(foyer.sam) == []


async def test_le_plat_parti_est_un_409_plus_de_part_avec_le_plat(foyer: Foyer) -> None:
    hier = foyer.il_y_a(1)
    lasagnes = foyer.part("Lasagnes aux légumes", dans=2)
    version = foyer.case(foyer.sam, hier, lasagnes)
    foyer.fabrique.admin.execute("update public.portion set state = 'jetee' where id = %s", (lasagnes,))

    reponse = await foyer.repond(foyer.sam, reponse_a(foyer, hier, version, "eaten_planned"))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "plus_de_part")
    assert reponse.json()["dish_id"] == foyer.plat(lasagnes)
    assert "week_patch" in reponse.json()


async def test_rien_avec_la_part_au_frigo_offre_le_prochain_repas_vide_sans_devenir_elle_attend(
    foyer: Foyer,
) -> None:
    hier, avant_hier = foyer.il_y_a(1), foyer.il_y_a(2)
    lasagnes, gratin = foyer.part("Lasagnes aux légumes", dans=3), foyer.part("Gratin dauphinois", dans=3)
    au_frigo = reponse_a(foyer, hier, foyer.case(foyer.sam, hier, lasagnes), "nothing", part_fate="fridge")
    sans_devenir = reponse_a(foyer, avant_hier, foyer.case(foyer.sam, avant_hier, gratin), "nothing")

    offerte = await foyer.repond(foyer.sam, au_frigo)
    attend = await foyer.repond(foyer.sam, sans_devenir)

    assert offerte.status_code == 201, offerte.text
    assert offerte.json()["release_offer"]["portion_id"] == str(lasagnes)
    assert offerte.json()["release_offer"]["person_id"] == str(foyer.sam)
    assert attend.json()["release_offer"] is None
    assert foyer.etat_de_la_case(foyer.sam, hier) == ("saute", None, False)
    assert foyer.fabrique.admin.execute(
        "select portion_id from public.part_fate_pending where household_id = %s", (foyer.foyer,)
    ).fetchall() == [(gratin,)]


async def test_rien_avec_une_part_sortie_au_congelateur_est_un_409_part_non_eligible(foyer: Foyer) -> None:
    hier = foyer.il_y_a(1)
    curry = foyer.part("Curry de pois chiches", dans=1, etat="decongelee")
    foyer.fabrique.admin.execute("update public.portion set taken_out_on = %s where id = %s", (hier, curry))
    version = foyer.case(foyer.sam, hier, curry)

    reponse = await foyer.repond(foyer.sam, reponse_a(foyer, hier, version, "nothing", part_fate="freezer"))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_non_eligible")
    assert reponse.json()["parts"] == [{"portion_id": str(curry), "reason": "taken_out"}]
    assert "week_patch" in reponse.json()
    assert foyer.etat_de_la_case(foyer.sam, hier) == ("prevu", curry, False)
    assert foyer.saisies(foyer.sam) == []


async def test_un_repas_a_venir_ou_de_plus_de_sept_jours_est_un_422_cible_impossible(foyer: Foyer) -> None:
    demain = foyer.aujourdhui() + timedelta(days=1)

    a_venir = await foyer.repond(foyer.sam, reponse_a(foyer, demain, 0, "skip"))
    trop_ancien = await foyer.repond(foyer.sam, reponse_a(foyer, foyer.il_y_a(8), 0, "skip"))

    assert (a_venir.status_code, a_venir.json()["code"]) == (422, "cible_impossible")
    assert (trop_ancien.status_code, trop_ancien.json()["code"]) == (422, "cible_impossible")


@pytest.mark.parametrize(
    "ecart",
    [
        {"answer": "something_else"},
        {"slot_version": -1},
        {"meal": "rest"},
        {"part_fate": "keep"},
        {"part_fate": "trash"},
    ],
)
async def test_un_corps_hors_contrat_est_un_422(foyer: Foyer, ecart: dict[str, Any]) -> None:
    reponse = await foyer.repond(foyer.sam, reponse_a(foyer, foyer.il_y_a(1), 0, "skip") | ecart)

    assert reponse.status_code == 422
    assert foyer.etat_de_la_case(foyer.sam, foyer.il_y_a(1)) is None
