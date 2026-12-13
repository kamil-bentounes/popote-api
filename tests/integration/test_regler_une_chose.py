"""Régler une chose à faire et annuler ce règlement (0459) : la surface des fonctions, puis leurs routes.

`public.regle_une_chose` et `public.annule_un_reglement` décident sous les verrous des gestes du frigo et
écrivent dans des tables où aucun rôle n'écrit : elles sont `security definer`, au `search_path` fixé (leurs
droits sont dans `test_surface.py`). Leurs cas sont dans `tests/db/amendements-aujourdhui.test.ts` ; ici,
les routes : le corps borné, l'horloge lue une fois, le statut traduit, `today` sur un `409`, et le parcours
entier.

L'horloge de la base ne se fige pas depuis la route : les choses attendues ne dépendent pas de l'heure (une
part due aujourd'hui est à jeter toute la journée ; un repas d'hier est passé).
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
            "public.regle_une_chose(text, uuid[], boolean, date, text)",
            "p_kind text, p_portions uuid[], p_confirmed_not_eaten boolean, p_today_day date,"
            " p_today_meal text",
        ),
        (
            "public.annule_un_reglement(uuid, date, text)",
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

    def part(self, label: str, *, location: str, due_on: date, du_plat_de: UUID | None = None) -> UUID:
        """Une part bonne jusqu'à `due_on` exclu ; `du_plat_de` la range dans le plat d'une autre part."""
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g, carb_g,"
            " fat_g, location, state, frozen_at, due_on, dish_id)"
            " values (%s, %s, %s, 340, 480, 31, 5, 40, 15, %s, 'au_frais',"
            " case when %s = 'congelateur' then now() - interval '1 day' end, %s,"
            " (select dish_id from public.portion where id = %s))",
            (identifiant, self.foyer, label, location, location, due_on, du_plat_de),
        )
        return identifiant

    def a_jeter(self, label: str = LASAGNES, *, du_plat_de: UUID | None = None) -> UUID:
        """Une part du frigo due aujourd'hui : la chose propose « Jeté », à toute heure."""
        return self.part(label, location="frigo", due_on=self.jour, du_plat_de=du_plat_de)

    def au_congelateur(self, *, du_plat_de: UUID | None = None) -> UUID:
        return self.part(
            CHILI, location="congelateur", due_on=self.jour + timedelta(days=60), du_plat_de=du_plat_de
        )

    def prevue_hier_soir(self, personne: UUID, portion: UUID) -> None:
        """La part était prévue hier soir, et rien n'est noté : elle y reste liée (« Tu l'as mangée ? »)."""
        self.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
            " values (%s, %s, %s, 'diner', 'prevu', %s)",
            (self.foyer, personne, self.jour - timedelta(days=1), portion),
        )

    def etat(self, portion: UUID) -> tuple[str, str]:
        ligne = self.fabrique.admin.execute(
            "select location, state from public.portion where id = %s", (portion,)
        ).fetchone()
        assert ligne is not None
        return ligne  # type: ignore[return-value]

    def fin_de_l_annulation(self, reglement: str) -> datetime:
        ligne = self.fabrique.admin.execute(
            "select created_at + interval '30 seconds' from public.portion_gesture where id = %s",
            (reglement,),
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def expire(self, reglement: str) -> None:
        """Le règlement a passé ses 30 s : l'horloge de la base ne se fige pas depuis la route."""
        self.fabrique.admin.execute(
            "update public.portion_gesture set created_at = now() - interval '31 seconds' where id = %s",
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


def jete(*parts: UUID, confirme: bool | None = None) -> dict[str, Any]:
    corps: dict[str, Any] = {"kind": "discard", "portion_ids": [str(p) for p in parts]}
    return corps if confirme is None else corps | {"confirmed_not_eaten": confirme}


def sors(*parts: UUID) -> dict[str, Any]:
    return {"kind": "take_out", "portion_ids": [str(p) for p in parts]}


def du_probleme(reponse: httpx.Response) -> dict[str, Any]:
    return {champ: reponse.json()[champ] for champ in CHAMPS_DU_PROBLEME}


async def test_jeter_rend_la_chose_suivante_le_frigo_et_de_quoi_annuler(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    chili = foyer.a_jeter(CHILI)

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
    assert (morceau["chore"]["kind"], morceau["chore"]["portion_ids"]) == ("discard", [str(chili)])
    assert morceau["worlds"].keys() == {"fridge"}
    assert (morceau["worlds"]["fridge"]["state"], morceau["worlds"]["fridge"]["to_discard"]) == (
        "to_discard",
        1,
    )
    assert foyer.etat(lasagnes) == ("frigo", "jetee")


async def test_sortir_deux_parts_de_chili_rend_aussi_de_quoi_annuler(foyer: Foyer) -> None:
    premiere = foyer.au_congelateur()
    chili = [premiere, foyer.au_congelateur(du_plat_de=premiere)]

    reponse = await foyer.regle(foyer.sam, sors(*chili))

    assert reponse.status_code == 200
    corps = reponse.json()
    assert (corps["resolved"], corps["skipped"]) == (2, 0)
    assert datetime.fromisoformat(corps["undo_until"]) == foyer.fin_de_l_annulation(corps["resolution_id"])
    assert corps["patch"]["outcome"] == "done"
    assert [foyer.etat(portion) for portion in chili] == [("frigo", "decongelee")] * 2


async def test_annuler_la_sortie_rend_les_parts_au_congelateur(foyer: Foyer) -> None:
    premiere = foyer.au_congelateur()
    chili = [premiere, foyer.au_congelateur(du_plat_de=premiere)]
    sortie = (await foyer.regle(foyer.sam, sors(*chili))).json()

    reponse = await foyer.annule(foyer.sam, sortie["resolution_id"])

    assert (reponse.status_code, reponse.json()["restored"]) == (200, 2)
    assert [foyer.etat(portion) for portion in chili] == [("congelateur", "au_frais")] * 2


async def test_une_part_liee_a_hier_soir_se_jette_seulement_confirmee(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    foyer.prevue_hier_soir(foyer.sam, lasagnes)

    sans_reponse = await foyer.jette(foyer.sam, lasagnes)
    pas_mangee = await foyer.regle(foyer.sam, jete(lasagnes, confirme=True))

    assert (sans_reponse["resolved"], sans_reponse["skipped"]) == (0, 1)
    assert (pas_mangee.status_code, pas_mangee.json()["resolved"]) == (200, 1)
    assert foyer.etat(lasagnes) == ("frigo", "jetee")


async def test_des_parts_de_deux_plats_rendent_422_sans_rien_jeter(foyer: Foyer) -> None:
    lasagnes, chili = foyer.a_jeter(), foyer.a_jeter(CHILI)

    reponse = await foyer.regle(foyer.sam, jete(lasagnes, chili))

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert [foyer.etat(lasagnes), foyer.etat(chili)] == [("frigo", "au_frais")] * 2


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
    assert foyer.etat(lasagnes) == ("frigo", "au_frais")


async def test_une_part_jetee_ou_non_rend_partly_done(foyer: Foyer) -> None:
    echue = foyer.a_jeter(CHILI)
    pas_echue = foyer.au_congelateur(du_plat_de=echue)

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
        lambda part: {"kind": "discard", "portion_ids": [part, *(str(uuid4()) for _ in range(50))]},
        lambda part: {"kind": "discard", "portion_ids": [part, part]},
        lambda _: {"kind": "discard", "portion_ids": []},
        lambda part: {"kind": "discard", "portion_ids": [part, "pas-un-uuid"]},
        lambda part: {"kind": "discard", "portion_ids": [part, None]},
        lambda part: {"kind": "eat", "portion_ids": [part]},
        lambda part: {"kind": "discard_thawed", "portion_ids": [part]},
        lambda part: {"portion_ids": [part]},
        lambda _: {"kind": "discard"},
        lambda part: {"kind": "discard", "portion_ids": [part], "confirmed_not_eaten": None},
        lambda part: {"kind": "discard", "portion_ids": [part], "resolved": 1},
    ],
    ids=[
        "51 parts",
        "doublon",
        "aucune part",
        "pas un uuid",
        "part nulle",
        "genre inconnu",
        "ancien genre",
        "sans genre",
        "sans parts",
        "confirmation nulle",
        "champ en trop",
    ],
)
async def test_un_corps_hors_contrat_rend_422_sans_rien_jeter(foyer: Foyer, corps: Corps) -> None:
    lasagnes = foyer.a_jeter()

    reponse = await foyer.regle(foyer.sam, corps(str(lasagnes)))

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert reponse.json()["errors"], "refusé par la route, avant la base"
    assert foyer.etat(lasagnes) == ("frigo", "au_frais")


async def test_sans_cle_d_idempotence_rien_n_est_jete(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()

    reponse = await foyer.regle(foyer.sam, jete(lasagnes), sans_cle=True)

    assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")
    assert foyer.etat(lasagnes) == ("frigo", "au_frais")


async def test_la_meme_cle_rejoue_la_reponse_gardee(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    premiere = await foyer.regle(foyer.sam, jete(lasagnes), cle="jete-1")
    foyer.a(20)

    rejouee = await foyer.regle(foyer.sam, jete(lasagnes), cle="jete-1")

    assert rejouee.status_code == 200
    assert rejouee.json() == premiere.json(), "la réponse gardée, et non une seconde lecture"


async def test_annuler_le_jete_rend_la_part_et_remet_la_chose_en_tete(foyer: Foyer) -> None:
    # Due la veille, la part rendue passe devant le chili, dû aujourd'hui : à échéance égale, l'ordre des
    # plats suivrait leurs identifiants, tirés au hasard.
    lasagnes = foyer.part(LASAGNES, location="frigo", due_on=foyer.jour - timedelta(days=1))
    foyer.a_jeter(CHILI)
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
    assert (morceau["chore"]["kind"], morceau["chore"]["portion_ids"]) == ("discard", [str(lasagnes)])
    assert (morceau["worlds"]["fridge"]["state"], morceau["worlds"]["fridge"]["to_discard"]) == (
        "to_discard",
        2,
    )
    assert foyer.etat(lasagnes) == ("frigo", "au_frais")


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
    assert foyer.etat(lasagnes) == ("frigo", "au_frais")


async def test_apres_30_s_l_annulation_rend_409_avec_l_etat_a_jour(foyer: Foyer) -> None:
    lasagnes = foyer.a_jeter()
    chili = foyer.a_jeter(CHILI)
    jete_ = await foyer.jette(foyer.sam, lasagnes)
    foyer.expire(jete_["resolution_id"])

    reponse = await foyer.annule(foyer.sam, jete_["resolution_id"])

    assert (reponse.status_code, reponse.json()["code"]) == (409, "annulation_trop_tard")
    aujourd_hui = reponse.json()["today"]
    assert aujourd_hui.keys() == CLES_DU_MORCEAU
    assert (aujourd_hui["chore"]["kind"], aujourd_hui["chore"]["portion_ids"]) == ("discard", [str(chili)])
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
