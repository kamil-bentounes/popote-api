"""Le placement des parts (W11, S2, § 5.1) : `/me/placement-settings` et `GET /me/placement-proposal`.

Le réglage est par personne (critère 56) : Sam règle les siens, Léa ne voit que les siens. Tant que rien n'est
réglé, la lecture rend `null` (le placement compte alors « les soirs » sans rien écrire). Sam et Léa ont un
foyer ; Eve, un autre.

La proposition se lit à l'heure de la base : les cas s'y comptent depuis son jour, et ne remplissent que des
soirs (celui du jour n'est jamais passé avant minuit). L'ordre du placement est éprouvé par
`tests/unit/test_placement.py`, les faits par `tests/db/placement.test.ts` ; ici, la route.
"""

from base64 import urlsafe_b64decode
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

SETTINGS = "/api/v1/me/placement-settings"
PROPOSAL = "/api/v1/me/placement-proposal"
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

    async def lit(self, personne: UUID, **entetes: str) -> httpx.Response:
        session = self.fabrique.session(personne)
        return await self.client.get(SETTINGS, headers=cookie(session) | entetes)

    async def regle(self, personne: UUID, corps: Any) -> httpx.Response:
        session = self.fabrique.session(personne)
        entetes = cookie(session) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
        return await self.client.put(SETTINGS, json=corps, headers=entetes)

    def midis_a_remplir(self, personne: UUID) -> object:
        """Les midis vides de demain à après-après-demain que le placement remplirait."""
        ligne = self.fabrique.admin.execute(
            "select count(*) from private.repas_vides(%s, private.jour_de_paris(public.maintenant()) + 1, 3,"
            " public.maintenant()) where meal = 'dejeuner'",
            (personne,),
        ).fetchone()
        assert ligne is not None
        return ligne[0]

    async def propose(self, personne: UUID, dish_id: object = None, **entetes: str) -> httpx.Response:
        session = self.fabrique.session(personne)
        params = {} if dish_id is None else {"dish_id": str(dish_id)}
        return await self.client.get(PROPOSAL, params=params, headers=cookie(session) | entetes)

    def aujourdhui(self) -> date:
        jour: date = self.colonne("select private.jour_de_paris(public.maintenant())")
        return jour

    def parts(
        self,
        label: str,
        nombre: int,
        *,
        dans: int,
        location: str = "frigo",
        recette: UUID | None = None,
        foyer: UUID | None = None,
    ) -> list[UUID]:
        """`nombre` parts bonnes encore `dans` jours ; au congélateur, congelées ce jour."""
        ids = [uuid4() for _ in range(nombre)]
        for identifiant in ids:
            self.fabrique.admin.execute(
                "insert into public.portion (id, household_id, recipe_id, label, grams, kcal, protein_g,"
                " fiber_g, carb_g, fat_g, location, frozen_at, due_on)"
                " values (%s, %s, %s, %s, 340, 480, 31, 5, 40, 15, %s,"
                " case when %s = 'congelateur' then public.maintenant() end,"
                " private.jour_de_paris(public.maintenant()) + %s)",
                (identifiant, foyer or self.foyer, recette, label, location, location, dans),
            )
        return ids

    def colonne(self, requete: str, *valeurs: object) -> Any:
        ligne = self.fabrique.admin.execute(requete, valeurs).fetchone()
        assert ligne is not None
        return ligne[0]

    def prenom(self, personne: UUID) -> str:
        return f"personne-{personne.hex[:6]}"

    def lignes(self, personne: UUID) -> list[tuple[object, ...]]:
        return self.fabrique.admin.execute(
            "select household_id, lunch, dinner from public.meal_fill_setting where person_id = %s",
            (personne,),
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


def reglage(*, lunch: bool, dinner: bool) -> dict[str, Any]:
    return {"fill_meals": {"lunch": lunch, "dinner": dinner}}


async def test_rien_n_est_regle_tant_qu_on_n_a_pas_repondu(foyer: Foyer) -> None:
    reponse = await foyer.lit(foyer.sam)
    assert (reponse.status_code, reponse.json()) == (200, {"fill_meals": None})
    assert reponse.headers["cache-control"] == "no-store"


async def test_le_reglage_s_ecrit_se_relit_et_se_change(foyer: Foyer) -> None:
    ecrit = await foyer.regle(foyer.sam, reglage(lunch=True, dinner=False))
    assert (ecrit.status_code, ecrit.json()) == (200, reglage(lunch=True, dinner=False))
    assert (await foyer.lit(foyer.sam)).json() == reglage(lunch=True, dinner=False)

    change = await foyer.regle(foyer.sam, reglage(lunch=True, dinner=True))
    assert (change.status_code, change.json()) == (200, reglage(lunch=True, dinner=True))
    assert foyer.lignes(foyer.sam) == [(foyer.foyer, True, True)]


async def test_le_meme_reglage_rejoue_sans_cle_rend_la_meme_reponse(foyer: Foyer) -> None:
    """`PUT` est idempotent par nature : pas d'`Idempotency-Key`, et le rejouer ne change rien."""
    premiere = await foyer.regle(foyer.sam, reglage(lunch=False, dinner=True))
    seconde = await foyer.regle(foyer.sam, reglage(lunch=False, dinner=True))
    assert (premiere.status_code, premiere.json()) == (seconde.status_code, seconde.json())
    assert foyer.lignes(foyer.sam) == [(foyer.foyer, False, True)]


async def test_ni_midi_ni_soir_est_un_choix(foyer: Foyer) -> None:
    """Qui ne coche rien n'est jamais rempli : la spec ne l'interdit pas, et ce n'est pas « rien réglé »."""
    reponse = await foyer.regle(foyer.sam, reglage(lunch=False, dinner=False))
    assert (reponse.status_code, reponse.json()) == (200, reglage(lunch=False, dinner=False))
    assert (await foyer.lit(foyer.sam)).json() == reglage(lunch=False, dinner=False)


async def test_le_reglage_est_par_personne(foyer: Foyer) -> None:
    await foyer.regle(foyer.sam, reglage(lunch=True, dinner=False))
    assert (await foyer.lit(foyer.lea)).json() == {"fill_meals": None}
    assert (await foyer.lit(foyer.eve)).json() == {"fill_meals": None}
    assert foyer.lignes(foyer.lea) == []


async def test_le_reglage_suit_la_personne_dans_son_nouveau_foyer(foyer: Foyer) -> None:
    await foyer.regle(foyer.sam, reglage(lunch=True, dinner=False))
    autre = foyer.fabrique.foyer()
    foyer.fabrique.admin.execute(
        "update public.user_profile set household_id = %s where id = %s", (autre, foyer.sam)
    )
    await foyer.regle(foyer.sam, reglage(lunch=False, dinner=True))
    assert foyer.lignes(foyer.sam) == [(autre, False, True)]


async def test_le_reglage_compte_pour_les_repas_a_remplir(foyer: Foyer) -> None:
    """Le placement lit ce réglage : sans lui les soirs seuls, avec lui les midis aussi."""
    assert foyer.midis_a_remplir(foyer.sam) == 0
    await foyer.regle(foyer.sam, reglage(lunch=True, dinner=True))
    assert foyer.midis_a_remplir(foyer.sam) == 3


@pytest.mark.parametrize(
    "corps",
    [
        {},
        {"fill_meals": None},
        {"fill_meals": {"lunch": True}},
        {"fill_meals": {"lunch": "oui", "dinner": True}},
        {"fill_meals": {"lunch": 1, "dinner": True}},
        {"fill_meals": {"lunch": True, "dinner": True, "breakfast": True}},
        {"fill_meals": {"lunch": True, "dinner": True}, "person_id": "00000000-0000-0000-0000-000000000000"},
    ],
)
async def test_un_corps_mal_forme_est_refuse_sans_rien_ecrire(foyer: Foyer, corps: dict[str, Any]) -> None:
    reponse = await foyer.regle(foyer.sam, corps)
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert foyer.lignes(foyer.sam) == []


async def test_sans_foyer_le_reglage_est_refuse(foyer: Foyer) -> None:
    compte = foyer.fabrique.compte()
    lu = await foyer.lit(compte)
    assert (lu.status_code, lu.json()["code"]) == (403, "aucun_foyer")
    reponse = await foyer.regle(compte, reglage(lunch=True, dinner=True))
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")
    assert foyer.lignes(compte) == []


async def test_sans_session_rien_ne_se_lit_ni_ne_s_ecrit(foyer: Foyer) -> None:
    lu = await foyer.client.get(SETTINGS)
    entetes = ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
    ecrit = await foyer.client.put(SETTINGS, json=reglage(lunch=True, dinner=True), headers=entetes)
    assert [lu.status_code, ecrit.status_code] == [401, 401]


async def test_la_lecture_porte_une_etiquette_forte_et_rend_304_jusqu_au_changement(foyer: Foyer) -> None:
    premiere = await foyer.lit(foyer.sam)
    etiquette = premiere.headers["etag"]
    assert not etiquette.startswith("W/")
    relue = await foyer.lit(foyer.sam, **{"If-None-Match": etiquette})
    assert (relue.status_code, relue.content) == (304, b"")
    await foyer.regle(foyer.sam, reglage(lunch=True, dinner=True))
    apres = await foyer.lit(foyer.sam, **{"If-None-Match": etiquette})
    assert apres.status_code == 200 and apres.headers["etag"] != etiquette


async def soirs_seuls(foyer: Foyer, *personnes: UUID) -> None:
    for personne in personnes:
        reponse = await foyer.regle(personne, reglage(lunch=False, dinner=True))
        assert reponse.status_code == 200


def curseur(opaque: str) -> datetime:
    return datetime.fromisoformat(urlsafe_b64decode(opaque + "=" * (-len(opaque) % 4)).decode())


async def test_la_proposition_rend_la_capture_de_reference(foyer: Foyer) -> None:
    """Deux parts de lasagnes pour deux convives : le soir même, le même plat pour Sam et Léa (critère 56 :
    Léa n'a rien réglé, ses soirs comptent et la proposition le dit)."""
    await soirs_seuls(foyer, foyer.sam)
    lasagnes = foyer.parts("Lasagnes aux légumes", 2, dans=3)
    foyer.parts("Lasagnes aux légumes", 2, dans=3, foyer=foyer.autre)
    aujourdhui = foyer.aujourdhui()
    plat = foyer.colonne("select dish_id from public.portion where id = %s", lasagnes[0])
    neuve = foyer.colonne("select max(created_at) from public.portion where id = any(%s)", lasagnes)
    version = {p: foyer.colonne("select version from public.portion where id = %s", p) for p in lasagnes}

    reponse = await foyer.propose(foyer.sam)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert curseur(corps.pop("fresh_cursor")) == neuve
    servies = sorted(corps.pop("assignments"), key=lambda a: a["person_id"] != str(foyer.sam))
    assert {a["portion_id"] for a in servies} == {str(p) for p in lasagnes}
    assert [{k: v for k, v in a.items() if k not in {"portion_id", "portion_version"}} for a in servies] == [
        {
            "day": aujourdhui.isoformat(),
            "meal": "dinner",
            "person_id": str(personne),
            "slot_version": 0,
            "dish": {"dish_id": str(plat), "short_name": "Lasagnes légumes"},
            "portion_state": "fridge",
            "kind": "none",
            "for_person_id": None,
        }
        for personne in (foyer.sam, foyer.lea)
    ]
    assert all(a["portion_version"] == version[UUID(a["portion_id"])] for a in servies)
    assert corps == {
        "state": "ready",
        "defaults_for": [{"person_id": str(foyer.lea), "first_name": foyer.prenom(foyer.lea)}],
        "left_free": [],
        "wont_last": [],
        "horizon": (aujourdhui + timedelta(days=6)).isoformat(),
    }
    assert reponse.headers["cache-control"] == "no-store"


async def test_la_proposition_n_ecrit_rien(foyer: Foyer) -> None:
    foyer.parts("Lasagnes aux légumes", 2, dans=3)
    compte = (
        "select (select count(*) from public.meal_slot where household_id = %s)"
        " + (select count(*) from public.placement_state where household_id = %s)"
        " + (select count(*) from public.meal_fill_setting where household_id = %s)"
    )
    avant = foyer.colonne(compte, foyer.foyer, foyer.foyer, foyer.foyer)
    assert (await foyer.propose(foyer.sam)).status_code == 200
    assert (await foyer.propose(foyer.lea)).status_code == 200
    assert foyer.colonne(compte, foyer.foyer, foyer.foyer, foyer.foyer) == avant == 0


async def test_sans_reglage_la_question_n_est_posee_qu_a_moi(foyer: Foyer) -> None:
    """« Je remplis quels repas ? » : posée à qui n'a pas répondu, et à lui seul ; rien n'est placé avant."""
    foyer.parts("Lasagnes aux légumes", 2, dans=3)
    await soirs_seuls(foyer, foyer.lea)

    sans = (await foyer.propose(foyer.sam)).json()
    avec = (await foyer.propose(foyer.lea)).json()

    assert (sans["state"], sans["assignments"], sans["defaults_for"]) == ("needs_meals", [], [])
    assert avec["state"] == "ready"
    assert avec["defaults_for"] == [{"person_id": str(foyer.sam), "first_name": foyer.prenom(foyer.sam)}]


async def test_rien_a_placer_dit_ce_qui_reste_libre_et_ce_qui_ne_tiendra_pas(foyer: Foyer) -> None:
    """Personne ne remplit rien : tout reste libre ; le chili tient au congélateur, les lasagnes et le gratin
    ne tiendront pas, et « Congèle-les » n'est offert que si la recette se congèle (critères 3 et 45)."""
    for personne in (foyer.sam, foyer.lea):
        await foyer.regle(personne, reglage(lunch=False, dinner=False))
    gratin = foyer.fabrique.recette(foyer.foyer, titre="Gratin")
    foyer.fabrique.admin.execute("update public.recipe set freezable = false where id = %s", (gratin,))
    lasagnes = foyer.parts("Lasagnes aux légumes", 2, dans=2)
    gratins = foyer.parts("Gratin dauphinois", 1, dans=1, recette=gratin)
    chili = foyer.parts("Chili sin carne", 3, dans=90, location="congelateur")
    aujourdhui = foyer.aujourdhui()

    def plat(parts: list[UUID]) -> dict[str, str]:
        dish_id = foyer.colonne("select dish_id from public.portion where id = %s", parts[0])
        short_name = foyer.colonne(
            "select private.nom_court(label) from public.portion where id = %s", parts[0]
        )
        return {"dish_id": str(dish_id), "short_name": short_name}

    corps = (await foyer.propose(foyer.sam)).json()

    assert (corps["state"], corps["assignments"], corps["defaults_for"]) == ("nothing_to_place", [], [])
    assert sorted(corps["left_free"], key=lambda f: f["count"]) == [
        {"dish": plat(gratins), "state": "fridge", "count": 1},
        {"dish": plat(lasagnes), "state": "fridge", "count": 2},
        {"dish": plat(chili), "state": "freezer", "count": 3},
    ]
    assert sorted(corps["wont_last"], key=lambda w: w["due_on"]) == [
        {
            "dish": plat(gratins),
            "count": 1,
            "due_on": (aujourdhui + timedelta(days=1)).isoformat(),
            "freezable": "no",
        },
        {
            "dish": plat(lasagnes),
            "count": 2,
            "due_on": (aujourdhui + timedelta(days=2)).isoformat(),
            "freezable": "check",
        },
    ]


async def test_un_plat_demande_ne_place_que_ses_parts_et_ne_repond_pas_aux_neuves(foyer: Foyer) -> None:
    await soirs_seuls(foyer, foyer.sam, foyer.lea)
    lasagnes = foyer.parts("Lasagnes aux légumes", 2, dans=3)
    foyer.parts("Chili sin carne", 2, dans=3)
    plat = foyer.colonne("select dish_id from public.portion where id = %s", lasagnes[0])

    corps = (await foyer.propose(foyer.sam, plat)).json()

    assert corps["state"] == "ready"
    assert {a["portion_id"] for a in corps["assignments"]} == {str(p) for p in lasagnes}
    assert corps["left_free"] == [] and corps["fresh_cursor"] is None


async def test_un_plat_inconnu_ou_d_un_autre_foyer_n_a_rien_a_placer(foyer: Foyer) -> None:
    await soirs_seuls(foyer, foyer.sam)
    foyer.parts("Lasagnes aux légumes", 2, dans=3)
    ailleurs = foyer.colonne(
        "select dish_id from public.portion where id = %s",
        foyer.parts("Chili", 2, dans=3, foyer=foyer.autre)[0],
    )
    inconnu, autre = await foyer.propose(foyer.sam, uuid4()), await foyer.propose(foyer.sam, ailleurs)
    assert inconnu.status_code == autre.status_code == 200
    for corps in (inconnu.json(), autre.json()):
        assert (corps["state"], corps["assignments"], corps["left_free"], corps["wont_last"]) == (
            "nothing_to_place",
            [],
            [],
            [],
        )
        assert corps["fresh_cursor"] is None


async def test_un_plat_mal_forme_est_refuse(foyer: Foyer) -> None:
    reponse = await foyer.propose(foyer.sam, "lasagnes")
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_sans_foyer_ni_session_rien_ne_se_propose(foyer: Foyer) -> None:
    sans_foyer = await foyer.propose(foyer.fabrique.compte())
    sans_session = await foyer.client.get(PROPOSAL)
    assert (sans_foyer.status_code, sans_foyer.json()["code"]) == (403, "aucun_foyer")
    assert sans_session.status_code == 401


async def test_la_proposition_porte_une_etiquette_forte_et_rend_304_jusqu_au_changement(foyer: Foyer) -> None:
    await soirs_seuls(foyer, foyer.sam)
    premiere = await foyer.propose(foyer.sam)
    etiquette = premiere.headers["etag"]
    assert not etiquette.startswith("W/")
    relue = await foyer.propose(foyer.sam, **{"If-None-Match": etiquette})
    assert (relue.status_code, relue.content) == (304, b"")
    foyer.parts("Lasagnes aux légumes", 1, dans=3)
    apres = await foyer.propose(foyer.sam, **{"If-None-Match": etiquette})
    assert apres.status_code == 200 and apres.headers["etag"] != etiquette
