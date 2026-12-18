"""Annuler une saisie précise (0238) : la surface de la fonction, puis sa route.

`public.annule_une_saisie` défait sous ses propres verrous ce qu'une saisie a écrit, dans des tables où
aucun rôle n'écrit : elle est `security definer`, au `search_path` fixé (ses droits sont dans
`test_surface.py`). Ses cas sont dans `tests/db/annuler-une-saisie.test.ts` ; ici, la route : l'horloge lue
une fois, le statut traduit, `today` sur un `409`, et le parcours entier à travers `POST /me/meal-entries`.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI

from popote_api.formats import PARIS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration


def test_la_fonction_est_definer_sans_instant_au_search_path_fixe(fabrique: Fabrique) -> None:
    assert fabrique.admin.execute(
        "select pg_get_function_identity_arguments(oid), pg_get_function_result(oid), prosecdef, provolatile,"
        " proconfig from pg_proc where oid = %s::regprocedure",
        ("public.annule_une_saisie(uuid, integer, date, text)",),
    ).fetchone() == (
        "p_entry uuid, p_version integer, p_today_day date, p_today_meal text",
        "jsonb",
        True,
        "v",
        ["search_path=public, pg_temp"],
    )


ENTREES = "/api/v1/me/meal-entries"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
LASAGNES = "Lasagnes aux légumes"
CHILI = "Chili con carne"
CLES_DU_MORCEAU = {"meal_row", "journey", "streak", "chore", "worlds", "server_now"}
CHAMPS_DU_PROBLEME = ("type", "title", "status", "detail", "code")
KEBAB = {
    "type": "free",
    "label": "Kebab-frites",
    "kcal": 950,
    "protein_g": 38,
    "grams": None,
    "estimated": True,
}
DESSERT = KEBAB | {"label": "Tarte aux pommes", "kcal": 300, "protein_g": 4}


@dataclass
class Foyer:
    app: FastAPI
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    jour: date
    instant: datetime = field(init=False)

    def a(self, heure: int) -> None:
        """Fige l'horloge de l'application à cette heure de Paris, aujourd'hui."""
        instant = datetime.combine(self.jour, time(heure), PARIS)
        self.instant = instant
        self.app.state.horloge = lambda: instant

    def _en_tetes(self, personne: UUID, cle: str | None) -> dict[str, str]:
        en_tetes = cookie(self.fabrique.session(personne)) | ECRITURE
        return en_tetes if cle is None else en_tetes | {"Idempotency-Key": f'"{cle}"'}

    async def note(self, personne: UUID, *items: dict[str, Any], meal: str = "dinner") -> dict[str, Any]:
        """Note le dîner d'aujourd'hui (ou `meal`) par la route, et rend la saisie."""
        reponse = await self.client.post(
            ENTREES,
            json={"id": str(uuid4()), "day": self.jour.isoformat(), "meal": meal, "items": list(items)},
            headers=self._en_tetes(personne, str(uuid4())),
        )
        assert reponse.status_code == 201, reponse.text
        return reponse.json()["entry"]  # type: ignore[no-any-return]

    async def annule(
        self,
        personne: UUID,
        entree: object,
        corps: object = None,
        *,
        cle: str | None = None,
        sans_cle: bool = False,
    ) -> httpx.Response:
        """Annule la saisie `entree` (sa version courante si `corps` est absent)."""
        if corps is None:
            assert isinstance(entree, dict)
            corps = {"entry_version": entree["version"]}
        identifiant = entree["id"] if isinstance(entree, dict) else entree
        return await self.client.post(
            f"{ENTREES}/{identifiant}/cancellations",
            json=corps,
            headers=self._en_tetes(personne, None if sans_cle else cle or str(uuid4())),
        )

    def parts(self, label: str, nombre: int) -> list[UUID]:
        ids = [uuid4() for _ in range(nombre)]
        for identifiant in ids:
            self.fabrique.admin.execute(
                "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g,"
                " carb_g, fat_g, expires_at)"
                " values (%s, %s, %s, 340, 480, 31, 5, 40, 15, now() + interval '3 days')",
                (identifiant, self.foyer, label),
            )
        return ids

    def case(self, personne: UUID, state: str, portion: UUID | None) -> None:
        self.fabrique.admin.execute(
            "insert into public.meal_slot"
            " (household_id, user_profile_id, day, meal, state, portion_id, eaten_at)"
            " values (%s, %s, %s, 'diner', %s, %s, case when %s = 'mange' then now() end)",
            (self.foyer, personne, self.jour, state, portion, state),
        )

    def case_de(self, personne: UUID) -> tuple[str, UUID | None] | None:
        """L'état et la part du dîner de `personne` ; `None` sans case."""
        return self.fabrique.admin.execute(  # type: ignore[return-value]
            "select state, portion_id from public.meal_slot"
            " where user_profile_id = %s and day = %s and meal = 'diner'",
            (personne, self.jour),
        ).fetchone()

    def version(self, portion: UUID) -> int:
        ligne = self.fabrique.admin.execute(
            "select version from public.portion where id = %s", (portion,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def etat(self, portion: UUID) -> str:
        ligne = self.fabrique.admin.execute(
            "select state from public.portion where id = %s", (portion,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def saisie(self, entree: dict[str, Any]) -> tuple[int, bool, bool | None]:
        """La version, l'annulation et `restored_planned` de la saisie, lus dans la base."""
        ligne = self.fabrique.admin.execute(
            "select version, cancelled_at is not null, restored_planned from public.meal_entry where id = %s",
            (entree["id"],),
        ).fetchone()
        assert ligne is not None
        return ligne  # type: ignore[return-value]

    def ajout_ancien(self, jours: int) -> dict[str, Any]:
        """Un ajout finalisé de Sam, au dîner d'il y a `jours` jours (la route ne note pas si loin)."""
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)"
            " values (%s, %s, %s, %s, 'diner', 'addition', true, %s)",
            (identifiant, self.foyer, self.sam, self.jour - timedelta(days=jours), bytes(32)),
        )
        return {"id": str(identifiant), "version": 1}


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    eve = fabrique.personne(fabrique.foyer()).id
    async with client_de(app) as client:
        ecran = Foyer(app, client, fabrique, foyer, sam, lea, eve, datetime.now(PARIS).date())
        ecran.a(19)
        yield ecran


def plat_prevu(portion: UUID) -> dict[str, Any]:
    return {"type": "planned_dish", "portion_id": str(portion)}


def plat_du_stock(label: str) -> dict[str, Any]:
    return {
        "type": "stock_dish",
        "dish": {"recipe_id": None, "label": label, "location": "frigo", "state": "au_frais"},
    }


def du_probleme(reponse: httpx.Response) -> dict[str, Any]:
    return {champ: reponse.json()[champ] for champ in CHAMPS_DU_PROBLEME}


async def test_annuler_le_mange_rend_la_part_le_plat_prevu_et_l_ecran_d_avant(foyer: Foyer) -> None:
    lasagnes = foyer.parts(LASAGNES, 1)[0]
    foyer.case(foyer.sam, "prevu", lasagnes)
    mange = await foyer.note(foyer.sam, plat_prevu(lasagnes))

    reponse = await foyer.annule(foyer.sam, mange)

    assert reponse.status_code == 200
    assert "location" not in reponse.headers
    corps = reponse.json()
    assert corps.keys() == {"entry", "restored_planned", "lost_meals", "patch"}
    assert corps["entry"] == mange | {"version": 2, "cancelled": True}
    assert corps["restored_planned"] is True
    assert corps["lost_meals"] == []
    morceau = corps["patch"]
    assert morceau.keys() == CLES_DU_MORCEAU
    assert datetime.fromisoformat(morceau["server_now"]) == foyer.instant
    assert morceau["server_now"].endswith("Z")
    rangee = morceau["meal_row"]
    assert (rangee["state"], rangee["dish"]["portion_id"], rangee["last_entry"]) == (
        "planned",
        str(lasagnes),
        None,
    )
    assert morceau["journey"]["energy"]["value"] == 0
    assert morceau["streak"] == {"days": 0, "counts_today": False}
    assert morceau["worlds"]["fridge"]["portions"] == 1
    assert foyer.etat(lasagnes) == "au_frais"
    assert foyer.case_de(foyer.sam) == ("prevu", lasagnes)
    assert foyer.saisie(mange) == (2, True, True)


async def test_le_dessert_s_annule_avant_le_repas_qui_s_annule_ensuite(foyer: Foyer) -> None:
    lasagnes = foyer.parts(LASAGNES, 1)[0]
    foyer.case(foyer.sam, "prevu", lasagnes)
    mange = await foyer.note(foyer.sam, plat_prevu(lasagnes))
    dessert = await foyer.note(foyer.sam, DESSERT)

    trop_tot = await foyer.annule(foyer.sam, mange)

    assert (trop_tot.status_code, trop_tot.json()["code"]) == (409, "saisie_non_derniere")
    assert trop_tot.json()["today"].keys() == CLES_DU_MORCEAU
    assert trop_tot.json()["today"]["meal_row"]["last_entry"]["id"] == dessert["id"]
    assert foyer.saisie(mange) == (1, False, None)
    assert foyer.etat(lasagnes) == "mangee"

    sans_dessert = await foyer.annule(foyer.sam, dessert)

    assert sans_dessert.status_code == 200
    assert sans_dessert.json()["entry"]["kind"] == "addition"
    rangee = sans_dessert.json()["patch"]["meal_row"]
    assert (rangee["state"], rangee["last_entry"]["id"]) == ("eaten", mange["id"])

    sans_repas = await foyer.annule(foyer.sam, mange)

    assert sans_repas.status_code == 200
    assert foyer.etat(lasagnes) == "au_frais"


async def test_la_seconde_annulation_d_un_autre_telephone_rend_la_meme_reponse(foyer: Foyer) -> None:
    lasagnes = foyer.parts(LASAGNES, 1)[0]
    foyer.case(foyer.sam, "prevu", lasagnes)
    mange = await foyer.note(foyer.sam, plat_prevu(lasagnes))

    premiere = await foyer.annule(foyer.sam, mange, cle="telephone")
    seconde = await foyer.annule(foyer.sam, mange, cle="tablette")

    assert (premiere.status_code, seconde.status_code) == (200, 200)
    assert seconde.json() == premiere.json()
    assert foyer.saisie(mange) == (2, True, True)
    assert foyer.etat(lasagnes) == "au_frais"


async def test_la_meme_cle_rejoue_la_reponse_gardee(foyer: Foyer) -> None:
    mange = await foyer.note(foyer.sam, KEBAB)
    premiere = await foyer.annule(foyer.sam, mange, cle="annuler-1")
    foyer.a(20)

    rejouee = await foyer.annule(foyer.sam, mange, cle="annuler-1")

    assert rejouee.status_code == 200
    assert rejouee.json() == premiere.json(), "la réponse gardée, et non une seconde lecture"
    assert foyer.saisie(mange) == (2, True, False)


async def test_une_version_perimee_rend_409_avec_l_etat_a_jour_sans_rien_changer(foyer: Foyer) -> None:
    lasagnes = foyer.parts(LASAGNES, 1)[0]
    foyer.case(foyer.sam, "prevu", lasagnes)
    mange = await foyer.note(foyer.sam, plat_prevu(lasagnes))

    reponse = await foyer.annule(foyer.sam, mange, {"entry_version": 2})

    assert (reponse.status_code, reponse.json()["code"]) == (409, "saisie_perimee")
    aujourd_hui = reponse.json()["today"]
    assert aujourd_hui.keys() == CLES_DU_MORCEAU
    assert aujourd_hui["meal_row"]["state"] == "eaten"
    assert datetime.fromisoformat(aujourd_hui["server_now"]) == foyer.instant
    assert foyer.saisie(mange) == (1, False, None)
    assert foyer.etat(lasagnes) == "mangee"


async def test_sam_annule_la_saisie_de_lea_un_autre_foyer_a_le_404_d_une_saisie_inconnue(
    foyer: Foyer,
) -> None:
    de_lea = await foyer.note(foyer.lea, KEBAB)

    inconnue = await foyer.annule(foyer.sam, uuid4(), {"entry_version": 1})
    d_ailleurs = await foyer.annule(foyer.eve, de_lea)
    du_foyer = await foyer.annule(foyer.sam, de_lea)

    assert (inconnue.status_code, inconnue.json()["code"]) == (404, "saisie_introuvable")
    assert "today" not in inconnue.json()
    assert du_probleme(d_ailleurs) == du_probleme(inconnue)
    assert d_ailleurs.json().keys() == inconnue.json().keys()
    assert du_foyer.status_code == 200, du_foyer.text
    assert du_foyer.json()["entry"] == de_lea | {"version": 2, "cancelled": True}
    assert foyer.saisie(de_lea) == (2, True, False)
    assert foyer.case_de(foyer.lea) is None


async def test_une_part_reprise_par_lea_rend_409_et_laisse_la_saisie_et_la_case(foyer: Foyer) -> None:
    lasagnes = foyer.parts(LASAGNES, 1)[0]
    foyer.case(foyer.sam, "prevu", lasagnes)
    mange = await foyer.note(foyer.sam, plat_prevu(lasagnes))
    foyer.case(foyer.lea, "mange", lasagnes)

    reponse = await foyer.annule(foyer.sam, mange)

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_plus_disponible")
    assert reponse.json()["today"]["meal_row"]["state"] == "eaten"
    assert foyer.saisie(mange) == (1, False, None)
    assert foyer.case_de(foyer.sam) == ("mange", lasagnes)
    assert foyer.case_de(foyer.lea) == ("mange", lasagnes)
    assert foyer.etat(lasagnes) == "mangee"


async def test_annuler_autre_chose_rend_le_plat_prevu_et_le_plat_du_stock(foyer: Foyer) -> None:
    lasagnes, chili = foyer.parts(LASAGNES, 1)[0], foyer.parts(CHILI, 1)[0]
    foyer.case(foyer.sam, "prevu", lasagnes)
    autre_chose = await foyer.note(foyer.sam, plat_du_stock(CHILI))
    assert foyer.case_de(foyer.sam) == ("mange", chili)

    reponse = await foyer.annule(foyer.sam, autre_chose)

    assert reponse.status_code == 200
    assert reponse.json()["restored_planned"] is True
    assert reponse.json()["patch"]["meal_row"]["dish"]["name"] == LASAGNES
    assert foyer.case_de(foyer.sam) == ("prevu", lasagnes)
    assert (foyer.etat(lasagnes), foyer.etat(chili)) == ("au_frais", "au_frais")


async def test_annuler_manger_en_plus_rend_les_repas_encore_libres_et_dit_les_autres(foyer: Foyer) -> None:
    lasagnes, chili, autre = (foyer.parts(label, 1)[0] for label in (LASAGNES, CHILI, "Gratin"))
    apres_demain = foyer.jour + timedelta(days=2)
    for personne, meal, portion in ((foyer.lea, "diner", lasagnes), (foyer.sam, "dejeuner", chili)):
        foyer.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
            " values (%s, %s, %s, %s, 'prevu', %s)",
            (foyer.foyer, personne, apres_demain, meal, portion),
        )
    en_plus = await foyer.note(
        foyer.sam,
        *(
            {"type": "chosen_portion", "portion_id": str(portion), "portion_version": foyer.version(portion)}
            for portion in (lasagnes, chili)
        ),
    )
    foyer.fabrique.admin.execute(
        "update public.meal_slot set portion_id = %s where user_profile_id = %s and day = %s",
        (autre, foyer.sam, apres_demain),
    )

    reponse = await foyer.annule(foyer.sam, en_plus)

    assert reponse.status_code == 200, reponse.text
    assert reponse.json()["lost_meals"] == [
        {"day": apres_demain.isoformat(), "meal": "lunch", "person_id": str(foyer.sam), "reason": "taken"}
    ]
    assert foyer.fabrique.admin.execute(
        "select user_profile_id, portion_id from public.meal_slot where day = %s order by meal",
        (apres_demain,),
    ).fetchall() == [(foyer.sam, autre), (foyer.lea, lasagnes)]


async def test_annuler_manger_en_plus_dit_le_repas_que_la_part_n_atteint_plus(foyer: Foyer) -> None:
    """Sortie du congélateur, elle ne tient que jusqu'à demain : le dîner libre d'après-demain est perdu."""
    lasagnes = foyer.parts(LASAGNES, 1)[0]
    apres_demain = foyer.jour + timedelta(days=2)
    foyer.fabrique.admin.execute(
        "update public.portion set due_on = %s where id = %s", (foyer.jour + timedelta(days=1), lasagnes)
    )
    foyer.fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
        " values (%s, %s, %s, 'diner', 'prevu', %s)",
        (foyer.foyer, foyer.lea, apres_demain, lasagnes),
    )
    en_plus = await foyer.note(
        foyer.sam,
        {"type": "chosen_portion", "portion_id": str(lasagnes), "portion_version": foyer.version(lasagnes)},
    )

    reponse = await foyer.annule(foyer.sam, en_plus)

    assert reponse.status_code == 200, reponse.text
    assert reponse.json()["lost_meals"] == [
        {
            "day": apres_demain.isoformat(),
            "meal": "dinner",
            "person_id": str(foyer.lea),
            "reason": "expires_before",
        }
    ]
    rejeu = await foyer.annule(foyer.sam, en_plus)
    assert rejeu.json()["lost_meals"] == reponse.json()["lost_meals"]


async def test_les_lasagnes_liberees_mangees_par_lea_ne_reviennent_pas(foyer: Foyer) -> None:
    lasagnes, chili = foyer.parts(LASAGNES, 1)[0], foyer.parts(CHILI, 1)[0]
    foyer.case(foyer.sam, "prevu", lasagnes)
    autre_chose = await foyer.note(foyer.sam, plat_du_stock(CHILI))
    foyer.case(foyer.lea, "prevu", lasagnes)
    await foyer.note(foyer.lea, plat_prevu(lasagnes))

    reponse = await foyer.annule(foyer.sam, autre_chose)

    assert reponse.status_code == 200
    assert reponse.json()["restored_planned"] is False
    assert reponse.json()["patch"]["meal_row"]["state"] == "nothing_planned"
    assert foyer.case_de(foyer.sam) == ("prevu", None)
    assert foyer.case_de(foyer.lea) == ("mange", lasagnes)
    assert (foyer.etat(lasagnes), foyer.etat(chili)) == ("mangee", "au_frais")


async def test_la_case_creee_par_la_saisie_s_en_va(foyer: Foyer) -> None:
    kebab = await foyer.note(foyer.sam, KEBAB)
    assert foyer.case_de(foyer.sam) is not None

    reponse = await foyer.annule(foyer.sam, kebab)

    assert reponse.status_code == 200
    assert reponse.json()["restored_planned"] is False
    assert reponse.json()["patch"]["meal_row"]["state"] == "nothing_planned"
    assert foyer.case_de(foyer.sam) is None


async def test_une_saisie_de_plus_de_7_jours_rend_422_sans_etat(foyer: Foyer) -> None:
    vieille, a_7_jours = foyer.ajout_ancien(8), foyer.ajout_ancien(7)

    reponse = await foyer.annule(foyer.sam, vieille)

    assert (reponse.status_code, reponse.json()["code"]) == (422, "cible_impossible")
    assert "today" not in reponse.json()
    assert foyer.saisie(vieille) == (1, False, None)
    assert (await foyer.annule(foyer.sam, a_7_jours)).status_code == 200


@pytest.mark.parametrize(
    "corps",
    [
        {"entry_version": 0},
        {"entry_version": 2**31},
        {"entry_version": "1"},
        {"entry_version": 1.0},
        {},
        {"entry_version": 1, "restored_planned": False},
    ],
    ids=["zero", "hors d'un integer", "texte", "decimal", "absente", "champ en trop"],
)
async def test_un_corps_hors_contrat_rend_422_sans_rien_annuler(foyer: Foyer, corps: dict[str, Any]) -> None:
    kebab = await foyer.note(foyer.sam, KEBAB)

    reponse = await foyer.annule(foyer.sam, kebab, corps)

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert reponse.json()["errors"], "refusé par la route, avant la base"
    assert foyer.saisie(kebab) == (1, False, None)


async def test_un_identifiant_qui_n_est_pas_un_uuid_rend_422(foyer: Foyer) -> None:
    reponse = await foyer.annule(foyer.sam, "pas-un-uuid", {"entry_version": 1})

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_sans_cle_d_idempotence_rien_n_est_annule(foyer: Foyer) -> None:
    kebab = await foyer.note(foyer.sam, KEBAB)

    reponse = await foyer.annule(foyer.sam, kebab, sans_cle=True)

    assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")
    assert foyer.saisie(kebab) == (1, False, None)


def reste_de(foyer: Foyer) -> tuple[str, bool] | None:
    """L'état de la case du reste de la journée de Sam, et si elle a une heure ; `None` sans case."""
    ligne = foyer.fabrique.admin.execute(
        "select state, eaten_at is not null from public.meal_slot"
        " where user_profile_id = %s and day = %s and meal = 'collation'",
        (foyer.sam, foyer.jour),
    ).fetchone()
    return None if ligne is None else (str(ligne[0]), bool(ligne[1]))


async def test_le_reste_de_la_journee_s_annule_et_sa_case_s_en_va_avec_la_derniere_saisie(
    foyer: Foyer,
) -> None:
    pomme = await foyer.note(foyer.sam, KEBAB | {"label": "Pomme", "kcal": 80}, meal="rest")
    biscuits = await foyer.note(foyer.sam, DESSERT, meal="rest")

    derniere = await foyer.annule(foyer.sam, biscuits)

    assert derniere.status_code == 200, derniere.text
    assert (derniere.json()["entry"]["meal"], derniere.json()["entry"]["kind"]) == ("rest", "addition")
    assert reste_de(foyer) == ("mange", True)
    premiere = await foyer.annule(foyer.sam, pomme)
    assert premiere.status_code == 200, premiere.text
    assert reste_de(foyer) is None


async def test_le_reste_annule_rend_a_l_ancienne_appli_sa_case_sautee(foyer: Foyer) -> None:
    foyer.fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
        " values (%s, %s, %s, 'collation', 'saute')",
        (foyer.foyer, foyer.sam, foyer.jour),
    )
    pomme = await foyer.note(foyer.sam, KEBAB, meal="rest")
    assert reste_de(foyer) == ("mange", True)

    reponse = await foyer.annule(foyer.sam, pomme)

    assert reponse.status_code == 200, reponse.text
    assert reste_de(foyer) == ("saute", False)
