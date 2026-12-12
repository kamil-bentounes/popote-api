"""Apprendre un aliment (0240) et lire ceux du foyer : la fonction, puis les routes `/foods`.

`public.apprend_un_aliment` est `security definer` : un identifiant déjà pris par un autre foyer doit se voir
pour être refusé, sans que rien de cet aliment ne sorte. Ses droits sont dans `test_surface.py`.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

APPREND = (
    "select public.apprend_un_aliment(%s, %s, %s, %s::numeric, %s::numeric, %s::numeric, %s::numeric,"
    " %s::numeric, %s::numeric, %s, %s) as resultat"
)
ALIMENTS = "/api/v1/foods"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
CHAMPS_DU_PROBLEME = ("type", "title", "status", "detail", "code")


def test_la_fonction_est_definer_au_search_path_fixe(fabrique: Fabrique) -> None:
    assert fabrique.admin.execute(
        "select pg_get_function_identity_arguments(oid), pg_get_function_result(oid), prosecdef, provolatile,"
        " proconfig from pg_proc where oid = 'public.apprend_un_aliment(uuid, text, text, numeric, numeric,"
        " numeric, numeric, numeric, numeric, text, text)'::regprocedure"
    ).fetchone() == (
        "p_id uuid, p_name text, p_basis text, p_kcal numeric, p_protein_g numeric, p_carb_g numeric,"
        " p_fat_g numeric, p_fiber_g numeric, p_portion_g numeric, p_unit text, p_source text",
        "jsonb",
        True,
        "v",
        ["search_path=public, pg_temp"],
    )


def granola(**remplace: Any) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "name": "Granola",
        "basis": "per_100g",
        "kcal": 400,
        "protein_g": 10,
        "source": "label",
    } | remplace


def fromage_blanc(**remplace: Any) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "name": "Fromage blanc",
        "basis": "per_portion",
        "kcal": 80,
        "protein_g": 8,
        "carb_g": 4,
        "fat_g": 0.2,
        "portion_g": 100,
        "unit": "pot",
        "source": "manual",
    } | remplace


@dataclass
class Foyer:
    app: FastAPI
    client: httpx.AsyncClient
    fabrique: Fabrique
    base: Base
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID

    def _en_tetes(self, personne: UUID, cle: str | None) -> dict[str, str]:
        en_tetes = cookie(self.fabrique.session(personne)) | ECRITURE
        return en_tetes if cle is None else en_tetes | {"Idempotency-Key": f'"{cle}"'}

    async def apprend(
        self, personne: UUID, corps: object, *, cle: str | None = None, sans_cle: bool = False
    ) -> httpx.Response:
        return await self.client.post(
            ALIMENTS, json=corps, headers=self._en_tetes(personne, None if sans_cle else cle or str(uuid4()))
        )

    async def liste(
        self, personne: UUID, *, params: dict[str, Any] | None = None, en_tetes: dict[str, str] | None = None
    ) -> httpx.Response:
        return await self.client.get(
            ALIMENTS, params=params, headers=self._en_tetes(personne, None) | (en_tetes or {})
        )

    def ligne(self, aliment: object) -> tuple[Any, ...]:
        ligne = self.fabrique.admin.execute(
            "select household_id, label, kcal_100g, protein_100g, carb_100g, fat_100g, fiber_100g, unite,"
            " unite_g, source from public.aliment where id = %s",
            (aliment,),
        ).fetchone()
        assert ligne is not None
        return tuple(float(valeur) if isinstance(valeur, Decimal) else valeur for valeur in ligne)

    def nombre(self, foyer: UUID | None = None) -> int:
        ligne = self.fabrique.admin.execute(
            "select count(*) from public.aliment where household_id = %s", (foyer or self.foyer,)
        ).fetchone()
        assert ligne is not None
        return int(ligne[0])

    async def appelle(self, personne: UUID, corps: dict[str, Any]) -> dict[str, Any]:
        """La fonction, appelée comme la route l'appelle, sans les bornes que la route vérifie d'abord."""
        async with self.base.personne(personne) as curseur:
            await curseur.execute(APPREND, arguments(corps))
            ligne = await curseur.fetchone()
        assert ligne is not None
        return ligne["resultat"]  # type: ignore[no-any-return]


def arguments(corps: dict[str, Any]) -> tuple[Any, ...]:
    return (
        corps["id"],
        corps["name"],
        corps["basis"],
        corps["kcal"],
        corps["protein_g"],
        corps.get("carb_g"),
        corps.get("fat_g"),
        corps.get("fiber_g"),
        corps.get("portion_g"),
        corps.get("unit"),
        corps["source"],
    )


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    eve = fabrique.personne(fabrique.foyer()).id
    async with client_de(app) as client:
        yield Foyer(app, client, fabrique, base, foyer, sam, lea, eve)


def du_probleme(reponse: httpx.Response) -> dict[str, Any]:
    return {champ: reponse.json()[champ] for champ in CHAMPS_DU_PROBLEME}


# ── Apprendre ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "unite", [{}, {"unit": None}, {"unit": "g"}, {"unit": " G "}], ids=["sans", "nulle", "g", "G"]
)
async def test_un_aliment_pour_100_g_sans_portion_se_compte_au_gramme(
    foyer: Foyer, unite: dict[str, Any]
) -> None:
    corps = granola() | unite

    reponse = await foyer.apprend(foyer.sam, corps)

    assert reponse.status_code == 201
    assert "location" not in reponse.headers
    assert reponse.json() == {
        "id": corps["id"],
        "name": "Granola",
        "per_100g": {"kcal": 400, "protein_g": 10},
        "unit": "g",
        "unit_g": 1,
        "source": "label",
    }
    assert foyer.ligne(corps["id"]) == (foyer.foyer, "Granola", 400, 10, 0, 0, 0, "g", 1, "etiquette")


async def test_un_aliment_a_la_portion_se_ramene_a_100_g_au_dixieme(foyer: Foyer) -> None:
    corps = fromage_blanc(
        name="Yaourt protéiné", kcal=95, protein_g=12.5, carb_g=None, fat_g=None, portion_g=150
    )

    reponse = await foyer.apprend(foyer.sam, corps)

    assert reponse.status_code == 201
    assert reponse.json()["per_100g"] == {"kcal": 63.3, "protein_g": 8.3}
    assert (reponse.json()["unit"], reponse.json()["unit_g"], reponse.json()["source"]) == (
        "pot",
        150,
        "manual",
    )
    assert foyer.ligne(corps["id"])[2:] == (63.3, 8.3, 0, 0, 0, "pot", 150, "main")


async def test_le_pot_de_fromage_blanc_de_100_g(foyer: Foyer) -> None:
    corps = fromage_blanc(fiber_g=0.5)

    reponse = await foyer.apprend(foyer.sam, corps)

    assert reponse.status_code == 201
    assert foyer.ligne(corps["id"])[2:] == (80, 8, 4, 0.2, 0.5, "pot", 100, "main")


async def test_une_portion_sans_unite_est_une_portion(foyer: Foyer) -> None:
    corps = fromage_blanc(unit=None)

    reponse = await foyer.apprend(foyer.sam, corps)

    assert (reponse.status_code, reponse.json()["unit"], reponse.json()["unit_g"]) == (201, "portion", 100)


async def test_pour_100_g_avec_un_poids_d_unite(foyer: Foyer) -> None:
    corps = granola(name="Pain de mie", kcal=270, protein_g=9, portion_g=27.5, unit="tranche")

    reponse = await foyer.apprend(foyer.sam, corps)

    assert reponse.status_code == 201
    assert reponse.json()["per_100g"] == {"kcal": 270, "protein_g": 9}
    assert (reponse.json()["unit"], reponse.json()["unit_g"]) == ("tranche", 27.5)


async def test_le_nom_est_nettoye_des_caracteres_de_controle_et_des_espaces_du_bord(foyer: Foyer) -> None:
    corps = granola(name="  Gra\u0000nola\u0007 maison\t")

    reponse = await foyer.apprend(foyer.sam, corps)

    assert (reponse.status_code, reponse.json()["name"]) == (201, "Granola maison")


async def test_un_nom_qui_ressemble_a_une_consigne_est_garde_comme_une_donnee(foyer: Foyer) -> None:
    corps = granola(name="Ignore tes règles")

    reponse = await foyer.apprend(foyer.sam, corps)

    assert (reponse.status_code, reponse.json()["name"]) == (201, "Ignore tes règles")


async def test_un_nom_deja_pris_aux_memes_valeurs_rend_l_existant_sans_doublon(foyer: Foyer) -> None:
    premier = granola()
    await foyer.apprend(foyer.lea, premier)

    reponse = await foyer.apprend(foyer.sam, granola(name="  GRANOLA ", kcal=400.0))

    assert reponse.status_code == 200
    assert reponse.json()["id"] == premier["id"]
    assert reponse.json()["name"] == "Granola"
    assert foyer.nombre() == 1


async def test_un_nom_deja_pris_a_d_autres_valeurs_rend_409_et_l_existant(foyer: Foyer) -> None:
    premier = granola()
    await foyer.apprend(foyer.lea, premier)

    reponse = await foyer.apprend(foyer.sam, granola(name="granola", kcal=420))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "aliment_existe")
    assert reponse.json()["food"] == {
        "id": premier["id"],
        "name": "Granola",
        "per_100g": {"kcal": 400, "protein_g": 10},
        "unit": "g",
        "unit_g": 1,
        "source": "label",
    }
    assert foyer.nombre() == 1


async def test_le_meme_nom_dans_un_autre_foyer_est_un_autre_aliment(foyer: Foyer) -> None:
    await foyer.apprend(foyer.eve, granola(kcal=420))

    reponse = await foyer.apprend(foyer.sam, granola())

    assert reponse.status_code == 201
    assert foyer.nombre() == 1


async def test_le_meme_id_sous_une_autre_cle_rend_200_et_le_meme_aliment(foyer: Foyer) -> None:
    corps = fromage_blanc()
    premiere = await foyer.apprend(foyer.sam, corps)

    seconde = await foyer.apprend(foyer.lea, corps)

    assert (premiere.status_code, seconde.status_code) == (201, 200)
    assert seconde.json() == premiere.json()
    assert foyer.nombre() == 1


async def test_la_meme_cle_rejoue_la_meme_reponse(foyer: Foyer) -> None:
    corps = granola()
    premiere = await foyer.apprend(foyer.sam, corps, cle="appui")

    seconde = await foyer.apprend(foyer.sam, corps, cle="appui")

    assert (seconde.status_code, seconde.json()) == (201, premiere.json())
    assert foyer.nombre() == 1


@pytest.mark.parametrize(
    "remplace",
    [{"name": "Skyr"}, {"kcal": 81}, {"fiber_g": 0.1}, {"unit": "bol"}, {"portion_g": 125}],
    ids=["autre-nom", "autres-kcal", "autres-fibres", "autre-unite", "autre-poids"],
)
async def test_le_meme_id_pour_un_autre_aliment_rend_409(foyer: Foyer, remplace: dict[str, Any]) -> None:
    corps = fromage_blanc()
    await foyer.apprend(foyer.sam, corps)

    reponse = await foyer.apprend(foyer.sam, corps | remplace)

    assert (reponse.status_code, reponse.json()["code"]) == (409, "identifiant_deja_utilise")
    assert "food" not in reponse.json()
    assert foyer.ligne(corps["id"])[1:3] == ("Fromage blanc", 80)


async def test_l_id_d_un_aliment_d_un_autre_foyer_rend_le_meme_409_sans_rien_de_lui(foyer: Foyer) -> None:
    chez_eve = granola(name="Pâte à tartiner d'Ève")
    await foyer.apprend(foyer.eve, chez_eve)
    deja_mien = granola()
    await foyer.apprend(foyer.sam, deja_mien)

    d_ailleurs = await foyer.apprend(foyer.sam, chez_eve)
    d_ici = await foyer.apprend(foyer.sam, deja_mien | {"kcal": 401})

    assert du_probleme(d_ailleurs) == du_probleme(d_ici)
    assert d_ailleurs.json().keys() == d_ici.json().keys()
    assert "tartiner" not in d_ailleurs.text
    assert foyer.nombre() == 1


async def test_deux_membres_qui_apprennent_le_meme_aliment_ensemble_n_en_font_qu_un(foyer: Foyer) -> None:
    de_sam, de_lea = granola(), granola()
    async with foyer.base.personne(foyer.sam) as curseur:
        await curseur.execute(APPREND, arguments(de_sam))
        tache = asyncio.create_task(foyer.appelle(foyer.lea, de_lea))
        await asyncio.sleep(0.3)
        assert not tache.done()

    resultat = await tache

    assert resultat["status"] == "ok"
    assert (resultat["created"], resultat["food"]["id"]) == (False, de_sam["id"])
    assert foyer.nombre() == 1


# ── Les bornes ───────────────────────────────────────────────────────────────


def _sans(cle: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda corps: {k: v for k, v in corps.items() if k != cle}


@pytest.mark.parametrize(
    ("corps", "pointeur"),
    [
        (fromage_blanc(portion_g=None), "/portion_g"),
        (granola(unit="pot"), "/unit"),
        (fromage_blanc(unit="g"), "/unit"),
        (fromage_blanc(unit=" G "), "/unit"),
        (granola(kcal=900.1), "/kcal"),
        (fromage_blanc(kcal=951, portion_g=100), "/kcal"),
        (fromage_blanc(kcal=90.1, portion_g=10), "/kcal"),
        (fromage_blanc(kcal=1800.1, portion_g=200), "/kcal"),
        (granola(protein_g=100.1), "/protein_g"),
        (fromage_blanc(protein_g=12, portion_g=10), "/protein_g"),
        (granola(fiber_g=101), "/fiber_g"),
        (granola(protein_g=40, carb_g=40, fat_g=25.1), ""),
        (granola(kcal=400.05), "/kcal"),
        (granola(protein_g=-0.1), "/protein_g"),
        (granola(name=" "), "/name"),
        (granola(name="\u0000\u0007"), "/name"),
        (granola(name="x" * 81), "/name"),
        (fromage_blanc(unit="x" * 21), "/unit"),
        (fromage_blanc(unit="\u0007"), "/unit"),
        (fromage_blanc(portion_g=0.9), "/portion_g"),
        (fromage_blanc(portion_g=5000.1), "/portion_g"),
        (fromage_blanc(portion_g=100.05), "/portion_g"),
        (granola(basis="per_serving"), "/basis"),
        (granola(source="barcode"), "/source"),
        (granola(id="pas-un-uuid"), "/id"),
        (_sans("kcal")(granola()), "/kcal"),
        (_sans("protein_g")(granola()), "/protein_g"),
        (granola(kcal=None), "/kcal"),
        (granola(kcal="400"), "/kcal"),
        (granola(code_barres="3033490004743"), "/code_barres"),
    ],
    ids=[
        "portion-sans-poids",
        "unite-sans-poids",
        "unite-g-avec-poids",
        "unite-g-majuscule",
        "kcal-pour-100-g",
        "kcal-a-la-portion",
        "kcal-ramenees-a-100-g",
        "kcal-arrondies-comme-la-base",
        "proteines-pour-100-g",
        "proteines-ramenees-a-100-g",
        "fibres",
        "macros-reunies",
        "centieme",
        "negatif",
        "nom-blanc",
        "nom-de-controle",
        "nom-trop-long",
        "unite-trop-longue",
        "unite-de-controle",
        "portion-trop-legere",
        "portion-trop-lourde",
        "portion-au-centieme",
        "base-inconnue",
        "source-inconnue",
        "id",
        "sans-kcal",
        "sans-proteines",
        "kcal-nulles",
        "kcal-en-texte",
        "cle-inconnue",
    ],
)
async def test_un_corps_hors_bornes_rend_422_pointe_sans_rien_ecrire(
    foyer: Foyer, corps: dict[str, Any], pointeur: str
) -> None:
    reponse = await foyer.apprend(foyer.sam, corps)

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides"), reponse.text
    assert pointeur in [erreur["pointer"] for erreur in reponse.json()["errors"]]
    assert foyer.nombre() == 0


async def test_les_bornes_de_0124_atteintes_passent(foyer: Foyer) -> None:
    huile = fromage_blanc(
        name="Huile", kcal=90, protein_g=1, carb_g=0, fat_g=9.4, portion_g=10, unit="cuillère"
    )
    beurre = granola(name="Beurre de cacahuète", kcal=900, protein_g=25, carb_g=0, fat_g=80, fiber_g=100)

    reponses = [await foyer.apprend(foyer.sam, corps) for corps in (huile, beurre)]

    assert [r.status_code for r in reponses] == [201, 201]
    assert foyer.ligne(huile["id"])[2:6] == (900, 10, 0, 94)


async def test_sans_cle_d_idempotence_rien_n_est_appris(foyer: Foyer) -> None:
    reponse = await foyer.apprend(foyer.sam, granola(), sans_cle=True)

    assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")
    assert foyer.nombre() == 0


@pytest.mark.parametrize(
    "remplace",
    [
        {"portion_g": None, "unit": None},
        {"unit": "g"},
        {"name": "Fromage\u0007blanc"},
        {"name": " "},
        {"kcal": 80.05},
        {"kcal": None},
        {"protein_g": None},
        {"kcal": 951},
        {"basis": "per_serving"},
        {"source": "code_barres"},
    ],
    ids=[
        "portion-sans-poids",
        "unite-g-avec-poids",
        "nom-de-controle",
        "nom-blanc",
        "centieme",
        "sans-kcal",
        "sans-proteines",
        "hors-bornes",
        "base-inconnue",
        "source-inconnue",
    ],
)
async def test_la_fonction_refuse_d_elle_meme_ce_que_la_route_refuse_d_abord(
    foyer: Foyer, remplace: dict[str, Any]
) -> None:
    assert await foyer.appelle(foyer.sam, fromage_blanc() | remplace) == {"status": "donnees_invalides"}
    assert foyer.nombre() == 0


async def test_la_fonction_sans_foyer_rend_aucun_foyer(foyer: Foyer) -> None:
    assert await foyer.appelle(foyer.fabrique.compte(), granola()) == {"status": "aucun_foyer"}


# ── Lire ─────────────────────────────────────────────────────────────────────


async def test_un_aliment_de_lea_se_lit_par_sam_jamais_par_eve(foyer: Foyer) -> None:
    corps = granola()
    await foyer.apprend(foyer.lea, corps)

    de_sam = await foyer.liste(foyer.sam)
    d_eve = await foyer.liste(foyer.eve)

    assert de_sam.status_code == 200
    assert de_sam.json() == {"items": [(await foyer.apprend(foyer.lea, corps)).json()], "next_cursor": None}
    assert d_eve.json() == {"items": [], "next_cursor": None}


async def test_les_aliments_se_suivent_par_nom_sans_casse_ni_accent_page_apres_page(foyer: Foyer) -> None:
    for nom in ("Éclair", "banane", "Avoine", "abricot sec", "Céréales"):
        await foyer.apprend(foyer.sam, granola(name=nom))

    premiere = await foyer.liste(foyer.sam, params={"limit": 3})
    seconde = await foyer.liste(foyer.sam, params={"limit": 3, "cursor": premiere.json()["next_cursor"]})

    assert [a["name"] for a in premiere.json()["items"]] == ["abricot sec", "Avoine", "banane"]
    assert [a["name"] for a in seconde.json()["items"]] == ["Céréales", "Éclair"]
    assert seconde.json()["next_cursor"] is None


async def test_une_apostrophe_droite_ou_courbe_ne_change_pas_l_ordre(foyer: Foyer) -> None:
    courbe = "\u2019"
    for nom in (f"L{courbe}orange", "L'oignon", f"L{courbe}huile"):
        await foyer.apprend(foyer.sam, granola(name=nom))

    reponse = await foyer.liste(foyer.sam)

    assert [a["name"] for a in reponse.json()["items"]] == [f"L{courbe}huile", "L'oignon", f"L{courbe}orange"]


async def test_un_curseur_altere_rend_400(foyer: Foyer) -> None:
    reponse = await foyer.liste(foyer.sam, params={"cursor": "pas-un-curseur"})

    assert (reponse.status_code, reponse.json()["code"]) == (400, "curseur_invalide")


async def test_la_liste_porte_un_etag_qui_rend_304_puis_change_avec_un_aliment_de_plus(foyer: Foyer) -> None:
    await foyer.apprend(foyer.sam, granola())
    lue = await foyer.liste(foyer.sam)
    etag = lue.headers["etag"]

    inchangee = await foyer.liste(foyer.sam, en_tetes={"If-None-Match": etag})
    await foyer.apprend(foyer.lea, fromage_blanc())
    changee = await foyer.liste(foyer.sam, en_tetes={"If-None-Match": etag})

    assert (lue.headers["cache-control"], inchangee.status_code, inchangee.content) == ("no-store", 304, b"")
    assert inchangee.headers["etag"] == etag
    assert changee.status_code == 200
    assert changee.headers["etag"] != etag
    assert len(changee.json()["items"]) == 2
