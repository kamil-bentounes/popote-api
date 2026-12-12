"""Les gestes sur une avance par l'API : « C'est ça », annuler, se faire rembourser, la répéter (B9)."""

import re
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _budget_foyers import appelle
from _budget_http import Acteur, Monde
from psycopg.types.json import Jsonb
from test_budget_etat_http import budget_pose_et_accepte

pytestmark = pytest.mark.integration

ADVANCES = "/api/v1/budget/advances"
ETAT = "/api/v1/me/budget"
OPERATIONS = "/api/v1/budget/operations"
NOTE = "select public.budget_note_une_avance(%s, %s, (now() at time zone 'Europe/Paris')::date, %s, %s)"
GESTES = ("confirmations", "cancellations", "reimbursements")


def charge(monde: Monde, libelle: str = "Électricité") -> UUID:
    ligne = monde.fabrique.admin.execute(
        "select id from public.budget_charge where label = %s and household_id ="
        " (select household_id from public.user_profile where id = %s)",
        (libelle, monde.sam.id),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


async def une_avance(
    monde: Monde, qui: Acteur, place: UUID, *, mode: str = "deduct", libelle: str = "Électricité"
) -> UUID:
    """La charge fixe du mois (45 €), payée par la place et dite par `qui` aujourd'hui."""
    lignes = [{"kind": "fixed", "charge_id": str(charge(monde, libelle)), "amount_cents": 4500}]
    resultat = appelle(qui.id, NOTE, uuid4(), place, Jsonb(lignes), mode)
    assert resultat["status"] == "ok"
    return UUID(resultat["id"])


def version_de(monde: Monde, avance: UUID) -> int:
    ligne = monde.fabrique.admin.execute("select version from public.budget_advance where id = %s", (avance,))
    return int(ligne.fetchone()[0])  # type: ignore[index]


async def geste(acteur: Acteur, avance: UUID | str, nom: str) -> httpx.Response:
    return await acteur.ecrit("POST", f"{ADVANCES}/{avance}/{nom}")


async def repete(acteur: Acteur, avance: UUID | str, corps: Any, **entetes: str) -> httpx.Response:
    return await acteur.ecrit("PATCH", f"{ADVANCES}/{avance}", corps, **entetes)


def refus(reponse: httpx.Response) -> tuple[int, str]:
    return reponse.status_code, reponse.json()["code"]


async def test_l_avance_dite_pour_l_autre_ne_se_confirme_que_par_elle(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = await une_avance(monde, monde.sam, await monde.sam.sa_place())
    a_confirmer = (await monde.lea.lit(ETAT)).json()["pending_for_me"]["advances_to_confirm"]
    assert [(a["id"], a["said_by"]["is_me"], a["total"]["amount_cents"]) for a in a_confirmer] == [
        (str(avance), False, 4500)
    ]

    assert refus(await geste(monde.sam, avance, "confirmations")) == (403, "reserve_au_payeur")
    reponse = await geste(monde.lea, avance, "confirmations")
    assert reponse.status_code == 201
    corps = reponse.json()
    assert corps["outcome"] == "done"
    lue = corps["advance"]
    assert (lue["id"], lue["state"], lue["mode"], lue["recurring"]) == (
        str(avance),
        "confirmed",
        "deduct",
        False,
    )
    assert (lue["payer"]["is_me"], lue["said_by"]["is_me"], lue["total"]["amount_cents"]) == (
        True,
        False,
        4500,
    )
    assert lue["lines"] == [
        {
            "kind": "fixed",
            "charge_id": str(charge(monde)),
            "label": "Électricité",
            "amount": {"amount_cents": 4500, "currency": "EUR"},
        }
    ]
    assert re.fullmatch(r"\d{4}-\d{2}", lue["counted_month"])
    assert re.fullmatch(r"\d{4}-\d{2}", lue["deduct_month"])
    assert (lue["double_payment"], lue["cancelled_at"]) == (False, None)

    rejeu = await geste(monde.lea, avance, "confirmations")
    assert (rejeu.status_code, rejeu.json()["outcome"], rejeu.json()["advance"]) == (200, "already_done", lue)
    etat = (await monde.lea.lit(ETAT)).json()
    assert etat["pending_for_me"]["advances_to_confirm"] == []
    assert [(c["person"]["is_me"], c["advanced"]["amount_cents"]) for c in etat["advances"]] == [(True, 4500)]
    assert etat["advances"][0]["next_month"] == lue["deduct_month"]


async def test_une_avance_annulee_ne_change_plus(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = await une_avance(monde, monde.sam, await monde.sam.ma_place())
    assert refus(await geste(monde.lea, avance, "cancellations")) == (403, "reserve_au_payeur")

    reponse = await geste(monde.sam, avance, "cancellations")
    assert (reponse.status_code, reponse.json()["outcome"]) == (201, "done")
    assert reponse.json()["advance"]["state"] == "cancelled"
    assert reponse.json()["advance"]["cancelled_at"] is not None
    rejeu = await geste(monde.sam, avance, "cancellations")
    assert (rejeu.status_code, rejeu.json()["outcome"]) == (200, "already_done")
    for nom in ("confirmations", "reimbursements"):
        assert refus(await geste(monde.sam, avance, nom)) == (409, "avance_annulee")
    si_match = {"If-Match": f'"v{version_de(monde, avance)}"'}
    assert refus(await repete(monde.sam, avance, {"recurring": True}, **si_match)) == (409, "avance_annulee")


async def test_celui_qui_a_dit_l_avance_pour_l_autre_peut_l_annuler(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = await une_avance(monde, monde.sam, await monde.sam.sa_place())
    reponse = await geste(monde.sam, avance, "cancellations")
    assert (reponse.status_code, reponse.json()["advance"]["state"]) == (201, "cancelled")
    assert (await monde.lea.lit(ETAT)).json()["pending_for_me"]["advances_to_confirm"] == []


async def test_me_rembourser_plutot_ne_retire_plus_rien_du_virement(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = await une_avance(monde, monde.sam, await monde.sam.ma_place())
    assert refus(await geste(monde.lea, avance, "reimbursements")) == (403, "reserve_au_payeur")
    reponse = await geste(monde.sam, avance, "reimbursements")
    assert reponse.status_code == 201
    assert (reponse.json()["advance"]["mode"], reponse.json()["advance"]["deduct_month"]) == (
        "reimburse",
        None,
    )
    rejeu = await geste(monde.sam, avance, "reimbursements")
    assert (rejeu.status_code, rejeu.json()["outcome"]) == (200, "already_done")

    dite_pour_lea = await une_avance(monde, monde.sam, await monde.sam.sa_place(), libelle="Loyer")
    assert refus(await geste(monde.lea, dite_pour_lea, "reimbursements")) == (409, "avance_a_confirmer")
    si_match = {"If-Match": f'"v{version_de(monde, dite_pour_lea)}"'}
    assert refus(await repete(monde.lea, dite_pour_lea, {"recurring": True}, **si_match)) == (
        409,
        "avance_a_confirmer",
    )


async def test_repeter_l_avance_demande_sa_version(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = await une_avance(monde, monde.sam, await monde.sam.ma_place())
    version = version_de(monde, avance)
    assert refus(await repete(monde.sam, avance, {"recurring": True})) == (428, "precondition_requise")
    assert (await repete(monde.sam, avance, {"recurring": True}, **{"If-Match": "v1"})).status_code == 400

    perimee = await repete(monde.sam, avance, {"recurring": True}, **{"If-Match": f'"v{version + 3}"'})
    assert refus(perimee) == (412, "precondition_echouee")
    assert perimee.headers["etag"] == f'"v{version}"'
    assert (perimee.json()["current"]["id"], perimee.json()["current"]["recurring"]) == (str(avance), False)

    reponse = await repete(monde.sam, avance, {"recurring": True}, **{"If-Match": f'"v{version}"'})
    assert reponse.status_code == 200
    assert (reponse.json()["recurring"], reponse.json()["version"]) == (True, version + 1)
    assert reponse.headers["etag"] == f'"v{version + 1}"'
    assert refus(
        await repete(monde.lea, avance, {"recurring": False}, **{"If-Match": f'"v{version + 1}"'})
    ) == (
        403,
        "reserve_au_payeur",
    )
    arretee = await repete(monde.sam, avance, {"recurring": False}, **{"If-Match": f'"v{version + 1}"'})
    assert (arretee.status_code, arretee.json()["recurring"]) == (200, False)


async def test_le_corps_de_la_repetition_est_ferme(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = await une_avance(monde, monde.sam, await monde.sam.ma_place())
    si_match = {"If-Match": f'"v{version_de(monde, avance)}"'}
    for corps in ({}, {"recurring": None}, {"recurring": "oui"}, {"recurring": True, "mode": "reimburse"}):
        assert (await repete(monde.sam, avance, corps, **si_match)).status_code == 422


async def test_une_avance_hors_du_foyer_est_introuvable(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = await une_avance(monde, monde.sam, await monde.sam.ma_place())
    for cible in (avance, uuid4()):
        for nom in GESTES:
            assert refus(await geste(monde.eve, cible, nom)) == (404, "avance_introuvable")
        assert refus(await repete(monde.eve, cible, {"recurring": True}, **{"If-Match": '"v1"'})) == (
            404,
            "avance_introuvable",
        )
    assert refus(await geste(monde.orpheline, avance, "confirmations")) == (403, "aucun_foyer")
    assert (await geste(monde.sam, "pas-une-avance", "confirmations")).status_code == 422
    assert version_de(monde, avance) == 1


async def payee_deux_fois(monde: Monde) -> tuple[UUID, UUID]:
    """Sam a avancé l'électricité aujourd'hui ; son prélèvement arrive ensuite sur le joint."""
    await budget_pose_et_accepte(monde)
    avance = await une_avance(monde, monde.sam, await monde.sam.ma_place())
    admin = monde.fabrique.admin
    ligne = admin.execute(
        "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key, state)"
        " select c.household_id, (now() at time zone 'Europe/Paris')::date, -c.amount_cents,"
        " 'PRLV ELECTRICITE', %s, 'to_tell' from public.budget_charge c where c.id = %s"
        " returning id, household_id",
        (uuid4().bytes * 2, charge(monde)),
    ).fetchone()
    assert ligne is not None
    admin.execute("select private.budget_apres_une_lecture(%s, null, %s::uuid[])", (ligne[1], [ligne[0]]))
    return avance, UUID(str(ligne[0]))


async def tranche(acteur: Acteur, operation: UUID, corps: Any, version: int = 1) -> httpx.Response:
    return await acteur.ecrit("PATCH", f"{OPERATIONS}/{operation}", corps, **{"If-Match": f'"v{version}"'})


def etat_de(monde: Monde, avance: UUID) -> str:
    ligne = monde.fabrique.admin.execute("select state from public.budget_advance where id = %s", (avance,))
    return str(ligne.fetchone()[0])  # type: ignore[index]


async def test_oui_deux_fois_range_l_operation_sur_la_charge_et_garde_l_avance(monde: Monde) -> None:
    avance, operation = await payee_deux_fois(monde)
    [a_ranger] = (await monde.lea.lit(f"{OPERATIONS}?status=to_sort")).json()["items"]
    assert (a_ranger["id"], a_ranger["label"], a_ranger["question"]) == (
        str(operation),
        None,
        "double_payment",
    )
    [question] = (await monde.sam.lit(ETAT)).json()["double_payments"]
    assert (question["operation_id"], question["can_answer"]) == (str(operation), True)

    reponse = await tranche(monde.sam, operation, {"double_payment": "paid_twice"})
    assert reponse.status_code == 200
    rangee = reponse.json()["operation"]
    assert (rangee["version"], rangee["label"]["kind"], rangee["label"]["charge_id"], rangee["question"]) == (
        2,
        "fixed",
        str(charge(monde)),
        None,
    )
    assert reponse.json()["retained_rule"] is None
    assert reponse.headers["etag"] == '"v2"'
    assert etat_de(monde, avance) == "confirmed"
    assert (await monde.sam.lit(ETAT)).json()["double_payments"] == []


async def test_je_m_etais_trompe_annule_l_avance(monde: Monde) -> None:
    avance, operation = await payee_deux_fois(monde)
    reponse = await tranche(monde.sam, operation, {"double_payment": "mistaken"})
    assert (reponse.status_code, reponse.json()["operation"]["label"]["kind"]) == (200, "fixed")
    assert etat_de(monde, avance) == "cancelled"


async def test_trancher_est_reserve_au_payeur_a_la_version_lue_et_une_seule_fois(monde: Monde) -> None:
    avance, operation = await payee_deux_fois(monde)
    assert refus(await tranche(monde.lea, operation, {"double_payment": "mistaken"})) == (
        403,
        "reserve_au_payeur",
    )
    perimee = await tranche(monde.sam, operation, {"double_payment": "mistaken"}, version=4)
    assert refus(perimee) == (412, "precondition_echouee")
    assert (perimee.json()["current"]["version"], perimee.json()["current"]["question"]) == (
        1,
        "double_payment",
    )
    assert (await tranche(monde.sam, operation, {"double_payment": "paid_twice"})).status_code == 200
    assert refus(await tranche(monde.sam, operation, {"double_payment": "mistaken"}, version=2)) == (
        409,
        "sans_double_paiement",
    )
    assert etat_de(monde, avance) == "confirmed"


@pytest.mark.parametrize(
    "corps",
    [
        {"double_payment": "owed"},
        {"double_payment": None},
        {"double_payment": "paid_twice", "remember_rule": False},
        {"double_payment": "paid_twice", "label": {"kind": "other"}, "remember_rule": False},
        {"remember_rule": False},
    ],
)
async def test_une_reponse_mal_formee_rend_422(monde: Monde, corps: dict[str, Any]) -> None:
    avance, operation = await payee_deux_fois(monde)
    assert (await tranche(monde.sam, operation, corps)).status_code == 422
    assert etat_de(monde, avance) == "confirmed"


async def test_une_operation_d_ailleurs_ne_se_tranche_pas(monde: Monde) -> None:
    avance, operation = await payee_deux_fois(monde)
    for cible in (operation, uuid4()):
        assert refus(await tranche(monde.eve, cible, {"double_payment": "mistaken"})) == (
            404,
            "operation_introuvable",
        )
    assert etat_de(monde, avance) == "confirmed"
