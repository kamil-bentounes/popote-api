"""La lecture de l'état du Budget (migration 0169) : virements, accord, pause, tuile, ouverture du mois."""

import json
from uuid import UUID, uuid4

import pytest
from _budget_etat import (
    ETAT,
    LE_1ER_NOVEMBRE,
    LE_29_OCTOBRE,
    OCTOBRE_15,
    OCTOBRE_20,
    VENDREDI_13,
    annonce,
    banque,
    commence_en_novembre,
    etat,
    recoit,
    sam_et_la_place_de_lea,
    sans_virement_en_retard,
    voit_les_charges_mensuelles,
)
from _budget_foyers import Foyers, appelle, appelle_a, change_l_etat
from _budget_mois import NOVEMBRE_15, NOVEMBRE_20, admin_a, ouvre, pose_et_accepte, pose_le_budget, prepare
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

LE_3_NOVEMBRE = "2026-11-03 10:00:00+01"
LE_6_NOVEMBRE = "2026-11-06 10:00:00+01"
LE_3_DECEMBRE = "2026-12-03 10:00:00+01"
LE_3_JANVIER = "2027-01-03 10:00:00+01"
ANNONCE = "select public.budget_annonce_le_virement(%s, %s)"
COUVERT = "both_received_covered"


def montant(valeur: dict[str, object] | None) -> int | None:
    return None if valeur is None else int(valeur["amount_cents"])  # type: ignore[call-overload]


# ── Les virements ──────────────────────────────────────────────────────────────────────────────────────


def test_les_virements_disent_leur_etat_la_personne_d_abord(duo: Foyers) -> None:
    commence_en_novembre(duo)
    sam = etat(duo, duo.sam, LE_3_NOVEMBRE)
    lea = etat(duo, duo.lea, LE_3_NOVEMBRE)
    assert [(t["person"]["is_me"], t["state"], montant(t["amount"])) for t in sam["transfers"]] == [
        (True, "to_pay", 69100), (False, "to_pay", 37200)]  # fmt: skip
    assert [(t["person"]["is_me"], montant(t["amount"])) for t in lea["transfers"]] == [
        (True, 37200),
        (False, 69100),
    ]
    assert all(t["forecast"] is False and t["calendar"] == "open" for t in sam["transfers"])
    assert etat(duo, duo.sam, LE_6_NOVEMBRE)["transfers"][0]["state"] == "late"


def test_chaque_virement_porte_la_couleur_choisie_par_sa_personne(duo: Foyers) -> None:
    # Les couleurs du foyer ne suivent ni la place du budget ni « moi » : Sam a pris la 3, Léa la 1.
    duo.admin.execute("update public.user_profile set color_slot = 3 where id = %s", (duo.sam,))
    duo.admin.execute("update public.user_profile set color_slot = 1 where id = %s", (duo.lea,))
    commence_en_novembre(duo)
    transferts = etat(duo, duo.lea, LE_3_NOVEMBRE)["transfers"]
    assert [(t["person"]["is_me"], t["person"]["color_slot"]) for t in transferts] == [(True, 1), (False, 3)]


def test_la_place_sans_personne_n_a_pas_de_couleur(fabrique: Fabrique) -> None:
    duo = sam_et_la_place_de_lea(fabrique)
    pose_le_budget(duo, OCTOBRE_15)
    prepare(duo, "2026-11-01", LE_29_OCTOBRE)
    ouvre(duo, "2026-11-01", LE_1ER_NOVEMBRE)
    assert [t["person"]["color_slot"] is None for t in etat(duo, duo.sam, LE_3_NOVEMBRE)["transfers"]] == [
        False,
        True,
    ]


def test_les_virements_du_mois_d_echeance_disent_ce_que_la_charge_posee_en_cours_de_cycle_y_ajoute(
    duo: Foyers,
) -> None:
    # La copropriété (240 € par trimestre, échéance en janvier) n'a que décembre et janvier pour se garder :
    # il lui manquera 80 €, ajoutés aux virements de janvier (budget § 4, « Gardé pour plus tard »).
    pose_et_accepte(duo, NOVEMBRE_15, NOVEMBRE_20)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    ouvre(duo, "2026-12-01", "2026-12-01 08:00:00+01")
    copropriete = [
        {
            "charge_id": str(charge_7(duo)),
            "label": "Charge 7",
            "amount": {"amount_cents": 8000, "currency": "EUR"},
        }
    ]
    prevu = etat(duo, duo.sam, "2026-12-10 10:00:00+01")
    assert [t["shortfalls"] for t in prevu["transfers"]] == [[], []]
    assert [(t["forecast"], t["shortfalls"]) for t in prevu["next_transfers"]] == [(True, copropriete)] * 2
    prepare(duo, "2027-01-01", "2026-12-29 00:00:00+01")
    prepares = etat(duo, duo.lea, "2026-12-29 08:00:00+01")
    assert [(t["forecast"], t["shortfalls"]) for t in prepares["next_transfers"]] == [
        (False, copropriete)
    ] * 2


def charge_7(duo: Foyers) -> UUID:
    ligne = duo.admin.execute(
        "select id from public.budget_charge where household_id = %s and label = 'Charge 7'", (duo.a,)
    ).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


def test_un_virement_annonce_recu_ou_recu_en_partie(duo: Foyers) -> None:
    commence_en_novembre(duo)
    annonce(duo, 1)
    recoit(duo, 2, "2026-11-04", cents=3000)
    transferts = etat(duo, duo.sam, LE_6_NOVEMBRE)["transfers"]
    assert [t["state"] for t in transferts] == ["announced", "partly_received"]
    assert montant(transferts[1]["received"]) == 3000
    recoit(duo, 2, "2026-11-04")
    assert etat(duo, duo.sam, LE_6_NOVEMBRE)["transfers"][1]["state"] == "received"


def test_un_virement_recu_en_partie_demande_ce_qui_manque_jusqu_a_son_annonce(duo: Foyers) -> None:
    commence_en_novembre(duo)
    recoit(duo, 1, "2026-11-02", cents=30000)
    b1 = etat(duo, duo.sam, LE_3_NOVEMBRE)
    bulle = b1["bubble"]
    assert (bulle["situation"], montant(bulle["amount"]), bulle["late"]) == ("transfer_due", 39100, False)
    assert (b1["tile"]["state"], b1["tile"]["amount_cents"]) == ("transfer_due", 39100)
    assert etat(duo, duo.sam, LE_6_NOVEMBRE)["bubble"]["late"] is True
    annonce(duo, 1)
    bulle = etat(duo, duo.sam, LE_6_NOVEMBRE)["bubble"]
    assert (bulle["situation"], montant(bulle["amount"])) == ("transfer_announced", 39100)


def test_sans_banque_un_virement_annonce_tient_lieu_de_recu(duo: Foyers) -> None:
    # Spec § 4 et critère 19 : sans banque, « reçu » n'existe pas, « C'est fait » en tient lieu.
    commence_en_novembre(duo)
    annonce(duo, 2)
    lea = etat(duo, duo.lea, LE_6_NOVEMBRE)
    bulle = lea["bubble"]
    assert (bulle["situation"], montant(bulle["amount"])) == ("transfer_received_other_pending", 37200)
    assert lea["to_finish"]["note"] == "missing_other_transfer"
    sam = etat(duo, duo.sam, LE_6_NOVEMBRE)
    assert (sam["bubble"]["situation"], sam["bubble"]["other_already_paid"]) == ("transfer_due", True)
    assert (sam["to_finish"]["note"], sam["month_paid"]) == ("other_paid_missing_mine", False)
    assert [t["state"] for t in sam["transfers"]] == ["late", "announced"]

    annonce(duo, 1)
    sam = etat(duo, duo.sam, LE_6_NOVEMBRE)
    assert sam["bubble"]["situation"] == "all_sorted"
    assert (sam["to_finish"]["note"], sam["month_paid"]) == (None, True)


def test_avec_la_banque_un_virement_annonce_attend_d_etre_lu(duo: Foyers) -> None:
    commence_en_novembre(duo)
    annonce(duo, 2)
    lea = etat(duo, duo.lea, LE_6_NOVEMBRE, banque=banque(37930))
    assert lea["bubble"]["situation"] == "transfer_announced"
    assert (lea["to_finish"]["note"], lea["month_paid"]) == ("awaiting_both_transfers", False)


def test_le_mois_est_paye_quand_les_deux_sont_recus(duo: Foyers) -> None:
    commence_en_novembre(duo)
    assert etat(duo, duo.sam, LE_3_NOVEMBRE)["month_paid"] is False
    sans_virement_en_retard(duo)
    assert etat(duo, duo.sam, LE_3_NOVEMBRE)["month_paid"] is True


def test_avant_le_debut_des_virements_aucune_ligne_et_le_suivant_est_une_prevision(duo: Foyers) -> None:
    pose_et_accepte(duo, NOVEMBRE_15, NOVEMBRE_20)
    b1 = etat(duo, duo.sam, VENDREDI_13)
    assert b1["transfers"] == []
    assert [(t["forecast"], t["calendar"], t["state"]) for t in b1["next_transfers"]] == [
        ("True" == "True", "forecast", "to_pay")
    ] * 2


def test_la_place_de_l_autre_sans_personne_dit_en_attente(fabrique: Fabrique) -> None:
    duo = sam_et_la_place_de_lea(fabrique)
    pose_le_budget(duo, OCTOBRE_15)
    prepare(duo, "2026-11-01", LE_29_OCTOBRE)
    ouvre(duo, "2026-11-01", LE_1ER_NOVEMBRE)
    b1 = etat(duo, duo.sam, LE_3_NOVEMBRE)
    assert [t["state"] for t in b1["transfers"]] == ["to_pay", "waiting_for_partner"]
    assert b1["partner"] == {"joined": False, "first_name": "Léa"}


def test_le_29_les_lignes_montrent_le_virement_du_mois_suivant(duo: Foyers) -> None:
    commence_en_novembre(duo)
    sans_virement_en_retard(duo)
    avant = etat(duo, duo.sam, "2026-11-28 23:59:00+01")
    assert (avant["transfers_focus"], avant["calendar"]["state"], avant["calendar"]["next_prepare_on"]) == (
        "current",
        "open",
        "2026-11-29",
    )
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    b1 = etat(duo, duo.sam, "2026-11-29 08:00:00+01")
    assert (b1["transfers_focus"], b1["calendar"]["state"], b1["calendar"]["prepared_on"]) == (
        "next",
        "prepared",
        "2026-11-29",
    )
    assert [(t["forecast"], t["calendar"], t["month"]) for t in b1["next_transfers"]] == [
        (False, "prepared", "2026-12")
    ] * 2
    assert (b1["bubble"]["situation"], b1["bubble"]["since"], b1["bubble"]["month"]) == (
        "transfer_due",
        "prepared",
        "2026-12",
    )


def test_un_virement_du_mois_suivant_deja_recu_est_mis_de_cote(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    sans_virement_en_retard(duo)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    with admin_a(duo, VENDREDI_13) as curseur:
        curseur.execute("select private.budget_autorise('reception', true)")
        curseur.execute(
            "update public.budget_transfer set received_cents = amount_cents, received_on = '2026-11-30'"
            " where household_id = %s and month = '2026-12-01' and seat_id = %s",
            (duo.a, duo.place_sam),
        )
    b1 = etat(duo, duo.sam, "2026-11-30 21:00:00+01", banque=banque(37930))
    assert montant(b1["set_aside"]["prepaid_transfers"]) == 69100
    assert montant(b1["set_aside"]["total"]) == 69100
    assert montant(b1["to_finish"]["amount"]) == ((37930 - 8000 - 69100) // 100) * 100


# ── La part à confirmer, la proposition à accepter ─────────────────────────────────────────────────────


def test_ma_part_a_confirmer_passe_avant_les_virements(duo: Foyers) -> None:
    pose_le_budget(duo, OCTOBRE_15)
    lea = etat(duo, duo.lea, VENDREDI_13)
    assert lea["my_share"] == {"state": "to_confirm", "amount": {"amount_cents": 37200, "currency": "EUR"}}
    assert lea["bubble"]["situation"] == "share_to_confirm"
    assert lea["tile"] == {"state": "share_to_confirm", "reason": "share"}
    sam = etat(duo, duo.sam, VENDREDI_13)
    assert sam["my_share"]["state"] == "accepted" and sam["bubble"]["situation"] == "all_sorted"
    assert [t["state"] for t in sam["next_transfers"]] == ["to_pay", "to_confirm"]


def test_une_proposition_de_l_autre_est_a_accepter_au_meme_rang_que_la_part(duo: Foyers) -> None:
    commence_en_novembre(duo)
    sans_virement_en_retard(duo)
    version = duo.admin.execute(
        "select version from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone()
    assert version is not None
    resultat = appelle_a(
        duo.lea, VENDREDI_13, "select public.budget_pose_un_revenu(%s, 0, %s)", duo.place_lea, version[0]
    )
    assert resultat["proposal_id"] is not None
    sam, lea = etat(duo, duo.sam, VENDREDI_13), etat(duo, duo.lea, VENDREDI_13)
    assert sam["bubble"]["situation"] == "plan_change_to_answer"
    assert sam["tile"] == {"state": "share_to_confirm", "reason": "change"}
    assert sam["pending_for_me"]["proposal"]["id"] == resultat["proposal_id"]
    assert sam["pending_for_me"]["proposal"]["author"]["is_me"] is False
    assert lea["pending_for_me"]["proposal"] is None and lea["bubble"]["situation"] == "all_sorted"


# ── Le budget pas posé, en pause ───────────────────────────────────────────────────────────────────────


def test_un_budget_pas_pose_n_a_ni_bulle_ni_montant_et_la_tuile_dit_a_regler(duo: Foyers) -> None:
    b1 = etat(duo, duo.sam, VENDREDI_13)
    assert b1["setup"]["state"] == "drafting" and b1["bubble"] is None and b1["to_finish"] is None
    assert b1["transfers"] == [] and b1["tile"] == {"state": "not_set"}


def test_un_budget_en_pause_ne_dit_que_la_pause(duo: Foyers) -> None:
    commence_en_novembre(duo)
    change_l_etat(duo, "paused")
    b1 = etat(duo, duo.sam, LE_3_NOVEMBRE, banque=banque(37930, etat_banque="expiring"))
    assert (b1["setup"]["state"], b1["bubble"]["situation"], b1["tile"]) == (
        "paused",
        "paused",
        {"state": "paused"},
    )
    assert b1["to_finish"] is None and b1["transfers"] == []


def test_la_banque_passe_avant_les_virements(duo: Foyers) -> None:
    commence_en_novembre(duo)
    expire = banque(37930, etat_banque="expiring")
    expire["bank"]["access_days_left"] = 5
    b1 = etat(duo, duo.sam, LE_3_NOVEMBRE, banque=expire)
    assert (b1["bubble"]["situation"], b1["bubble"]["days"], b1["tile"]) == (
        "bank_access_expiring",
        5,
        {"state": "bank_access", "reason": "renew"},
    )
    assert (
        etat(duo, duo.sam, LE_3_NOVEMBRE, banque=banque(37930, etat_banque="stopped"))["tile"]["reason"]
        == "stopped"
    )


def test_la_banque_pas_a_jour_ne_montre_aucun_montant(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    sans_virement_en_retard(duo)
    b1 = etat(duo, duo.sam, VENDREDI_13, banque=banque(37930, lecture="stale"))
    assert b1["tile"] == {"state": "bank_stale"}
    assert b1["to_finish"]["read_state"] == "stale"


def test_la_tuile_dit_ce_qui_reste_quand_tout_est_en_ordre(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    sans_virement_en_retard(duo)
    b1 = etat(duo, duo.sam, VENDREDI_13, banque=banque(37930))
    assert b1["tile"] == {"state": "remaining", "remaining_cents": 29900, "month": "2026-11"}
    assert b1["bubble"]["situation"] == "all_sorted"


# ── Les postes, les charges fixes, les crochets ─────────────────────────────────────────────────────────


def test_les_charges_fixes_et_les_postes_se_lisent_dans_le_mois(duo: Foyers) -> None:
    commence_en_novembre(duo)
    courses = duo.admin.execute(
        "insert into public.budget_charge (id, household_id, scope, label, theme, amount_cents, period,"
        " nature, natural_key)"
        " values (%s, %s, 'shared', 'Courses', 1, 50000, 'month', 'post', 'courses') returning id",
        (uuid4(), duo.a),
    ).fetchone()
    assert courses is not None
    sans = etat(duo, duo.sam, VENDREDI_13)
    assert sans["fixed"]["total"] == 7 and sans["fixed"]["passed"] == 0 and sans["posts"] == []
    operations = {
        "household": 0,
        "personal_mine": 0,
        "pending_at_bank": 0,
        "validated_fixed_ids": [],
        "expenses_noted_cents": 0,
    }
    operations["spent_by_post"] = {str(courses[0]): 26200}
    # Le poste vient du mois gelé : il n'y entre qu'à la préparation suivante.
    assert etat(duo, duo.sam, VENDREDI_13, operations=operations)["posts"] == []


def test_les_crochets_remplaces_alimentent_la_bulle_et_la_tuile(duo: Foyers) -> None:
    commence_en_novembre(duo)
    sans_virement_en_retard(duo)
    operations = {
        "household": 3,
        "personal_mine": 1,
        "pending_at_bank": 0,
        "spent_by_post": {},
        "validated_fixed_ids": [],
        "expenses_noted_cents": 0,
    }
    b1 = etat(duo, duo.sam, VENDREDI_13, operations=operations)
    assert b1["to_sort"]["count"] == 4 and (b1["bubble"]["situation"], b1["bubble"]["count"]) == (
        "to_sort",
        4,
    )
    assert b1["tile"] == {"state": "to_sort", "count": 4}
    point = {
        "state": "due",
        "month": "2026-10-01",
        "months": 1,
        "defaulted": False,
        "reason": "leftover",
        "figures_read_at": None,
    }
    b1 = etat(duo, duo.sam, VENDREDI_13, operations=operations, point=point)
    assert (b1["bubble"]["situation"], b1["bubble"]["month"], b1["review"]["reason"]) == (
        "month_review",
        "2026-10",
        "leftover",
    )
    assert b1["tile"] == {"state": "monthly_review", "month": "2026-10"}
    injonction = {
        "state": "none",
        "months": [],
        "amount": None,
        "shares": [],
        "choice": None,
        "proposer": None,
        "effective_month": None,
        "rule": "ask",
    }
    assert (
        etat(
            duo,
            duo.sam,
            VENDREDI_13,
            reste={"set_aside": {"total_cents": 0, "leftover_to_decide_cents": 6000}, "leftover": injonction},
        )["leftover"]
        == injonction
    )


# ── L'ouverture du mois, la lecture, les isolements ────────────────────────────────────────────────────


def test_la_premiere_lecture_du_mois_l_ouvre_et_prepare_ce_que_le_calendrier_a_manque(duo: Foyers) -> None:
    pose_et_accepte(duo, OCTOBRE_15, OCTOBRE_20)
    assert duo.admin.execute(
        "select count(*) from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (0,)
    premier = appelle_a(duo.sam, "2026-11-13 21:00:00+01", ETAT)
    assert premier["transfers"] and premier["transfers"][0]["calendar"] == "open"
    mois = duo.admin.execute(
        "select month, prepared_at is not null, opened_at is not null from public.budget_month"
        " where household_id = %s order by month",
        (duo.a,),
    ).fetchall()
    assert [(str(m), p, o) for m, p, o in mois] == [("2026-11-01", True, True)]
    second = appelle_a(duo.sam, "2026-11-13 21:00:00+01", ETAT)
    assert second == premier
    assert duo.admin.execute(
        "select count(*) from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (1,)


def test_la_tuile_seule_ne_prepare_ni_n_ouvre_rien(duo: Foyers) -> None:
    pose_et_accepte(duo, OCTOBRE_15, OCTOBRE_20)
    ligne = duo.admin.execute(
        "select private.etat_monde_budget(%s, %s, %s::timestamptz, null, null)", (duo.sam, duo.a, VENDREDI_13)
    ).fetchone()
    assert (ligne is not None and ligne[0]["state"] == "transfer_due") or ligne[0]["state"] in {
        "remaining",
        "not_started",
    }
    assert duo.admin.execute(
        "select count(*) from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (0,)


def test_rien_d_un_autre_foyer_n_entre_dans_l_etat(duo: Foyers, fabrique: Fabrique) -> None:
    commence_en_novembre(duo)
    autre = fabrique.foyer()
    eve = fabrique.personne(autre).id
    appelle(eve, "select public.budget_demarre()")
    corps = json.dumps(etat(duo, eve, VENDREDI_13))
    assert "Charge" not in corps and str(duo.a) not in corps
    assert etat(duo, uuid4(), VENDREDI_13) is None


def test_une_proposition_du_reste_de_l_autre_se_voit_avec_la_mienne_ouverte(duo: Foyers) -> None:
    commence_en_novembre(duo)
    sans_virement_en_retard(duo)
    duo.admin.execute(
        "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
        " values (%s, 'plan', %s, 1, '[]'), (%s, 'leftover', %s, 1, '[]')",
        (duo.a, duo.place_sam, duo.a, duo.place_lea),
    )
    sam = etat(duo, duo.sam, VENDREDI_13)
    assert sam["bubble"]["situation"] == "plan_change_to_answer"
    assert sam["pending_for_me"]["proposal"]["kind"] == "leftover"


def test_un_virement_de_novembre_non_verse_reste_en_retard_en_decembre(duo: Foyers) -> None:
    commence_en_novembre(duo)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    ouvre(duo, "2026-12-01", "2026-12-01 08:00:00+01")
    # Le point de novembre, dû, attend ses virements : la bulle dit d'abord le retard ; les lignes le gardent.
    b1 = etat(duo, duo.sam, LE_3_DECEMBRE)
    assert b1["review"]["state"] == "due"
    assert (b1["bubble"]["situation"], b1["bubble"]["month"]) == ("transfer_due", "2026-11")
    assert b1["bubble"]["late"] is True
    assert b1["tile"] == {"state": "transfer_due", "amount_cents": 69100, "late": True}
    assert [(v["month"], v["person"]["is_me"], v["state"]) for v in b1["late_transfers"]] == [
        ("2026-11", True, "late"),
        ("2026-11", False, "late"),
    ]
    assert [v["month"] for v in b1["transfers"]] == ["2026-12", "2026-12"]


def test_deux_mois_en_retard_la_bulle_rappelle_le_plus_ancien_d_abord(duo: Foyers) -> None:
    commence_en_novembre(duo)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    ouvre(duo, "2026-12-01", "2026-12-01 08:00:00+01")
    prepare(duo, "2027-01-01", "2026-12-29 00:00:00+01")
    ouvre(duo, "2027-01-01", "2027-01-01 08:00:00+01")

    b1 = etat(duo, duo.sam, LE_3_JANVIER)
    assert [v["month"] for v in b1["late_transfers"]] == ["2026-11", "2026-11", "2026-12", "2026-12"]
    bulle = b1["bubble"]
    assert (bulle["situation"], bulle["month"], bulle["late"]) == ("transfer_due", "2026-11", True)
    assert b1["tile"] == {"state": "transfer_due", "amount_cents": 69100, "late": True}

    novembre = b1["late_transfers"][0]
    reponse = appelle_a(duo.sam, LE_3_JANVIER, ANNONCE, novembre["id"], novembre["version"])
    assert reponse["status"] == "ok"
    bulle = etat(duo, duo.sam, LE_3_JANVIER)["bubble"]
    assert (bulle["situation"], bulle["month"], bulle["late"]) == ("transfer_due", "2026-12", True)


def test_un_virement_en_retard_se_lit_jusqu_a_son_annonce_puis_le_point_revient(duo: Foyers) -> None:
    commence_en_novembre(duo)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    ouvre(duo, "2026-12-01", "2026-12-01 08:00:00+01")
    recoit(duo, 1, "2026-11-02")

    b1 = etat(duo, duo.sam, LE_3_DECEMBRE)
    assert [(v["person"]["is_me"], v["state"]) for v in b1["late_transfers"]] == [(False, "late")]
    assert b1["bubble"]["situation"] != "month_review"

    [le_mien] = etat(duo, duo.lea, LE_3_DECEMBRE)["late_transfers"]
    reponse = appelle_a(duo.lea, LE_3_DECEMBRE, ANNONCE, le_mien["id"], le_mien["version"])
    assert (reponse["status"], reponse["transfer"]["month"]) == ("ok", "2026-11")
    b1 = etat(duo, duo.sam, LE_3_DECEMBRE)
    assert (b1["late_transfers"], b1["bubble"]["situation"]) == ([], "month_review")


def test_avec_la_banque_un_virement_en_retard_annonce_se_lit_jusqu_a_son_arrivee(duo: Foyers) -> None:
    # Avec la banque, « C'est fait » ne vaut pas reçu : la ligne reste « Annoncé » jusqu'à son arrivée.
    commence_en_novembre(duo)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    ouvre(duo, "2026-12-01", "2026-12-01 08:00:00+01")
    annonce(duo, 2)

    lea = etat(duo, duo.lea, LE_3_DECEMBRE, banque=banque(37930))
    assert [(v["month"], v["person"]["is_me"], v["state"]) for v in lea["late_transfers"]] == [
        ("2026-11", True, "announced"),
        ("2026-11", False, "late"),
    ]
    sans_banque = etat(duo, duo.lea, LE_3_DECEMBRE)
    assert [(v["person"]["is_me"], v["state"]) for v in sans_banque["late_transfers"]] == [(False, "late")]

    recoit(duo, 2, "2026-12-02")
    lea = etat(duo, duo.lea, LE_3_DECEMBRE, banque=banque(37930))
    assert [(v["person"]["is_me"], v["state"]) for v in lea["late_transfers"]] == [(False, "late")]


def test_un_virement_recu_en_partie_reste_en_retard_le_mois_suivant(duo: Foyers) -> None:
    commence_en_novembre(duo)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    recoit(duo, 1, "2026-11-02")
    recoit(duo, 2, "2026-11-04", cents=10000)

    [en_retard] = etat(duo, duo.lea, LE_3_DECEMBRE)["late_transfers"]
    assert (en_retard["person"]["is_me"], en_retard["state"], en_retard["received"]["amount_cents"]) == (
        True, "partly_received", 10000)  # fmt: skip
