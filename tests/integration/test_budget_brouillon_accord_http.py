"""C3b : le brouillon qu'on reprend, la version du récapitulatif et le « D'accord » de l'autre.

Sam et Léa partagent un foyer. Le budget se pose par la vraie validation ; deux tests forcent un plan que la
validation refuserait, pour éprouver le filet de l'accord.
"""

import asyncio
from typing import Any
from uuid import uuid4

import httpx
import pytest
from _budget_http import CHARGES, SEATS, Acteur, Monde, charge, revenu, si_match
from _client import cookie

from popote_api.schemas.budget_mise_en_place import ProblemePlanPerime
from popote_api.schemas.budget_partage import ProblemeBudgetIncomplet

pytestmark = pytest.mark.integration

PLAN = "/api/v1/budget/plan"
ACCORD = "/api/v1/budget/acceptances"
PARTAGE = "/api/v1/budget/share"
VALIDATIONS = "/api/v1/budget/plan-validations"


async def revenus_poses(monde: Monde) -> None:
    """Les deux revenus, dits par Sam (auteur du plan) : celui de Léa n'est pas encore confirmé."""
    for place, montant in ((await monde.sam.ma_place(), 260000), (await monde.sam.sa_place(), 140000)):
        reponse = await monde.sam.ecrit(
            "PUT", f"{SEATS}/{place}/income", revenu(montant), **si_match(await monde.sam.brouillon())
        )
        assert reponse.status_code == 200


async def pose_le_budget(monde: Monde, regle: str = "half", par: Acteur | None = None) -> None:
    """Complète le brouillon (une charge à deux, la règle) puis le valide comme `par` (Sam par défaut)."""
    acteur = par or monde.sam
    brouillon = await acteur.brouillon()
    if not brouillon["charges"]:
        assert (await acteur.pose(charge())).status_code == 201
        brouillon = await acteur.brouillon()
    if len(brouillon["places"]) == 1:
        place = await acteur.ecrit("POST", SEATS, {"id": str(uuid4()), "display_name": "Zoé"})
        assert place.status_code == 201
        brouillon = await acteur.brouillon()
        autre = next(p["id"] for p in brouillon["places"] if not p["is_me"])
        revenu_de_l_autre = await acteur.ecrit(
            "PUT", f"{SEATS}/{autre}/income", revenu(150000), **si_match(brouillon)
        )
        assert revenu_de_l_autre.status_code == 200
        brouillon = await acteur.brouillon()
    if len(brouillon["places"]) == 2:
        reponse = await acteur.ecrit("PUT", PARTAGE, {"rule": regle}, **si_match(brouillon))
        assert reponse.status_code == 200
        brouillon = await acteur.brouillon()
    validation = await acteur.ecrit("POST", VALIDATIONS, {"plan_version": brouillon["plan_version"]})
    assert validation.status_code == 201, validation.text


def force_un_plan_pose(monde: Monde, regle: str | None, par: Acteur | None = None) -> None:
    """Un plan que la validation refuserait (sans règle, sans revenu) : pour le filet de l'accord."""
    foyer = monde.fabrique.admin.execute(
        "select household_id from public.user_profile where id = %s", ((par or monde.sam).id,)
    ).fetchone()
    assert foyer is not None
    monde.fabrique.admin.execute(
        "update public.budget_plan set state = 'posed', posed_at = now(), share_rule = %s"
        " where household_id = %s",
        (regle, foyer[0]),
    )


async def accepte(acteur: Acteur, version: int, cle: str | None = None) -> httpx.Response:
    return await acteur.ecrit("POST", ACCORD, {"plan_version": version}, cle=cle)


# ── Le brouillon se reprend ──────────────────────────────────────────────────────────────────────


async def test_l_etape_et_le_theme_se_reprennent_sur_un_autre_appareil(monde: Monde) -> None:
    await monde.sam.pose(charge())  # la version du plan n'est plus 1
    lu = await monde.sam.brouillon()
    assert lu["plan_version"] > 1
    reponse = await monde.sam.ecrit("PATCH", PLAN, {"step": "charges", "theme": 3}, **si_match(lu))
    assert reponse.status_code == 200
    assert reponse.json() == {"plan_version": lu["plan_version"], "step": "charges", "theme": 3}
    assert reponse.headers["etag"] == f'"v{lu["plan_version"]}"'
    autre_appareil = Acteur(monde.sam.id, monde.sam.client, cookie(monde.fabrique.session(monde.sam.id)))
    reprise = await autre_appareil.brouillon()
    assert (reprise["state"], reprise["step"], reprise["theme"]) == ("drafting", "charges", 3)


async def test_un_patch_ne_change_que_ce_qu_il_dit_et_null_efface(monde: Monde) -> None:
    await monde.sam.ecrit(
        "PATCH", PLAN, {"step": "incomes", "theme": 2}, **si_match(await monde.sam.brouillon())
    )
    seulement_le_theme = await monde.sam.ecrit(
        "PATCH", PLAN, {"theme": 5}, **si_match(await monde.sam.brouillon())
    )
    assert (seulement_le_theme.json()["step"], seulement_le_theme.json()["theme"]) == ("incomes", 5)
    efface = await monde.sam.ecrit("PATCH", PLAN, {"theme": None}, **si_match(await monde.sam.brouillon()))
    assert (efface.json()["step"], efface.json()["theme"]) == ("incomes", None)


@pytest.mark.parametrize("corps", [{"step": "ailleurs"}, {"theme": 8}, {"theme": 0}, {"autre": 1}])
async def test_une_etape_ou_un_theme_hors_contrat_est_refuse(monde: Monde, corps: dict[str, Any]) -> None:
    reponse = await monde.sam.ecrit("PATCH", PLAN, corps, **si_match(await monde.sam.brouillon()))
    assert reponse.status_code == 422


async def test_une_ecriture_du_brouillon_exige_sa_version(monde: Monde) -> None:
    assert (await monde.sam.ecrit("PATCH", PLAN, {"step": "charges"})).status_code == 428
    assert (await monde.sam.ecrit("PATCH", PLAN, {"step": "charges"}, **{"If-Match": "*"})).status_code == 428


async def test_lea_vient_de_changer_le_budget_l_ecran_perime_recoit_le_brouillon_a_jour(
    monde: Monde,
) -> None:
    """Critère 24 : « Internet » dit en même temps par deux sessions : une charge, l'écran périmé le sait."""
    internet = {"label": "Internet", "code": "internet", "amount": {"amount_cents": 3000, "currency": "EUR"}}
    sam_lit, lea_lit = await monde.sam.brouillon(), await monde.lea.brouillon()
    reponses = await asyncio.gather(monde.sam.pose(charge(**internet)), monde.lea.pose(charge(**internet)))
    assert sorted(r.json()["outcome"] for r in reponses) == ["already_exists", "created"]
    for acteur, lu in ((monde.sam, sam_lit), (monde.lea, lea_lit)):
        perime = await acteur.ecrit("PATCH", PLAN, {"step": "share"}, **si_match(lu))
        assert perime.status_code == 409
        assert perime.json()["code"] == "plan_perime"
        assert [c["label"] for c in perime.json()["draft"]["charges"]] == ["Internet"]
        assert perime.json()["draft"]["step"] is None  # rien n'a été écrit par l'écran périmé
    relu = await monde.lea.brouillon()
    suite = await monde.lea.ecrit("PATCH", PLAN, {"step": "share"}, **si_match(relu))
    assert suite.status_code == 200
    assert len((await monde.sam.lit(CHARGES)).json()["items"]) == 1


async def test_l_etape_de_la_banque_se_dit_apres_la_pose_mais_pas_en_pause(monde: Monde) -> None:
    await revenus_poses(monde)
    await pose_le_budget(monde)
    reponse = await monde.sam.ecrit("PATCH", PLAN, {"step": "bank"}, **si_match(await monde.sam.brouillon()))
    assert reponse.status_code == 200
    assert (await monde.lea.brouillon())["step"] == "bank"
    monde.fabrique.admin.execute(
        "update public.budget_plan set state = 'paused'"
        " where household_id = (select household_id from public.user_profile where id = %s)",
        (monde.sam.id,),
    )
    en_pause = await monde.sam.ecrit(
        "PATCH", PLAN, {"step": "share"}, **si_match(await monde.sam.brouillon())
    )
    assert (en_pause.status_code, en_pause.json()["code"]) == (409, "plan_non_modifiable")


# ── Le « D'accord » de l'autre ───────────────────────────────────────────────────────────────────


async def test_sans_budget_pose_il_n_y_a_rien_a_accepter(monde: Monde) -> None:
    lu = await monde.lea.brouillon()
    reponse = await accepte(monde.lea, lu["plan_version"])
    assert reponse.status_code == 409
    assert ProblemePlanPerime.model_validate(reponse.json()).code == "plan_non_pose"


async def test_un_corps_faux_a_la_validation_rend_le_422_du_contrat(monde: Monde) -> None:
    reponse = await monde.sam.ecrit("POST", VALIDATIONS, {"plan_version": "deux"})
    assert reponse.status_code == 422
    assert ProblemeBudgetIncomplet.model_validate(reponse.json()).code == "donnees_invalides"


async def test_lea_dit_d_accord_une_fois_et_rejouer_ne_change_rien(monde: Monde) -> None:
    await revenus_poses(monde)
    await pose_le_budget(monde)
    version = (await monde.lea.brouillon())["plan_version"]
    premiere = await accepte(monde.lea, version, cle="d-accord")
    assert premiere.status_code == 201
    assert premiere.json()["already_accepted"] is False
    assert premiere.json()["transfers_from"] is not None  # Sam a accepté en posant le budget
    places = {p["is_me"]: p for p in (await monde.lea.brouillon())["places"]}
    assert places[True]["income_confirmed"] is True
    assert places[True]["share_accepted"] is True
    assert places[False]["share_accepted"] is True  # Sam, qui a posé le budget
    double_appui = await accepte(monde.lea, version, cle="d-accord")
    assert (double_appui.status_code, double_appui.json()) == (201, premiere.json())
    rejouee = await accepte(monde.lea, version)
    assert rejouee.status_code == 200
    assert rejouee.json()["already_accepted"] is True


async def test_quand_les_deux_ont_dit_d_accord_les_virements_commencent_le_mois_suivant(monde: Monde) -> None:
    await revenus_poses(monde)
    await pose_le_budget(monde)
    version = (await monde.lea.brouillon())["plan_version"]
    seconde = await accepte(monde.lea, version)
    assert seconde.status_code == 201
    suivant = monde.fabrique.admin.execute(
        "select (date_trunc('month', public.maintenant() at time zone 'Europe/Paris')"
        " + interval '1 month')::date"
    ).fetchone()
    assert suivant is not None
    assert seconde.json()["transfers_from"] == suivant[0].isoformat()


async def test_deux_appuis_en_meme_temps_n_ont_qu_un_effet(monde: Monde) -> None:
    await revenus_poses(monde)
    await pose_le_budget(monde)
    version = (await monde.lea.brouillon())["plan_version"]
    reponses = await asyncio.gather(accepte(monde.lea, version), accepte(monde.lea, version))
    assert sorted(r.status_code for r in reponses) == [200, 201]


async def test_les_deux_accords_en_meme_temps_donnent_un_seul_debut(monde: Monde) -> None:
    await revenus_poses(monde)
    await pose_le_budget(monde)
    version = (await monde.lea.brouillon())["plan_version"]
    reponses = await asyncio.gather(accepte(monde.lea, version), accepte(monde.sam, version))
    assert sorted(r.status_code for r in reponses) == [200, 201]
    debuts = {r.json()["transfers_from"] for r in reponses} - {None}
    assert len(debuts) == 1
    accords = [p["share_accepted"] for p in (await monde.sam.brouillon())["places"]]
    assert accords == [True, True]


async def test_un_recapitulatif_perime_ne_s_accepte_pas(monde: Monde) -> None:
    await monde.sam.brouillon()  # Sam ouvre le budget le premier : il en est l'auteur
    perime = (await monde.lea.brouillon())["plan_version"]
    await revenus_poses(monde)  # chaque revenu dit fait avancer la version du plan
    await pose_le_budget(monde)
    refus = await accepte(monde.lea, perime)
    assert refus.status_code == 409
    assert refus.json()["code"] == "plan_perime"
    assert refus.json()["draft"]["plan_version"] > perime
    places = {p["is_me"]: p for p in (await monde.lea.brouillon())["places"]}
    assert places[True]["share_accepted"] is False


async def test_un_budget_sans_regle_de_partage_n_est_pas_complet(monde: Monde) -> None:
    await revenus_poses(monde)
    force_un_plan_pose(monde, None)
    reponse = await accepte(monde.lea, (await monde.lea.brouillon())["plan_version"])
    assert reponse.status_code == 422
    assert reponse.json()["code"] == "budget_incomplet"


async def test_un_budget_sans_revenu_n_est_pas_complet(monde: Monde) -> None:
    await monde.sam.brouillon()
    sam = await monde.sam.ma_place()
    await monde.sam.ecrit(
        "PUT", f"{SEATS}/{sam}/income", revenu(260000), **si_match(await monde.sam.brouillon())
    )
    force_un_plan_pose(monde, "half")  # le revenu de Léa manque
    reponse = await accepte(monde.lea, (await monde.lea.brouillon())["plan_version"])
    assert reponse.status_code == 422
    assert reponse.json()["code"] == "budget_incomplet"


async def test_l_accord_d_un_autre_foyer_n_atteint_pas_le_mien(monde: Monde) -> None:
    await revenus_poses(monde)
    await pose_le_budget(monde)
    chez_eve = await monde.eve.brouillon()
    eve = await monde.eve.ma_place()
    await monde.eve.ecrit("PUT", f"{SEATS}/{eve}/income", revenu(180000), **si_match(chez_eve))
    await pose_le_budget(monde, par=monde.eve)
    reponse = await accepte(monde.eve, (await monde.eve.brouillon())["plan_version"])
    assert reponse.status_code == 200  # Eve a posé son budget : elle est déjà d'accord
    assert [p["share_accepted"] for p in (await monde.sam.brouillon())["places"]] == [True, False]
    assert [p["share_accepted"] for p in (await monde.eve.brouillon())["places"]] == [True, False]


async def test_l_accord_exige_un_numero_de_version_valide(monde: Monde) -> None:
    for corps in ({}, {"plan_version": 0}, {"plan_version": 1, "autre": 1}):
        reponse = await monde.lea.ecrit("POST", ACCORD, corps)
        assert reponse.status_code == 422, corps
    assert (await monde.orpheline.ecrit("POST", ACCORD, {"plan_version": 1})).json()["code"] == "aucun_foyer"
