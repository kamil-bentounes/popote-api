"""C4d : les propositions de changement du budget posé. Sam et Léa ont un foyer ; Eve, un autre."""

from typing import Any

import pytest
from _budget_http import CHARGES, SEATS, Acteur, Monde, charge, revenu, si_match

pytestmark = pytest.mark.integration

COURANTE = "/api/v1/budget/proposals/current"
VALIDATIONS = "/api/v1/budget/plan-validations"
PARTAGE = "/api/v1/budget/share"
ACCORD = "/api/v1/budget/acceptances"
ETAT = "/api/v1/me/budget"


async def budget_pose_par_sam(monde: Monde) -> int:
    """Sam 2 600 €, Léa 1 400 €, Loyer 900 € et Électricité 162,40 € : posé par Sam, pas encore accepté."""
    for place, montant in ((await monde.sam.ma_place(), 260000), (await monde.sam.sa_place(), 140000)):
        reponse = await monde.sam.ecrit(
            "PUT", f"{SEATS}/{place}/income", revenu(montant), **si_match(await monde.sam.brouillon())
        )
        assert reponse.status_code == 200
    for libelle, montant in (("Loyer", 90000), ("Électricité", 16240)):
        corps = charge(label=libelle, code=None, amount={"amount_cents": montant, "currency": "EUR"})
        assert (await monde.sam.pose(corps)).status_code == 201
    assert (
        await monde.sam.ecrit("PUT", PARTAGE, {"rule": "income"}, **si_match(await monde.sam.brouillon()))
    ).status_code == 200
    version = (await monde.sam.brouillon())["plan_version"]
    assert (await monde.sam.ecrit("POST", VALIDATIONS, {"plan_version": version})).status_code == 201
    return int(version)


async def budget_pose_et_accepte(monde: Monde) -> None:
    version = await budget_pose_par_sam(monde)
    assert (await monde.lea.ecrit("POST", ACCORD, {"plan_version": version})).status_code == 201


async def lea_passe_a_zero(monde: Monde) -> Any:
    place = await monde.lea.ma_place()
    reponse = await monde.lea.ecrit(
        "PUT", f"{SEATS}/{place}/income", revenu(0), **si_match(await monde.lea.brouillon())
    )
    assert reponse.status_code == 200
    return (await monde.sam.lit(COURANTE)).json()["proposal"]


async def test_lea_declare_zero_euro_sam_voit_la_proposition_et_les_nouveaux_virements(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    proposition = await lea_passe_a_zero(monde)
    assert (proposition["kind"], proposition["state"], proposition["i_am_author"]) == ("plan", "open", False)
    assert proposition["author_name"] is not None
    assert [t["amount"]["amount_cents"] for t in proposition["current_transfers"]] == [69100, 37200]
    assert [t["amount"]["amount_cents"] for t in proposition["new_transfers"]] == [106300, 0]
    assert proposition["new_shortfalls"] == []
    assert proposition["changes"][0]["type"] == "income"
    assert (await monde.lea.lit(COURANTE)).json()["proposal"]["i_am_author"] is True


async def test_sam_accepte_puis_la_reponse_rejouee_rend_200(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    proposition = await lea_passe_a_zero(monde)
    chemin = f"/api/v1/budget/proposals/{proposition['id']}/answers"
    premiere = await monde.sam.ecrit("POST", chemin, {"answer": "accept"})
    assert (premiere.status_code, premiere.json()) == (201, {"state": "accepted"})
    rejeu = await monde.sam.ecrit("POST", chemin, {"answer": "accept"})
    assert (rejeu.status_code, rejeu.json()) == (200, {"state": "accepted"})
    contraire = await monde.sam.ecrit("POST", chemin, {"answer": "refuse"})
    assert (contraire.status_code, contraire.json()["code"]) == (409, "proposition_close")
    courante = (await monde.lea.lit(COURANTE)).json()
    assert courante["proposal"] is None
    assert courante["last_answered"]["state"] == "accepted"


async def test_sam_refuse_lea_lit_la_reponse_et_son_revenu_est_revenu(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    proposition = await lea_passe_a_zero(monde)
    reponse = await monde.sam.ecrit(
        "POST", f"/api/v1/budget/proposals/{proposition['id']}/answers", {"answer": "refuse"}
    )
    assert reponse.json() == {"state": "refused"}
    derniere = (await monde.lea.lit(COURANTE)).json()["last_answered"]
    assert (derniere["state"], derniere["i_am_author"]) == ("refused", True)
    lea = next(p for p in (await monde.lea.brouillon())["places"] if p["is_me"])
    assert lea["income"]["amount_cents"] == 140000


async def test_l_auteur_ne_repond_pas_mais_la_retire(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    proposition = await lea_passe_a_zero(monde)
    base = f"/api/v1/budget/proposals/{proposition['id']}"
    propre = await monde.lea.ecrit("POST", f"{base}/answers", {"answer": "accept"})
    assert (propre.status_code, propre.json()["code"]) == (403, "auteur_ne_repond_pas")
    pas_l_auteur = await monde.sam.ecrit("POST", f"{base}/withdrawals")
    assert (pas_l_auteur.status_code, pas_l_auteur.json()["code"]) == (403, "seul_l_auteur_retire")
    retiree = await monde.lea.ecrit("POST", f"{base}/withdrawals")
    assert (retiree.status_code, retiree.json()) == (201, {"state": "withdrawn"})
    assert (await monde.lea.ecrit("POST", f"{base}/withdrawals")).status_code == 200


async def test_un_autre_changement_pendant_qu_elle_est_ouverte_est_refuse(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    await lea_passe_a_zero(monde)
    reponse = await monde.sam.pose(charge(code="internet", label="Internet"))
    assert (reponse.status_code, reponse.json()["code"]) == (409, "proposition_en_cours")
    d_accord = await monde.lea.ecrit("POST", ACCORD, {"plan_version": 1})
    assert d_accord.status_code == 200


async def test_une_charge_a_deux_qui_passe_a_une_place_ouvre_la_proposition_de_son_retrait(
    monde: Monde,
) -> None:
    await budget_pose_et_accepte(monde)
    electricite = next(c for c in (await monde.lea.brouillon())["charges"] if c["label"] == "Électricité")
    a_lea = charge(
        scope="seat", owner_seat_id=str(await monde.lea.ma_place()), label="Électricité", code=None
    )
    reponse = await monde.lea.ecrit(
        "POST", f"{CHARGES}/{electricite['id']}/moves", a_lea, **{"If-Match": f'"v{electricite["version"]}"'}
    )
    assert reponse.status_code == 201
    assert (reponse.json()["auto_accepted"], reponse.json()["proposal_id"] is not None) == (False, True)
    proposition = (await monde.sam.lit(COURANTE)).json()["proposal"]
    assert proposition["id"] == reponse.json()["proposal_id"]
    assert [c["type"] for c in proposition["changes"]] == ["charge_removed"]


async def test_deux_charges_a_deux_qui_s_echangent_sur_un_budget_pose_sont_refusees_d_un_bloc(
    monde: Monde,
) -> None:
    # La neuve ouvre la proposition, le retrait de l'ancienne en ferait une seconde : rien ne change.
    await budget_pose_et_accepte(monde)
    loyer = next(c for c in (await monde.lea.brouillon())["charges"] if c["label"] == "Loyer")
    credit = charge(label="Crédit", code=None, amount={"amount_cents": 90000, "currency": "EUR"})
    reponse = await monde.lea.ecrit(
        "POST", f"{CHARGES}/{loyer['id']}/moves", credit, **{"If-Match": f'"v{loyer["version"]}"'}
    )
    assert (reponse.status_code, reponse.json()["code"]) == (409, "proposition_en_cours")
    assert (await monde.sam.lit(COURANTE)).json()["proposal"] is None
    assert [c["label"] for c in (await monde.sam.brouillon())["charges"]] == ["Loyer", "Électricité"]


async def test_une_proposition_est_inconnue_d_un_autre_foyer(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    proposition = await lea_passe_a_zero(monde)
    base = f"/api/v1/budget/proposals/{proposition['id']}"
    for chemin, corps in ((f"{base}/answers", {"answer": "refuse"}), (f"{base}/withdrawals", None)):
        reponse = await monde.eve.ecrit("POST", chemin, corps)
        assert (reponse.status_code, reponse.json()["code"]) == (404, "proposition_introuvable")
    assert (await monde.eve.lit(COURANTE)).json() == {"proposal": None, "last_answered": None}


async def test_une_reponse_hors_contrat_est_refusee(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    proposition = await lea_passe_a_zero(monde)
    for corps in ({}, {"answer": "peut-être"}, {"answer": "accept", "extra": 1}):
        reponse = await monde.sam.ecrit(
            "POST", f"/api/v1/budget/proposals/{proposition['id']}/answers", corps
        )
        assert reponse.status_code == 422


async def test_la_proposition_courante_sans_foyer(monde: Monde) -> None:
    assert (await monde.orpheline.lit(COURANTE)).json()["code"] == "aucun_foyer"


async def bulle(qui: Acteur) -> dict[str, Any]:
    reponse = await qui.lit(ETAT)
    assert reponse.status_code == 200
    return dict(reponse.json()["bubble"])


async def test_lea_lit_le_non_de_sam_dans_sa_bulle_jusqu_a_l_avoir_vu(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    proposition = await lea_passe_a_zero(monde)
    base = f"/api/v1/budget/proposals/{proposition['id']}"
    assert (await monde.sam.ecrit("POST", f"{base}/answers", {"answer": "refuse"})).status_code == 201

    refus = await bulle(monde.lea)
    assert (refus["situation"], refus["proposal_id"]) == ("proposal_refused", proposition["id"])
    assert (await bulle(monde.sam))["situation"] != "proposal_refused"

    pas_l_auteur = await monde.sam.ecrit("POST", f"{base}/acknowledgements")
    assert (pas_l_auteur.status_code, pas_l_auteur.json()["code"]) == (403, "seul_l_auteur_lit_le_refus")
    ailleurs = await monde.eve.ecrit("POST", f"{base}/acknowledgements")
    assert (ailleurs.status_code, ailleurs.json()["code"]) == (404, "proposition_introuvable")
    vu = await monde.lea.ecrit("POST", f"{base}/acknowledgements")
    assert (vu.status_code, vu.json()) == (201, {"state": "refused"})
    assert (await monde.lea.ecrit("POST", f"{base}/acknowledgements")).status_code == 200
    assert (await bulle(monde.lea))["situation"] != "proposal_refused"


async def test_la_derniere_reponse_dit_quand_son_auteur_a_lu_le_refus(monde: Monde) -> None:
    # Les réglages redisent le « non » tant qu'il n'est pas lu, pas au-delà : la proposition dit s'il l'est.
    await budget_pose_et_accepte(monde)
    proposition = await lea_passe_a_zero(monde)
    base = f"/api/v1/budget/proposals/{proposition['id']}"
    assert proposition["answer_seen_at"] is None
    assert (await monde.sam.ecrit("POST", f"{base}/answers", {"answer": "refuse"})).status_code == 201
    assert (await monde.lea.lit(COURANTE)).json()["last_answered"]["answer_seen_at"] is None

    assert (await monde.lea.ecrit("POST", f"{base}/acknowledgements")).status_code == 201
    vu_par_lea = (await monde.lea.lit(COURANTE)).json()["last_answered"]["answer_seen_at"]
    assert vu_par_lea is not None
    assert (await monde.sam.lit(COURANTE)).json()["last_answered"]["answer_seen_at"] == vu_par_lea


async def test_lea_lit_le_non_de_sam_avant_sa_part_qu_elle_n_a_pas_encore_confirmee(monde: Monde) -> None:
    # Le « non » se lit une fois, puis la part à confirmer revient : passée avant, elle le cachait.
    await budget_pose_par_sam(monde)
    assert (await bulle(monde.lea))["situation"] == "share_to_confirm"
    proposition = await lea_passe_a_zero(monde)
    base = f"/api/v1/budget/proposals/{proposition['id']}"
    assert (await monde.sam.ecrit("POST", f"{base}/answers", {"answer": "refuse"})).status_code == 201

    refus = await bulle(monde.lea)
    assert (refus["situation"], refus["proposal_id"]) == ("proposal_refused", proposition["id"])
    assert (await monde.lea.ecrit("POST", f"{base}/acknowledgements")).status_code == 201
    assert (await bulle(monde.lea))["situation"] == "share_to_confirm"


async def test_le_changement_de_sam_se_lit_avant_la_part_que_lea_n_a_pas_confirmee(monde: Monde) -> None:
    # Son « D'accord » seul est refusé tant que la proposition est ouverte : la bulle et la tuile la montrent
    # donc, puisque l'accepter vaut « D'accord » (§ 12.1), plutôt que la part à confirmer.
    await budget_pose_par_sam(monde)
    partage = await monde.sam.ecrit("PUT", PARTAGE, {"rule": "half"}, **si_match(await monde.sam.brouillon()))
    assert partage.status_code == 200
    proposition = (await monde.lea.lit(COURANTE)).json()["proposal"]

    etat = (await monde.lea.lit(ETAT)).json()
    assert etat["bubble"]["situation"] == "plan_change_to_answer"
    assert etat["tile"] == {"state": "share_to_confirm", "reason": "change"}
    reponse = await monde.lea.ecrit(
        "POST", f"/api/v1/budget/proposals/{proposition['id']}/answers", {"answer": "accept"}
    )
    assert reponse.status_code == 201
    assert (await bulle(monde.lea))["situation"] not in {"share_to_confirm", "plan_change_to_answer"}


async def test_le_refus_se_tait_des_qu_une_autre_proposition_suit(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    refusee = await lea_passe_a_zero(monde)
    await monde.sam.ecrit("POST", f"/api/v1/budget/proposals/{refusee['id']}/answers", {"answer": "refuse"})

    suivante = await lea_passe_a_zero(monde)
    assert (await bulle(monde.lea))["situation"] != "proposal_refused"
    await monde.lea.ecrit("POST", f"/api/v1/budget/proposals/{suivante['id']}/withdrawals")
    assert (await bulle(monde.lea))["situation"] != "proposal_refused"


async def test_seul_un_refus_se_dit_vu(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    acceptee = await lea_passe_a_zero(monde)
    await monde.sam.ecrit("POST", f"/api/v1/budget/proposals/{acceptee['id']}/answers", {"answer": "accept"})

    reponse = await monde.lea.ecrit("POST", f"/api/v1/budget/proposals/{acceptee['id']}/acknowledgements")

    assert (reponse.status_code, reponse.json()["code"]) == (409, "proposition_pas_refusee")
