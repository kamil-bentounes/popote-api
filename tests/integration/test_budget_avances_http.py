"""Les gestes sur une avance par l'API : « C'est ça », annuler, se faire rembourser, la répéter (B9)."""

import re
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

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
    return avance, prelevement_d_electricite_sur_le_joint(monde)


def prelevement_d_electricite_sur_le_joint(monde: Monde) -> UUID:
    """Le prélèvement de l'électricité du jour, lu sur le joint et classé."""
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
    return UUID(str(ligne[0]))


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


# ── Valider le brouillon de « C'était pour le foyer ? » (spec Budget § 8.1, critère 30) ─────────────────


def aujourd_hui() -> date:
    return datetime.now(ZoneInfo("Europe/Paris")).date()


def depense_perso(monde: Monde, qui: Acteur, centimes: int = -4520, *, du_mois_passe: bool = False) -> UUID:
    """Un débit du perso de `qui`, du jour, sous « C'était pour le foyer ? ».

    `du_mois_passe` : un débit du mois clos, déjà validé pour soi.
    """
    jour = aujourd_hui().replace(day=1) - timedelta(days=1) if du_mois_passe else aujourd_hui()
    ligne = monde.fabrique.admin.execute(
        "insert into public.budget_operation (household_id, scope, owner_person_id, op_date, amount_cents,"
        " label, dedupe_key, state, label_kind, household_question, counted_month, validated_at,"
        " validated_by)"
        " select p.household_id, 'personal', p.id, %(jour)s, %(centimes)s, 'CB CARREFOUR', %(cle)s,"
        " case when %(passe)s then 'validated' else 'to_tell' end, case when %(passe)s then 'unplanned' end,"
        " case when not %(passe)s then 'for_household' end, date_trunc('month', %(jour)s::date)::date,"
        " case when %(passe)s then now() end, case when %(passe)s then p.id end"
        " from public.user_profile p where p.id = %(qui)s returning id",
        {"jour": jour, "centimes": centimes, "cle": uuid4().bytes * 2, "passe": du_mois_passe, "qui": qui.id},
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def pour_le_foyer(operation: UUID) -> str:
    return f"{OPERATIONS}/{operation}/household-advances"


def euros(centimes: int) -> dict[str, Any]:
    return {"amount_cents": centimes, "currency": "EUR"}


def bloc(monde: Monde, centimes: int = 4520, **champs: Any) -> dict[str, Any]:
    """Le bloc tel que la personne le valide : l'électricité, à deux, avancée aujourd'hui."""
    return {
        "charge_id": str(charge(monde)),
        "kind": "fixed",
        "amount": euros(centimes),
        "incurred_on": aujourd_hui().isoformat(),
    } | champs


def avances_du_foyer(monde: Monde) -> int:
    ligne = monde.fabrique.admin.execute(
        "select count(*) from public.budget_advance where household_id ="
        " (select household_id from public.user_profile where id = %s)",
        (monde.sam.id,),
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])


def version_de_l_operation(monde: Monde, operation: UUID) -> int:
    ligne = monde.fabrique.admin.execute(
        "select version from public.budget_operation where id = %s", (operation,)
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])


async def test_valider_le_brouillon_note_l_avance_et_range_l_operation_pour_le_foyer(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    operation = depense_perso(monde, monde.sam)
    oui = await monde.sam.ecrit("POST", f"{OPERATIONS}/{operation}/household-answers", {"answer": "yes"})
    brouillon = oui.json()["advance_draft"]
    # Le libellé n'évoque aucune charge du foyer : Sam choisit l'électricité, le reste vient du brouillon.
    assert brouillon["charge_id"] is None
    corps = {"charge_id": str(charge(monde)), "kind": "fixed"} | {
        champ: brouillon[champ] for champ in ("amount", "incurred_on")
    }
    cle = str(uuid4())

    reponse = await monde.sam.ecrit("POST", pour_le_foyer(operation), corps, cle=cle)

    assert reponse.status_code == 201
    avance, rangee = reponse.json()["advance"], reponse.json()["operation"]
    assert (avance["state"], avance["mode"], avance["total"]) == ("confirmed", "deduct", euros(4520))
    assert (avance["payer"]["is_me"], avance["said_by"]["is_me"]) == (True, True)
    assert avance["lines"] == [
        {"kind": "fixed", "charge_id": str(charge(monde)), "label": "Électricité", "amount": euros(4520)}
    ]
    assert avance["deduct_month"] is not None  # son prochain virement baisse
    rangement = (rangee["version"], rangee["status"], rangee["label"]["kind"], rangee["question"])
    assert (rangee["id"], rangement) == (str(operation), (2, "validated", "for_household", None))
    liste = await monde.sam.lit(f"{OPERATIONS}?scope=personal")
    assert liste.status_code == 200
    genres = [o["label"]["kind"] for o in liste.json()["items"] if o["id"] == str(operation)]
    assert genres == ["for_household"]
    rejeu = await monde.sam.ecrit("POST", pour_le_foyer(operation), corps, cle=cle)
    assert (rejeu.status_code, rejeu.json()) == (201, reponse.json())
    autre_cle = await monde.sam.ecrit("POST", pour_le_foyer(operation), corps)
    assert refus(autre_cle) == (409, "deja_pour_le_foyer")
    assert avances_du_foyer(monde) == 1
    etat = (await monde.sam.lit(ETAT)).json()
    assert [(c["person"]["is_me"], c["advanced"]["amount_cents"]) for c in etat["advances"]] == [(True, 4520)]


async def test_une_partie_seulement_peut_etre_pour_le_foyer(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    operation = depense_perso(monde, monde.sam)

    reponse = await monde.sam.ecrit("POST", pour_le_foyer(operation), bloc(monde, 3000))

    assert (reponse.status_code, reponse.json()["advance"]["total"]) == (201, euros(3000))


async def test_le_bloc_d_une_operation_refuse_ce_que_son_titulaire_ne_peut_pas_noter(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    debit = depense_perso(monde, monde.sam)
    credit = depense_perso(monde, monde.sam, 2000)
    du_mois_passe = depense_perso(monde, monde.sam, du_mois_passe=True)
    demain = (aujourd_hui() + timedelta(days=1)).isoformat()
    for qui, operation, corps, attendu in (
        (monde.lea, debit, bloc(monde), (403, "compte_d_un_autre")),
        (monde.sam, uuid4(), bloc(monde), (404, "operation_introuvable")),
        (monde.sam, credit, bloc(monde), (422, "etiquette_hors_liste")),
        (monde.sam, du_mois_passe, bloc(monde), (409, "mois_clos")),
        (monde.sam, debit, bloc(monde, 4521), (422, "montant_au_dela")),
        (monde.sam, debit, bloc(monde, incurred_on=demain), (422, "date_invalide")),
        (monde.sam, debit, bloc(monde, kind="post"), (422, "charge_invalide")),
        (monde.sam, debit, bloc(monde, charge_id=str(uuid4())), (422, "charge_invalide")),
        (monde.sam, debit, bloc(monde, charge_id=None), (422, "donnees_invalides")),
        (monde.sam, debit, bloc(monde, 0), (422, "donnees_invalides")),
        (monde.sam, debit, bloc(monde, incurred_on="2026-02-30"), (422, "donnees_invalides")),
    ):
        assert refus(await qui.ecrit("POST", pour_le_foyer(operation), corps)) == attendu
    assert avances_du_foyer(monde) == 0
    assert version_de_l_operation(monde, debit) == 1


async def test_pas_deux_fois_une_charge_fixe_deja_passee_ou_deja_avancee(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    debit = depense_perso(monde, monde.sam)
    monde.fabrique.admin.execute(
        "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key, state,"
        " label_kind, charge_id, counted_month)"
        " select c.household_id, %(jour)s, -c.amount_cents, 'PRLV ELECTRICITE', %(cle)s, 'proposed', 'fixed',"
        " c.id,"
        " date_trunc('month', %(jour)s::date)::date from public.budget_charge c where c.id = %(charge)s",
        {"jour": aujourd_hui(), "cle": uuid4().bytes * 2, "charge": charge(monde)},
    )

    passee = await monde.sam.ecrit("POST", pour_le_foyer(debit), bloc(monde))

    assert refus(passee) == (409, "deja_passee")
    assert passee.json()["paid_on"] == aujourd_hui().isoformat()
    loyer = bloc(monde, charge_id=str(charge(monde, "Loyer")))
    await une_avance(monde, monde.sam, await monde.sam.ma_place(), libelle="Loyer")
    assert refus(await monde.sam.ecrit("POST", pour_le_foyer(debit), loyer)) == (409, "deja_avancee")
    assert version_de_l_operation(monde, debit) == 1


async def test_sans_budget_pose_rien_ne_se_note_et_rien_ne_se_dit_d_une_operation_d_ailleurs(
    monde: Monde,
) -> None:
    debit = depense_perso(monde, monde.sam)
    corps = {
        "charge_id": str(uuid4()),
        "kind": "fixed",
        "amount": euros(4520),
        "incurred_on": str(aujourd_hui()),
    }
    for qui in (monde.sam, monde.eve):
        reponse = await qui.ecrit("POST", pour_le_foyer(debit), corps)
        assert refus(reponse) == (409, "plan_non_pose")
        assert str(debit) not in reponse.text
    assert refus(await monde.orpheline.ecrit("POST", pour_le_foyer(debit), corps)) == (403, "aucun_foyer")
    assert version_de_l_operation(monde, debit) == 1


async def range_pour_soi(qui: Acteur, operation: UUID, version: int) -> httpx.Response:
    return await qui.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "unplanned"}, "remember_rule": False},
        **{"If-Match": f'"v{version}"'},
    )


async def test_ranger_autrement_une_operation_pour_le_foyer_annule_son_avance(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    operation = depense_perso(monde, monde.sam)
    noter = await monde.sam.ecrit("POST", pour_le_foyer(operation), bloc(monde))
    avance = UUID(noter.json()["advance"]["id"])
    autre = await une_avance(monde, monde.sam, await monde.sam.ma_place(), libelle="Loyer")

    reponse = await range_pour_soi(monde.sam, operation, 2)

    assert reponse.status_code == 200
    rangee = reponse.json()["operation"]
    assert (rangee["status"], rangee["label"]["kind"]) == ("validated", "unplanned")
    # Le foyer ne rembourse plus une dépense que Sam dit perso ; son autre avance reste.
    assert (etat_de(monde, avance), etat_de(monde, autre)) == ("cancelled", "confirmed")
    etat = (await monde.sam.lit(ETAT)).json()
    assert [c["advanced"]["amount_cents"] for c in etat["advances"]] == [4500]


async def test_le_point_valide_garde_l_operation_pour_le_foyer_et_son_avance(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    operation = depense_perso(monde, monde.sam)
    noter = await monde.sam.ecrit("POST", pour_le_foyer(operation), bloc(monde))
    avance = UUID(noter.json()["advance"]["id"])
    assert (await monde.sam.lit(ETAT)).status_code == 200  # la première lecture ouvre le mois du point
    monde.fabrique.admin.execute(
        "insert into public.budget_review (household_id, month, opened_at, validated_at)"
        " select household_id, public.budget_mois_courant(), now(), now() from public.user_profile"
        " where id = %s",
        (monde.sam.id,),
    )

    assert refus(await range_pour_soi(monde.sam, operation, 2)) == (409, "mois_valide")
    assert (version_de_l_operation(monde, operation), etat_de(monde, avance)) == (2, "confirmed")


async def operation_perso(qui: Acteur, operation: UUID) -> dict[str, Any]:
    lues: list[dict[str, Any]] = (await qui.lit(f"{OPERATIONS}?scope=personal")).json()["items"]
    [lue] = [o for o in lues if o["id"] == str(operation)]
    return lue


async def test_annuler_l_avance_rend_l_operation_perso_a_ranger_sans_rien_annuler_d_autre(
    monde: Monde,
) -> None:
    await budget_pose_et_accepte(monde)
    operation = depense_perso(monde, monde.sam)
    noter = await monde.sam.ecrit("POST", pour_le_foyer(operation), bloc(monde, 3000))
    avance = UUID(noter.json()["advance"]["id"])
    autre = await une_avance(monde, monde.sam, await monde.sam.ma_place(), libelle="Loyer")

    assert (await geste(monde.sam, avance, "cancellations")).status_code == 201

    # Le foyer ne la rembourse plus : la dépense redevient à ranger, sinon elle ne compterait plus nulle part.
    lue = await operation_perso(monde.sam, operation)
    assert (lue["version"], lue["status"], lue["label"], lue["question"]) == (3, "to_sort", None, None)
    assert (etat_de(monde, avance), etat_de(monde, autre)) == ("cancelled", "confirmed")
    assert (await range_pour_soi(monde.sam, operation, 3)).status_code == 200
    assert etat_de(monde, autre) == "confirmed"
    # Redevenue perso, l'opération peut noter une nouvelle avance, que la rangée suivante annule seule.
    noter = await monde.sam.ecrit("POST", pour_le_foyer(operation), bloc(monde, 1000))
    assert noter.status_code == 201
    nouvelle = UUID(noter.json()["advance"]["id"])
    assert (await range_pour_soi(monde.sam, operation, 5)).status_code == 200
    assert (etat_de(monde, nouvelle), etat_de(monde, autre)) == ("cancelled", "confirmed")


async def test_je_m_etais_trompe_rend_a_ranger_l_operation_perso_qui_avait_note_l_avance(
    monde: Monde,
) -> None:
    await budget_pose_et_accepte(monde)
    operation = depense_perso(monde, monde.sam)
    noter = await monde.sam.ecrit("POST", pour_le_foyer(operation), bloc(monde))
    avance = UUID(noter.json()["advance"]["id"])
    joint = prelevement_d_electricite_sur_le_joint(monde)

    assert (await tranche(monde.sam, joint, {"double_payment": "mistaken"})).status_code == 200

    lue = await operation_perso(monde.sam, operation)
    assert (lue["version"], lue["status"], lue["label"], lue["question"]) == (3, "to_sort", None, None)
    assert etat_de(monde, avance) == "cancelled"


# ── Les avances et dépenses à la main du mois (« Les dernières opérations », G8) ──────────────────────


def avance_du_mois(
    monde: Monde,
    place: UUID,
    dite_par: Acteur,
    lignes: list[tuple[str, str, int]],
    *,
    etat: str = "confirmed",
    il_y_a_minutes: int = 0,
    du_mois_passe: bool = False,
    origine: str = "said",
) -> UUID:
    """Une avance de la place, dite par `dite_par`, aux lignes `(genre, libellé, centimes)` dans l'ordre dit.

    Elle compte dans le mois courant (ou le précédent) ; une ligne de charge fixe porte la charge du même nom.
    `origine` : `personal_account` pour une opération du perso rangée « C'était pour le foyer ».
    """
    admin = monde.fabrique.admin
    ligne = admin.execute(
        "insert into public.budget_advance (id, household_id, payer_seat_id, incurred_on, counted_month,"
        " mode, state, created_by, total_cents, created_at, cancelled_at, origin)"
        " select gen_random_uuid(), s.household_id, s.id, case when %(passe)s then m.mois"
        " else (public.maintenant() at time zone 'Europe/Paris')::date end, m.mois, 'reimburse', %(etat)s,"
        " %(par)s, %(total)s, now() - make_interval(mins => %(minutes)s),"
        " case when %(etat)s = 'cancelled' then now() end, %(origine)s"
        " from public.budget_seat s, lateral (select (public.budget_mois_courant()"
        " - case when %(passe)s then interval '1 month' else interval '0' end)::date as mois) as m"
        " where s.id = %(place)s returning id",
        {
            "passe": du_mois_passe,
            "etat": etat,
            "par": dite_par.id,
            "total": sum(centimes for _, _, centimes in lignes),
            "minutes": il_y_a_minutes,
            "place": place,
            "origine": origine,
        },
    ).fetchone()
    assert ligne is not None
    for rang, (genre, libelle, centimes) in enumerate(lignes, start=1):
        admin.execute(
            "insert into public.budget_advance_line (advance_id, position, kind, charge_id, label,"
            " amount_cents) select a.id, %s, %s, (select c.id from public.budget_charge c"
            " where c.household_id = a.household_id and c.label = %s and %s = 'fixed'), %s, %s"
            " from public.budget_advance a where a.id = %s",
            (rang, genre, libelle, genre, libelle, centimes, ligne[0]),
        )
    return UUID(str(ligne[0]))


def prenom(monde: Monde, qui: Acteur) -> str:
    ligne = monde.fabrique.admin.execute(
        "select display_name from public.user_profile where id = %s", (qui.id,)
    ).fetchone()
    assert ligne is not None
    return str(ligne[0])


async def avances_lues(qui: Acteur, *, repetees: bool = False) -> list[dict[str, Any]]:
    reponse = await qui.lit(f"{ADVANCES}?recurring=true" if repetees else ADVANCES)
    assert reponse.status_code == 200
    return list(reponse.json()["advances"])


async def test_les_avances_du_mois_se_lisent_la_plus_recente_d_abord(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    de_sam, de_lea = await monde.sam.ma_place(), await monde.sam.sa_place()
    depense = avance_du_mois(monde, de_sam, monde.sam, [("post", "Courses", 2350)], il_y_a_minutes=30)
    charges = [("fixed", "Électricité", 4500), ("fixed", "Loyer", 90000)]
    avance = avance_du_mois(monde, de_sam, monde.sam, charges, il_y_a_minutes=20)
    dite_pour_lea = avance_du_mois(
        monde, de_lea, monde.sam, [("fixed", "Électricité", 4500)], etat="pending_confirmation"
    )
    avance_du_mois(monde, de_sam, monde.sam, [("post", "Courses", 900)], etat="cancelled")
    avance_du_mois(monde, de_sam, monde.sam, [("post", "Courses", 700)], du_mois_passe=True)
    sam, lea = prenom(monde, monde.sam), prenom(monde, monde.lea)

    pour_sam = await avances_lues(monde.sam)

    assert pour_sam == [
        {
            "id": str(dite_pour_lea),
            "version": 1,
            "kind": "advance",
            "label": "Électricité",
            "amount": euros(4500),
            "payer": {"first_name": lea, "is_me": False},
            "incurred_on": aujourd_hui().isoformat(),
            "state": "pending_confirmation",
            "recurring": False,
            "can_cancel": True,
        },
        {
            "id": str(avance),
            "version": 1,
            "kind": "advance",
            "label": "Électricité, Loyer",
            "amount": euros(94500),
            "payer": {"first_name": sam, "is_me": True},
            "incurred_on": aujourd_hui().isoformat(),
            "state": "confirmed",
            "recurring": False,
            "can_cancel": True,
        },
        {
            "id": str(depense),
            "version": 1,
            "kind": "expense",
            "label": "Courses",
            "amount": euros(2350),
            "payer": {"first_name": sam, "is_me": True},
            "incurred_on": aujourd_hui().isoformat(),
            "state": "confirmed",
            "recurring": False,
            "can_cancel": True,
        },
    ]
    # Léa n'annule que ce qu'elle a payé ; ce que Sam a payé et dit lui-même reste à lui.
    pour_lea = await avances_lues(monde.lea)
    assert [(a["id"], a["payer"]["is_me"], a["can_cancel"]) for a in pour_lea] == [
        (str(dite_pour_lea), True, True),
        (str(avance), False, False),
        (str(depense), False, False),
    ]


async def test_une_avance_qui_mele_postes_et_charges_est_une_avance(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    lignes = [("post", "Courses", 1200), ("fixed", "Électricité", 4500)]
    avance_du_mois(monde, await monde.sam.ma_place(), monde.sam, lignes)

    [lue] = await avances_lues(monde.sam)

    assert (lue["kind"], lue["label"], lue["amount"]) == ("advance", "Courses, Électricité", euros(5700))


async def test_une_operation_du_perso_pour_le_foyer_est_une_avance_meme_sur_des_postes(monde: Monde) -> None:
    """Elle n'a pas été dite à la main : le joint doit ce que le perso a payé, comme pour une charge fixe."""
    await budget_pose_et_accepte(monde)
    lignes = [("post", "Courses", 250)]
    avance_du_mois(monde, await monde.sam.ma_place(), monde.sam, lignes, origine="personal_account")

    [lue] = await avances_lues(monde.sam)

    assert (lue["kind"], lue["label"], lue["amount"]) == ("advance", "Courses", euros(250))


async def test_le_point_du_mois_valide_ferme_l_annulation(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = avance_du_mois(monde, await monde.sam.ma_place(), monde.sam, [("post", "Courses", 2350)])
    assert (await monde.sam.lit(ETAT)).status_code == 200  # la première lecture ouvre le mois du point
    monde.fabrique.admin.execute(
        "insert into public.budget_review (household_id, month, opened_at, validated_at)"
        " select household_id, public.budget_mois_courant(), now(), now() from public.user_profile"
        " where id = %s",
        (monde.sam.id,),
    )

    [lue] = await avances_lues(monde.sam)

    assert (lue["id"], lue["can_cancel"]) == (str(avance), False)
    assert refus(await geste(monde.sam, avance, "cancellations")) == (409, "mois_valide")


async def test_la_liste_garde_les_50_plus_recentes(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    place = await monde.sam.ma_place()
    avances = [
        avance_du_mois(monde, place, monde.sam, [("post", "Courses", 100 + minutes)], il_y_a_minutes=minutes)
        for minutes in range(51)
    ]

    lues = await avances_lues(monde.sam)

    assert [a["id"] for a in lues] == [str(avance) for avance in avances[:50]]


async def test_les_avances_d_un_autre_foyer_ne_se_lisent_pas(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    avance = avance_du_mois(monde, await monde.sam.ma_place(), monde.sam, [("post", "Courses", 2350)])

    reponse = await monde.eve.lit(ADVANCES)

    assert (reponse.status_code, reponse.json()) == (200, {"advances": []})
    assert str(avance) not in reponse.text
    assert refus(await monde.orpheline.lit(ADVANCES)) == (403, "aucun_foyer")


def repetee(monde: Monde, avance: UUID, *, copie_de: UUID | None = None) -> UUID:
    monde.fabrique.admin.execute(
        "update public.budget_advance set recurring = true, repeat_of = %s where id = %s", (copie_de, avance)
    )
    return avance


async def test_les_avances_repetees_se_lisent_par_serie_pour_etre_arretees(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    de_sam, de_lea = await monde.sam.ma_place(), await monde.sam.sa_place()
    electricite = [("fixed", "Électricité", 4500)]
    origine = repetee(monde, avance_du_mois(monde, de_sam, monde.sam, electricite, du_mois_passe=True))
    copie = repetee(
        monde, avance_du_mois(monde, de_sam, monde.sam, electricite, il_y_a_minutes=10), copie_de=origine
    )
    loyer = repetee(monde, avance_du_mois(monde, de_lea, monde.lea, [("fixed", "Loyer", 90000)]))
    a_confirmer = avance_du_mois(monde, de_sam, monde.lea, electricite, etat="pending_confirmation")
    repetee(monde, a_confirmer)
    annulee = repetee(monde, avance_du_mois(monde, de_sam, monde.sam, electricite, etat="cancelled"))
    avance_du_mois(monde, de_sam, monde.sam, [("post", "Courses", 2350)])

    repetees = await avances_lues(monde.lea, repetees=True)

    # La dernière de chaque série suffit : arrêter l'une arrête toute la série (0212).
    assert [(a["id"], a["recurring"], a["payer"]["is_me"], a["label"]) for a in repetees] == [
        (str(loyer), True, True, "Loyer"),
        (str(copie), True, False, "Électricité"),
    ]
    assert str(origine) not in str(repetees) and str(annulee) not in str(repetees)
    version = repetees[1]["version"]
    arretee = await repete(monde.sam, copie, {"recurring": False}, **{"If-Match": f'"v{version}"'})
    assert arretee.status_code == 200
    assert [a["id"] for a in await avances_lues(monde.sam, repetees=True)] == [str(loyer)]
    assert (await monde.eve.lit(f"{ADVANCES}?recurring=true")).json() == {"advances": []}
