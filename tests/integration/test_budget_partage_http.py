"""C4a : le partage et la validation du Budget, de bout en bout. Sam et Léa ont un foyer ; Eve, un autre."""

import asyncio
from typing import Any

import pytest
from _budget_foyers import appelle
from _budget_http import CHARGES, SEATS, Monde, charge, revenu, si_match

pytestmark = pytest.mark.integration

OPTIONS = "/api/v1/budget/share-options"
PARTAGE = "/api/v1/budget/share"
VALIDATIONS = "/api/v1/budget/plan-validations"
ACCORD = "/api/v1/budget/acceptances"
PLAN = "/api/v1/budget/plan"


async def revenus_poses(monde: Monde, sam: int = 260000, lea: int = 140000) -> None:
    for place, montant in ((await monde.sam.ma_place(), sam), (await monde.sam.sa_place(), lea)):
        reponse = await monde.sam.ecrit(
            "PUT", f"{SEATS}/{place}/income", revenu(montant), **si_match(await monde.sam.brouillon())
        )
        assert reponse.status_code == 200


async def charges_posees(monde: Monde) -> None:
    for libelle, montant in (("Loyer", 90000), ("Électricité", 16240)):
        reponse = await monde.sam.pose(
            charge(label=libelle, code=None, amount={"amount_cents": montant, "currency": "EUR"})
        )
        assert reponse.status_code == 201


async def pret(monde: Monde, regle: str = "income") -> None:
    await revenus_poses(monde)
    await charges_posees(monde)
    reponse = await monde.sam.ecrit("PUT", PARTAGE, {"rule": regle}, **si_match(await monde.sam.brouillon()))
    assert reponse.status_code == 200


async def valide(acteur: Any, version: int | None = None, **corps: Any) -> Any:
    version = version or (await acteur.brouillon())["plan_version"]
    return await acteur.ecrit("POST", VALIDATIONS, {"plan_version": version} | corps)


# ── les options ───────────────────────────────────────────────────────────────────────────────────


async def test_les_options_rendent_les_parts_et_l_effort_calcules_par_le_serveur(monde: Monde) -> None:
    await revenus_poses(monde)
    await charges_posees(monde)
    reponse = await monde.lea.lit(f"{OPTIONS}?custom_bps=6000")
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    corps = reponse.json()
    assert corps["total"] == {"amount_cents": 106240, "currency": "EUR"}
    assert corps["custom_bps"] == 6000
    assert [r["rule"] for r in corps["rules"]] == ["income", "half", "custom"]
    revenus = corps["rules"][0]
    assert [p["share"]["amount_cents"] for p in revenus["parts"]] == [69100, 37200]
    assert revenus["sum"]["amount_cents"] == 106300
    assert [p["effort_percent"] for p in revenus["parts"]] == [27, 27]


async def test_les_options_ne_calculent_autre_que_si_la_part_est_donnee(monde: Monde) -> None:
    await revenus_poses(monde)
    corps = (await monde.sam.lit(OPTIONS)).json()
    assert [r["rule"] for r in corps["rules"]] == ["income", "half"]
    assert corps["custom_bps"] is None


async def test_deux_revenus_a_zero_rendent_selon_les_revenus_indisponible(monde: Monde) -> None:
    await revenus_poses(monde, 0, 0)
    await charges_posees(monde)
    revenus = (await monde.sam.lit(OPTIONS)).json()["rules"][0]
    assert (revenus["available"], revenus["sum"], revenus["parts"]) == (False, None, [])


@pytest.mark.parametrize("bps", ["10001", "-1"])
async def test_une_part_d_autre_hors_des_bornes_est_refusee(monde: Monde, bps: str) -> None:
    reponse = await monde.sam.lit(f"{OPTIONS}?custom_bps={bps}")
    assert (reponse.status_code, reponse.json()["code"]) == (422, "parts_invalides")
    assert (await monde.sam.lit(f"{OPTIONS}?custom_bps=abc")).status_code == 422


async def test_les_options_d_un_autre_foyer_ne_se_melangent_pas(monde: Monde) -> None:
    await revenus_poses(monde)
    await charges_posees(monde)
    chez_eve = (await monde.eve.lit(OPTIONS)).json()
    assert chez_eve["total"]["amount_cents"] == 0
    assert [(r["rule"], len(r["parts"])) for r in chez_eve["rules"]] == [("income", 0), ("half", 1)]


async def test_les_options_sans_foyer(monde: Monde) -> None:
    assert (await monde.orpheline.lit(OPTIONS)).json()["code"] == "aucun_foyer"


# ── choisir la règle ──────────────────────────────────────────────────────────────────────────────


async def test_choisir_la_regle_rend_la_nouvelle_version_et_la_ecrit(monde: Monde) -> None:
    await revenus_poses(monde)
    lu = await monde.sam.brouillon()
    reponse = await monde.sam.ecrit("PUT", PARTAGE, {"rule": "half"}, **si_match(lu))
    assert reponse.status_code == 200
    assert reponse.json()["share_rule"] == "half"
    assert reponse.json()["plan_version"] > lu["plan_version"]
    assert reponse.headers["etag"] == f'"v{reponse.json()["plan_version"]}"'
    relu = await monde.lea.brouillon()
    assert (relu["share_rule"], relu["plan_version"]) == ("half", reponse.json()["plan_version"])


async def test_autre_exige_la_part_de_la_premiere_place(monde: Monde) -> None:
    await revenus_poses(monde)
    sans = await monde.sam.ecrit("PUT", PARTAGE, {"rule": "custom"}, **si_match(await monde.sam.brouillon()))
    assert (sans.status_code, sans.json()["code"]) == (422, "parts_invalides")
    avec = await monde.sam.ecrit(
        "PUT", PARTAGE, {"rule": "custom", "custom_bps": 6000}, **si_match(await monde.sam.brouillon())
    )
    assert avec.status_code == 200


@pytest.mark.parametrize("corps", [{}, {"rule": "autre"}, {"rule": "half", "extra": 1}])
async def test_une_regle_hors_contrat_est_refusee(monde: Monde, corps: dict[str, Any]) -> None:
    reponse = await monde.sam.ecrit("PUT", PARTAGE, corps, **si_match(await monde.sam.brouillon()))
    assert reponse.status_code == 422


async def test_selon_les_revenus_est_refusee_sans_revenu(monde: Monde) -> None:
    await revenus_poses(monde, 0, 0)
    reponse = await monde.sam.ecrit(
        "PUT", PARTAGE, {"rule": "income"}, **si_match(await monde.sam.brouillon())
    )
    assert (reponse.status_code, reponse.json()["code"]) == (422, "regle_indisponible")


async def test_la_regle_exige_la_version_et_rend_le_brouillon_quand_elle_est_perimee(monde: Monde) -> None:
    await revenus_poses(monde)
    assert (await monde.sam.ecrit("PUT", PARTAGE, {"rule": "half"})).status_code == 428
    perime = await monde.lea.brouillon()
    await monde.sam.pose(charge())
    reponse = await monde.lea.ecrit("PUT", PARTAGE, {"rule": "half"}, **si_match(perime))
    assert (reponse.status_code, reponse.json()["code"]) == (409, "plan_perime")
    assert [c["label"] for c in reponse.json()["draft"]["charges"]] == ["Électricité"]
    assert reponse.json()["draft"]["share_rule"] is None


async def test_choisir_la_regle_sans_la_place_de_l_autre(monde: Monde) -> None:
    reponse = await monde.eve.ecrit("PUT", PARTAGE, {"rule": "half"}, **si_match(await monde.eve.brouillon()))
    assert (reponse.status_code, reponse.json()["code"]) == (409, "place_de_l_autre_manquante")


# ── valider ───────────────────────────────────────────────────────────────────────────────────────


async def test_valider_pose_le_budget_puis_rejouer_rend_200(monde: Monde) -> None:
    await pret(monde)
    version = (await monde.sam.brouillon())["plan_version"]
    premiere = await valide(
        monde.sam,
        version,
    )
    assert premiere.status_code == 201
    corps = premiere.json()
    assert (corps["state"], corps["plan_version"]) == ("posed", version)
    assert corps["transfers_from"] > corps["tracking_from"]
    relu = await monde.lea.brouillon()
    assert relu["state"] == "posed"
    assert [(p["is_me"], p["share_accepted"]) for p in relu["places"]] == [(False, True), (True, False)]
    rejeu = await valide(monde.lea, version)
    assert (rejeu.status_code, rejeu.json()) == (200, corps)
    autre = await valide(monde.sam, version + 1)
    assert (autre.status_code, autre.json()["code"]) == (409, "budget_deja_pose")


async def test_deux_appuis_en_meme_temps_n_ont_qu_un_effet(monde: Monde) -> None:
    await pret(monde)
    version = (await monde.sam.brouillon())["plan_version"]
    reponses = await asyncio.gather(valide(monde.sam, version), valide(monde.lea, version))
    assert sorted(r.status_code for r in reponses) == [200, 201]


async def test_la_validation_exige_une_cle_d_idempotence(monde: Monde) -> None:
    await pret(monde)
    reponse = await monde.sam.client.post(VALIDATIONS, json={"plan_version": 1}, headers=monde.sam.entetes())
    assert reponse.status_code == 400


async def test_un_budget_incomplet_dit_ce_qui_manque(monde: Monde) -> None:
    reponse = await valide(monde.sam)
    assert (reponse.status_code, reponse.json()["code"]) == (422, "budget_incomplet")
    assert reponse.json()["reasons"] == ["revenu_manquant", "aucune_charge_a_deux", "regle_manquante"]
    assert (await monde.sam.brouillon())["state"] == "drafting"


async def test_un_brouillon_repris_de_l_ancien_budget_attend_ses_echeances(monde: Monde) -> None:
    admin = monde.fabrique.admin
    ligne = admin.execute(
        "select household_id from public.user_profile where id = %s", (monde.sam.id,)
    ).fetchone()
    assert ligne is not None
    for personne, cents in ((monde.sam.id, 260000), (monde.lea.id, 140000)):
        admin.execute(
            "insert into public.revenu (household_id, user_profile_id, net_mensuel_cents, valid_from)"
            " values (%s, %s, %s, '2026-01-01')",
            (ligne[0], personne, cents),
        )
    admin.execute(
        "insert into public.regle_partage (household_id, cle, valid_from)"
        " values (%s, 'prorata', '2026-01-01')",
        (ligne[0],),
    )
    for libelle, periodicite in (("Loyer", "mensuel"), ("Eau", "trimestriel")):
        admin.execute(
            "with c as (insert into public.charge"
            " (household_id, libelle, montant_cents, periodicite, categorie, debut)"
            " values (%s, %s, 9000, %s, 'maison', current_date) returning id)"
            " insert into public.charge_participant (charge_id, user_profile_id, household_id)"
            " select c.id, p.id, %s from c, (values (%s::uuid), (%s::uuid)) as p (id)",
            (ligne[0], libelle, periodicite, ligne[0], monde.sam.id, monde.lea.id),
        )
    assert appelle(monde.sam.id, "select public.budget_reprend_l_ancien()")["status"] == "ok"

    reponse = await valide(monde.sam)
    assert (reponse.status_code, reponse.json()["code"]) == (422, "budget_incomplet")
    assert reponse.json()["reasons"] == ["echeance_manquante"]
    eau = next(c for c in (await monde.sam.brouillon())["charges"] if c["label"] == "Eau")
    assert (eau["period"], eau["due_month"]) == ("quarter", None)

    datee = await monde.sam.ecrit("PATCH", f"{CHARGES}/{eau['id']}", {"due_month": 4}, **{"If-Match": '"v1"'})
    assert (datee.status_code, datee.json()["due_month"]) == (200, 4)
    assert (await valide(monde.sam)).status_code == 201


async def test_une_version_perimee_rend_le_brouillon_et_ne_pose_rien(monde: Monde) -> None:
    await pret(monde)
    perime = (await monde.lea.brouillon())["plan_version"]
    await monde.sam.pose(charge(code="internet", label="Internet"))
    reponse = await valide(monde.lea, perime)
    assert (reponse.status_code, reponse.json()["code"]) == (409, "plan_perime")
    assert len(reponse.json()["draft"]["charges"]) == 3
    assert (await monde.sam.brouillon())["state"] == "drafting"


async def test_apres_la_pose_une_charge_a_deux_est_une_proposition_et_non_un_changement_du_budget(
    monde: Monde,
) -> None:
    await pret(monde)
    assert (await valide(monde.sam)).status_code == 201
    reponse = await monde.sam.pose(charge(code="internet", label="Internet"))
    assert reponse.status_code == 201
    ligne = monde.fabrique.admin.execute(
        "select count(*) from public.budget_proposal where state = 'open'"
        " and household_id = (select household_id from public.user_profile where id = %s)",
        (monde.sam.id,),
    ).fetchone()
    assert ligne == (1,)


async def test_un_foyer_dont_l_autre_n_est_pas_nomme_ne_pose_pas_son_budget(monde: Monde) -> None:
    place = await monde.eve.ma_place()
    await monde.eve.ecrit(
        "PUT", f"{SEATS}/{place}/income", revenu(180000), **si_match(await monde.eve.brouillon())
    )
    assert (await monde.eve.pose(charge())).status_code == 201
    reponse = await valide(monde.eve)
    assert (reponse.status_code, reponse.json()["code"]) == (422, "budget_incomplet")
    assert reponse.json()["reasons"] == ["place_de_l_autre_manquante"]
    assert (await monde.sam.brouillon())["state"] == "drafting"


@pytest.mark.parametrize("bornes", [{"plan_version": 2**31}, {"plan_version": 0}])
async def test_une_version_hors_des_bornes_du_contrat_est_refusee_avant_la_base(
    monde: Monde, bornes: dict[str, int]
) -> None:
    reponse = await monde.sam.ecrit("POST", VALIDATIONS, bornes)
    assert reponse.status_code == 422


async def test_une_part_d_autre_hors_des_entiers_de_la_base_est_refusee_avant_elle(monde: Monde) -> None:
    assert (await monde.sam.lit(f"{OPTIONS}?custom_bps=99999999999")).status_code == 422
    corps = {"rule": "custom", "custom_bps": 99999999999}
    reponse = await monde.sam.ecrit("PUT", PARTAGE, corps, **si_match(await monde.sam.brouillon()))
    assert reponse.status_code == 422


async def test_la_validation_sans_foyer(monde: Monde) -> None:
    reponse = await monde.orpheline.ecrit("POST", VALIDATIONS, {"plan_version": 1})
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_de_la_pose_au_d_accord_de_lea_le_debut_des_virements_suit(monde: Monde) -> None:
    await pret(monde)
    pose = (await valide(monde.sam)).json()
    accord = await monde.lea.ecrit("POST", ACCORD, {"plan_version": pose["plan_version"]})
    assert accord.status_code == 201
    assert accord.json()["transfers_from"] == pose["transfers_from"]
    places = (await monde.sam.brouillon())["places"]
    assert [p["share_accepted"] and p["income_confirmed"] for p in places] == [True, True]


async def test_un_budget_en_pause_ne_se_valide_pas(monde: Monde) -> None:
    await pret(monde)
    version = (await valide(monde.sam)).json()["plan_version"]
    monde.fabrique.admin.execute(
        "update public.budget_plan set state = 'paused'"
        " where household_id = (select household_id from public.user_profile where id = %s)",
        (monde.sam.id,),
    )
    pause = await valide(monde.lea, version)
    assert (pause.status_code, pause.json()["code"]) == (409, "plan_en_pause")


async def test_un_troisieme_membre_ne_fait_pas_relier_les_places_a_chaque_requete(
    monde: Monde, monkeypatch: pytest.MonkeyPatch
) -> None:
    from popote_api.api import budget_mise_en_place as module

    await monde.sam.brouillon()
    foyer = monde.fabrique.admin.execute(
        "select household_id from public.user_profile where id = %s", (monde.sam.id,)
    ).fetchone()
    assert foyer is not None
    monde.fabrique.personne(foyer[0])
    appels: list[str] = []
    appelee = module._appelle

    async def compte(personne: Any, requete: Any, parametres: tuple[Any, ...] = ()) -> dict[str, Any]:
        appels.append(str(requete))
        return await appelee(personne, requete, parametres)

    monkeypatch.setattr(module, "_appelle", compte)
    for _ in range(3):
        assert (await monde.sam.lit(OPTIONS)).status_code == 200
    assert [a for a in appels if "budget_lie_mon_siege" in a] == []


async def test_une_version_d_accord_hors_des_entiers_de_la_base_est_perimee_et_non_une_erreur(
    monde: Monde,
) -> None:
    await pret(monde)
    assert (await valide(monde.sam)).status_code == 201
    reponse = await monde.lea.ecrit("POST", ACCORD, {"plan_version": 99999999999})
    assert (reponse.status_code, reponse.json()["code"]) == (409, "plan_perime")
