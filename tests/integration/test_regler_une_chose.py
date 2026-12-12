"""Régler une chose à faire et annuler un « Jeté » (0239) : la surface des fonctions, puis leurs routes.

`public.regle_une_chose` et `public.annule_un_jete` décident sous leurs propres verrous et écrivent dans des
tables où aucun rôle n'écrit : elles sont `security definer`, au `search_path` fixé (leurs droits sont dans
`test_surface.py`). Leurs cas sont dans `tests/db/regler-une-chose.test.ts` ; ici, les routes : le corps
borné, l'horloge lue une fois, le statut traduit, `today` sur un `409`, et le parcours entier.
"""

from collections.abc import AsyncIterator, Callable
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


@pytest.mark.parametrize(
    ("fonction", "arguments"),
    [
        (
            "public.regle_une_chose(text, uuid[], date, text)",
            "p_kind text, p_portions uuid[], p_today_day date, p_today_meal text",
        ),
        (
            "public.annule_un_jete(uuid, date, text)",
            "p_resolution uuid, p_today_day date, p_today_meal text",
        ),
    ],
)
def test_la_fonction_est_definer_sans_instant_au_search_path_fixe(
    fabrique: Fabrique, fonction: str, arguments: str
) -> None:
    assert fabrique.admin.execute(
        "select pg_get_function_identity_arguments(oid), pg_get_function_result(oid), prosecdef, provolatile,"
        " proconfig from pg_proc where oid = %s::regprocedure",
        (fonction,),
    ).fetchone() == (arguments, "jsonb", True, "v", ["search_path=public, pg_temp"])


CHOSES = "/api/v1/me/chore-resolutions"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
LASAGNES = "Lasagnes aux légumes"
CHILI = "Chili con carne"
CLES_DU_MORCEAU = {"chore", "worlds", "server_now"}
CHAMPS_DU_PROBLEME = ("type", "title", "status", "detail", "code")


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

    async def regle(
        self, personne: UUID, corps: object, *, cle: str | None = None, sans_cle: bool = False
    ) -> httpx.Response:
        return await self.client.post(
            CHOSES, json=corps, headers=self._en_tetes(personne, None if sans_cle else cle or str(uuid4()))
        )

    async def jette(self, personne: UUID, *parts: UUID) -> dict[str, Any]:
        reponse = await self.regle(personne, jete(*parts))
        assert reponse.status_code == 200, reponse.text
        return reponse.json()  # type: ignore[no-any-return]

    async def annule(
        self, personne: UUID, reglement: object, *, cle: str | None = None, sans_cle: bool = False
    ) -> httpx.Response:
        return await self.client.post(
            f"{CHOSES}/{reglement}/cancellations",
            headers=self._en_tetes(personne, None if sans_cle else cle or str(uuid4())),
        )

    def part(self, label: str, *, location: str, state: str, expire_dans: timedelta) -> UUID:
        """Une part du foyer, son échéance comptée depuis l'horloge de la base."""
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g, carb_g,"
            " fat_g, location, state, expires_at) values (%s, %s, %s, 340, 480, 31, 5, 40, 15, %s, %s,"
            " now() + %s)",
            (identifiant, self.foyer, label, location, state, expire_dans),
        )
        return identifiant

    def a_jeter(self) -> UUID:
        """Décongelée et échue depuis une heure : la chose propose « Jeté »."""
        return self.part(LASAGNES, location="frigo", state="decongelee", expire_dans=timedelta(hours=-1))

    def au_congelateur(self) -> UUID:
        return self.part(CHILI, location="congelateur", state="au_frais", expire_dans=timedelta(days=60))

    def prevu_ce_soir(self, personne: UUID, portion: UUID) -> None:
        """La part est prévue au dîner : « à sortir » se propose 24 h avant, à l'horloge de la base."""
        self.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
            " values (%s, %s, %s, 'diner', 'prevu', %s)",
            (self.foyer, personne, self.jour, portion),
        )

    def etat(self, portion: UUID) -> tuple[str, str]:
        ligne = self.fabrique.admin.execute(
            "select location, state from public.portion where id = %s", (portion,)
        ).fetchone()
        assert ligne is not None
        return ligne  # type: ignore[return-value]

    def fin_de_l_annulation(self, reglement: str) -> datetime:
        ligne = self.fabrique.admin.execute(
            "select undo_until from public.chore_resolution where id = %s", (reglement,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def expire(self, reglement: str) -> None:
        """Le « Jeté » a passé ses 30 s : l'horloge de la base ne se fige pas depuis la route."""
        self.fabrique.admin.execute(
            "update public.chore_resolution set undo_until = now() - interval '1 second' where id = %s",
            (reglement,),
        )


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


def jete(*parts: UUID) -> dict[str, Any]:
    return {"kind": "discard_thawed", "portion_ids": [str(p) for p in parts]}


def sors(*parts: UUID) -> dict[str, Any]:
    return {"kind": "take_out", "portion_ids": [str(p) for p in parts]}


def du_probleme(reponse: httpx.Response) -> dict[str, Any]:
    return {champ: reponse.json()[champ] for champ in CHAMPS_DU_PROBLEME}


async def test_jeter_rend_la_chose_suivante_le_frigo_et_de_quoi_annuler(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    chili = foyer.au_congelateur()
    foyer.prevu_ce_soir(foyer.sam, chili)

    reponse = await foyer.regle(foyer.sam, jete(lasagnes))

    assert reponse.status_code == 200
    assert "location" not in reponse.headers
    corps = reponse.json()
    assert corps.keys() == {"resolved", "skipped", "resolution_id", "undo_until", "patch"}
    assert (corps["resolved"], corps["skipped"]) == (1, 0)
    assert datetime.fromisoformat(corps["undo_until"]) == foyer.fin_de_l_annulation(corps["resolution_id"])
    morceau = corps["patch"]
    assert morceau.keys() == CLES_DU_MORCEAU | {"outcome"}
    assert morceau["outcome"] == "done"
    assert datetime.fromisoformat(morceau["server_now"]) == foyer.instant
    assert morceau["server_now"].endswith("Z")
    assert (morceau["chore"]["kind"], morceau["chore"]["portion_ids"]) == ("take_out", [str(chili)])
    assert morceau["worlds"].keys() == {"fridge"}
    assert (morceau["worlds"]["fridge"]["state"], morceau["worlds"]["fridge"]["to_discard"]) == (
        "to_take_out",
        0,
    )
    assert foyer.etat(lasagnes) == ("frigo", "jetee")


async def test_sortir_deux_parts_de_chili_ne_rend_rien_a_annuler(foyer: Foyer) -> None:
    chili = [foyer.au_congelateur(), foyer.au_congelateur()]
    foyer.prevu_ce_soir(foyer.sam, chili[0])
    foyer.prevu_ce_soir(foyer.lea, chili[1])

    reponse = await foyer.regle(foyer.sam, sors(*chili))

    assert reponse.status_code == 200
    corps = reponse.json()
    assert (corps["resolved"], corps["skipped"], corps["resolution_id"], corps["undo_until"]) == (
        2,
        0,
        None,
        None,
    )
    assert corps["patch"]["chore"] is None
    assert corps["patch"]["outcome"] == "done"
    assert [foyer.etat(portion) for portion in chili] == [("frigo", "decongelee")] * 2


async def test_deja_reglee_par_lea_rend_200_sans_rien_changer(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    await foyer.jette(foyer.lea, lasagnes)

    corps = await foyer.jette(foyer.sam, lasagnes)

    assert (corps["resolved"], corps["skipped"], corps["resolution_id"], corps["undo_until"]) == (
        0,
        1,
        None,
        None,
    )
    assert corps["patch"]["outcome"] == "already_done"
    assert corps["patch"]["chore"] is None


async def test_une_part_d_un_autre_foyer_rend_la_reponse_d_une_part_inconnue(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()

    d_ailleurs = await foyer.jette(foyer.eve, lasagnes)
    inconnue = await foyer.jette(foyer.eve, uuid4())

    sans_instant = {**d_ailleurs, "patch": d_ailleurs["patch"] | {"server_now": None}}
    assert sans_instant == {**inconnue, "patch": inconnue["patch"] | {"server_now": None}}
    assert (d_ailleurs["resolved"], d_ailleurs["skipped"]) == (0, 1)
    assert str(lasagnes) not in str(d_ailleurs)
    assert foyer.etat(lasagnes) == ("frigo", "decongelee")


async def test_une_part_jetee_ou_non_rend_partly_done(foyer: Foyer) -> None:
    echue, pas_echue = foyer.a_jeter(), foyer.au_congelateur()

    corps = await foyer.jette(foyer.sam, echue, pas_echue)

    assert (corps["resolved"], corps["skipped"], corps["patch"]["outcome"]) == (1, 1, "partly_done")
    assert foyer.etat(pas_echue) == ("congelateur", "au_frais")


async def test_cinquante_parts_passent(foyer: Foyer) -> None:
    corps = await foyer.jette(foyer.sam, *(uuid4() for _ in range(50)))

    assert (corps["resolved"], corps["skipped"]) == (0, 50)


Corps = Callable[[str], dict[str, Any]]


@pytest.mark.parametrize(
    "corps",
    [
        lambda part: {"kind": "discard_thawed", "portion_ids": [part, *(str(uuid4()) for _ in range(50))]},
        lambda part: {"kind": "discard_thawed", "portion_ids": [part, part]},
        lambda _: {"kind": "discard_thawed", "portion_ids": []},
        lambda part: {"kind": "discard_thawed", "portion_ids": [part, "pas-un-uuid"]},
        lambda part: {"kind": "discard_thawed", "portion_ids": [part, None]},
        lambda part: {"kind": "eat", "portion_ids": [part]},
        lambda part: {"portion_ids": [part]},
        lambda _: {"kind": "discard_thawed"},
        lambda part: {"kind": "discard_thawed", "portion_ids": [part], "resolved": 1},
    ],
    ids=[
        "51 parts",
        "doublon",
        "aucune part",
        "pas un uuid",
        "part nulle",
        "genre inconnu",
        "sans genre",
        "sans parts",
        "champ en trop",
    ],
)
async def test_un_corps_hors_contrat_rend_422_sans_rien_jeter(foyer: Foyer, corps: Corps) -> None:
    lasagnes = foyer.a_jeter()

    reponse = await foyer.regle(foyer.sam, corps(str(lasagnes)))

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert reponse.json()["errors"], "refusé par la route, avant la base"
    assert foyer.etat(lasagnes) == ("frigo", "decongelee")


async def test_sans_cle_d_idempotence_rien_n_est_jete(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()

    reponse = await foyer.regle(foyer.sam, jete(lasagnes), sans_cle=True)

    assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")
    assert foyer.etat(lasagnes) == ("frigo", "decongelee")


async def test_la_meme_cle_rejoue_la_reponse_gardee(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    premiere = await foyer.regle(foyer.sam, jete(lasagnes), cle="jete-1")
    foyer.a(20)

    rejouee = await foyer.regle(foyer.sam, jete(lasagnes), cle="jete-1")

    assert rejouee.status_code == 200
    assert rejouee.json() == premiere.json(), "la réponse gardée, et non une seconde lecture"


async def test_annuler_le_jete_rend_la_part_et_remet_la_chose_en_tete(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    chili = foyer.au_congelateur()
    foyer.prevu_ce_soir(foyer.sam, chili)
    jete_ = await foyer.jette(foyer.sam, lasagnes)
    foyer.a(20)

    reponse = await foyer.annule(foyer.sam, jete_["resolution_id"])

    assert reponse.status_code == 200
    assert "location" not in reponse.headers
    corps = reponse.json()
    assert corps.keys() == {"restored", "patch"}
    assert corps["restored"] == 1
    morceau = corps["patch"]
    assert morceau.keys() == CLES_DU_MORCEAU | {"outcome"}
    assert morceau["outcome"] == "done"
    assert datetime.fromisoformat(morceau["server_now"]) == foyer.instant
    assert (morceau["chore"]["kind"], morceau["chore"]["portion_ids"]) == ("discard_thawed", [str(lasagnes)])
    assert (morceau["worlds"]["fridge"]["state"], morceau["worlds"]["fridge"]["to_discard"]) == (
        "to_discard",
        1,
    )
    assert foyer.etat(lasagnes) == ("frigo", "decongelee")


async def test_la_seconde_annulation_d_un_autre_telephone_ne_change_rien(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    jete_ = await foyer.jette(foyer.sam, lasagnes)
    premiere = await foyer.annule(foyer.sam, jete_["resolution_id"], cle="telephone")

    seconde = await foyer.annule(foyer.lea, jete_["resolution_id"], cle="tablette")

    assert seconde.status_code == 200
    assert seconde.json()["restored"] == premiere.json()["restored"] == 1
    assert (premiere.json()["patch"]["outcome"], seconde.json()["patch"]["outcome"]) == (
        "done",
        "already_done",
    )
    assert seconde.json()["patch"]["chore"] == premiere.json()["patch"]["chore"]
    assert foyer.etat(lasagnes) == ("frigo", "decongelee")


async def test_apres_30_s_l_annulation_rend_409_avec_l_etat_a_jour(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    chili = foyer.au_congelateur()
    foyer.prevu_ce_soir(foyer.sam, chili)
    jete_ = await foyer.jette(foyer.sam, lasagnes)
    foyer.expire(jete_["resolution_id"])

    reponse = await foyer.annule(foyer.sam, jete_["resolution_id"])

    assert (reponse.status_code, reponse.json()["code"]) == (409, "annulation_trop_tard")
    aujourd_hui = reponse.json()["today"]
    assert aujourd_hui.keys() == CLES_DU_MORCEAU
    assert (aujourd_hui["chore"]["kind"], aujourd_hui["chore"]["portion_ids"]) == ("take_out", [str(chili)])
    assert aujourd_hui["chore"]["for"] == {"day": foyer.jour.isoformat(), "meal": "dinner"}
    assert datetime.fromisoformat(aujourd_hui["server_now"]) == foyer.instant
    assert foyer.etat(lasagnes) == ("frigo", "jetee")


async def test_un_jete_d_un_autre_foyer_rend_le_404_d_un_jete_inconnu(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    jete_ = await foyer.jette(foyer.sam, lasagnes)

    inconnu = await foyer.annule(foyer.sam, uuid4())
    d_ailleurs = await foyer.annule(foyer.eve, jete_["resolution_id"])

    assert (inconnu.status_code, inconnu.json()["code"]) == (404, "reglement_introuvable")
    assert "today" not in inconnu.json()
    assert du_probleme(d_ailleurs) == du_probleme(inconnu)
    assert d_ailleurs.json().keys() == inconnu.json().keys()
    assert foyer.etat(lasagnes) == ("frigo", "jetee")


async def test_un_identifiant_de_jete_qui_n_est_pas_un_uuid_rend_422(foyer: Foyer) -> None:
    reponse = await foyer.annule(foyer.sam, "pas-un-uuid")

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_sans_cle_d_idempotence_rien_n_est_rendu(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    jete_ = await foyer.jette(foyer.sam, lasagnes)

    reponse = await foyer.annule(foyer.sam, jete_["resolution_id"], sans_cle=True)

    assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")
    assert foyer.etat(lasagnes) == ("frigo", "jetee")
