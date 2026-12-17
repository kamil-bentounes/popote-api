"""« Pour finir le mois » dans l'état du Budget (0169) : les nombres de la spec, le début du mois."""

import pytest
from _budget_etat import (
    OCTOBRE_15,
    OCTOBRE_20,
    VENDREDI_13,
    annonce,
    banque,
    commence_en_novembre,
    etat,
    recoit,
    voit,
    voit_les_charges_mensuelles,
)
from _budget_foyers import Foyers, pose
from _budget_mois import NOVEMBRE_15, NOVEMBRE_20, admin_a, ouvre, pose_et_accepte, prepare

pytestmark = pytest.mark.integration

LE_3_NOVEMBRE = "2026-11-03 10:00:00+01"
LE_6_NOVEMBRE = "2026-11-06 10:00:00+01"
LE_3_DECEMBRE = "2026-12-03 10:00:00+01"
COUVERT = "both_received_covered"


def montant(valeur: dict[str, object] | None) -> int | None:
    return None if valeur is None else int(valeur["amount_cents"])  # type: ignore[call-overload]


# ── « Pour finir le mois » : les nombres de la spec ────────────────────────────────────────────────────


def test_vendredi_13_il_reste_299_euros_soit_16_par_jour(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    b1 = etat(duo, duo.sam, VENDREDI_13, banque=banque(37930))
    bloc = b1["to_finish"]
    assert (bloc["mode"], bloc["state"], b1["days_left"]) == ("finish", "ok", 18)
    assert (montant(bloc["amount"]), montant(bloc["per_day"]), montant(bloc["balance"])) == (
        29900,
        1600,
        37930,
    )
    assert montant(bloc["reserved"]["total"]) == 8000
    assert [(i["label"], i["due_month"]) for i in bloc["reserved"]["items"]] == [("Charge 7", "2027-01")]
    assert b1["tile"] == {"state": "transfer_due", "amount_cents": 69100, "late": True}


def test_une_charge_non_vue_est_reservee_une_seule_fois_et_le_coussin_est_retranche(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo, sauf=("Charge 5",))
    duo.admin.execute(
        "insert into public.budget_cushion (household_id, month, kind, delta_cents)"
        " values (%s, '2026-11-01', 'leftover', 60)",
        (duo.a,),
    )
    bloc = etat(duo, duo.sam, VENDREDI_13, banque=banque(37930))["to_finish"]
    # 37 930 - (8 000 + 2 500) - 60 = 27 370 : 273 € ; 273 / 18 jours = 15 €.
    assert (montant(bloc["amount"]), montant(bloc["per_day"]), montant(bloc["cushion"])) == (27300, 1500, 60)
    assert montant(bloc["reserved"]["total"]) == 10500


def test_une_charge_posee_en_cours_de_cycle_ne_garde_que_les_mois_collectes(duo: Foyers) -> None:
    # Spec § 4 : posée en cours de cycle, elle n'a pas tout son gardé ; le joint n'a reçu que les mensualités
    # versées depuis le début des virements (novembre), pas celles des mois écoulés depuis septembre.
    pose(duo, label="Impôts", natural_key="impots", amount_cents=144000, period="year", due_month=9)
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)

    def reserves(quand: str) -> list[tuple[str, int]]:
        items = etat(duo, duo.sam, quand, banque=banque(300000))["to_finish"]["reserved"]["items"]
        return [(i["label"], montant(i["amount"])) for i in items if i["label"] in {"Charge 7", "Impôts"}]

    assert reserves(VENDREDI_13) == [("Charge 7", 8000), ("Impôts", 12000)]

    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    ouvre(duo, "2026-12-01", "2026-12-01 08:00:00+01")
    assert reserves("2026-12-11 21:00:00+01") == [("Charge 7", 16000), ("Impôts", 24000)]
    figee = duo.admin.execute(
        "select l.reserve_cents from public.budget_month_line l"
        " join public.budget_month m on m.id = l.month_id"
        " where m.household_id = %s and m.month = '2026-12-01' and l.label = 'Impôts'",
        (duo.a,),
    ).fetchone()
    assert figee == (24000,)


def test_une_charge_vue_sur_le_joint_validee_ou_encore_estimee_n_est_plus_reservee(duo: Foyers) -> None:
    # Spec § 4 : vue, validée ou encore « estimée », sa réserve est nulle ; le solde lu l'a déjà retranchée.
    commence_en_novembre(duo)
    voit(duo, "Charge 0", "Charge 1", "Charge 2")
    voit(duo, "Charge 3", "Charge 4", "Charge 6", etat_operation="proposed")
    voit(duo, "Charge 5", le="2026-10-28")
    b1 = etat(duo, duo.sam, VENDREDI_13, banque=banque(37930))
    bloc = b1["to_finish"]
    # Charge 5, passée en octobre, est due en novembre (2 500) ; la copropriété garde 80 €.
    assert montant(bloc["reserved"]["total"]) == 2500 + 8000
    assert montant(bloc["amount"]) == 27400
    # « Passées » ne compte que les validées (§ 6).
    assert (b1["fixed"]["passed"], b1["fixed"]["total"]) == (3, 7)


def test_les_debits_en_attente_sont_retranches_une_fois(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    bloc = etat(duo, duo.sam, VENDREDI_13, banque=banque(37930, en_attente=3000))["to_finish"]
    assert (montant(bloc["amount"]), montant(bloc["pending_debit"])) == (26900, 3000)


def test_un_solde_negatif_dit_ce_qui_manque_sans_montant_par_jour(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    voit(duo, "Charge 7")
    b1 = etat(duo, duo.sam, VENDREDI_13, banque=banque(-4150))
    assert (b1["to_finish"]["state"], montant(b1["to_finish"]["amount"]), b1["to_finish"]["per_day"]) == (
        "negative",
        -4200,
        None,
    )
    assert montant(b1["to_finish"]["reserved"]["total"]) == 0


def test_une_charge_fixe_en_attente_chez_la_banque_a_une_reserve_de_zero(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo, sauf=("Charge 2",))
    identifiant = duo.admin.execute(
        "select id from public.budget_charge where household_id = %s and label = 'Charge 2'", (duo.a,)
    ).fetchone()
    assert identifiant is not None
    en_attente = banque(37930)
    en_attente["reading"]["pending_charge_ids"] = [str(identifiant[0])]
    assert montant(etat(duo, duo.sam, VENDREDI_13, banque=en_attente)["to_finish"]["amount"]) == 29900
    sans = banque(37930)
    assert montant(etat(duo, duo.sam, VENDREDI_13, banque=sans)["to_finish"]["amount"]) == 29900 - 6000


def test_sans_banque_le_solde_part_des_virements_annonces_et_du_gardé_reporté(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    annonce(duo, 1)
    recoit(duo, 2, "2026-11-03")
    with admin_a(duo, VENDREDI_13) as curseur:
        curseur.execute(
            "insert into public.budget_month (household_id, month) values (%s, '2026-10-01')", (duo.a,)
        )
        curseur.execute(
            "insert into public.budget_month_line (month_id, charge_id, label, amount_cents, monthly_cents,"
            " nature, period, due_month) select m.id, c.id, c.label, 24000, 8000, 'fixed', 'quarter', 2"
            " from public.budget_month m, public.budget_charge c"
            " where m.household_id = %s and m.month = '2026-10-01'"
            " and c.household_id = m.household_id and c.label = 'Charge 7'",
            (duo.a,),
        )
        curseur.execute(
            "insert into public.budget_cushion (household_id, month, kind, delta_cents)"
            " values (%s, '2026-10-01', 'leftover', 60)",
            (duo.a,),
        )
    bloc = etat(duo, duo.sam, VENDREDI_13)["to_finish"]
    assert bloc["balance_kind"] == "estimated"
    # Octobre, premier mois suivi, n'a reçu que sa mensualité de Charge 7 : c'est elle qui est reportée,
    # pas les deux mois écoulés depuis l'échéance d'août.
    assert montant(bloc["balance"]) == 69100 + 37200 + 8000 + 60
    # Sans banque, la réserve et le coussin du mois sont retranchés comme avec la banque.
    assert montant(bloc["cushion"]) == 60
    assert bloc["read_state"] == "none"


def test_le_gardé_d_un_poste_annuel_est_retranché_comme_celui_d_une_charge(duo: Foyers) -> None:
    # Spec § 4 : Vacances, 1 200 € par an dus en décembre, garde sa mensualité de novembre (100 €).
    pose(duo, label="Vacances", natural_key="vacances", amount_cents=120000, nature="post", period="year",
         due_month=12)  # fmt: skip
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    bloc = etat(duo, duo.sam, VENDREDI_13, banque=banque(37930))["to_finish"]
    assert montant(bloc["reserved"]["total"]) == 8000 + 10000
    # 37 930 - 18 000 = 19 930 : 199 € ; 199 / 18 jours = 11 €.
    assert (montant(bloc["amount"]), montant(bloc["per_day"])) == (19900, 1100)


def test_sans_banque_le_gardé_reporté_compte_celui_d_un_poste_annuel(duo: Foyers) -> None:
    pose(duo, label="Vacances", natural_key="vacances", amount_cents=120000, nature="post", period="year",
         due_month=12)  # fmt: skip
    commence_en_novembre(duo)
    recoit(duo, 1, "2026-11-02")
    with admin_a(duo, VENDREDI_13) as curseur:
        curseur.execute(
            "insert into public.budget_month (household_id, month) values (%s, '2026-10-01')", (duo.a,)
        )
        curseur.execute(
            "insert into public.budget_month_line (month_id, charge_id, label, amount_cents, monthly_cents,"
            " nature, period, due_month) select m.id, c.id, c.label, 120000, 10000, 'post', 'year', 12"
            " from public.budget_month m, public.budget_charge c"
            " where m.household_id = %s and m.month = '2026-10-01'"
            " and c.household_id = m.household_id and c.label = 'Vacances'",
            (duo.a,),
        )
    transferts = etat(duo, duo.sam, VENDREDI_13)
    recu = montant(transferts["transfers"][0]["received"])
    # La mensualité d'octobre de Vacances est restée sur le joint : elle est reportée avec le virement reçu.
    assert montant(transferts["to_finish"]["balance"]) == recu + 10000


def test_sans_banque_le_solde_ne_compte_pas_un_virement_en_retard_avant_son_annonce(duo: Foyers) -> None:
    # Les virements de novembre ne sont jamais arrivés : le 3 décembre, le joint n'a pas cet argent (§ 4).
    commence_en_novembre(duo)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    ouvre(duo, "2026-12-01", "2026-12-01 08:00:00+01")
    b1 = etat(duo, duo.sam, LE_3_DECEMBRE)
    sam, lea = (int(v["amount"]["amount_cents"]) for v in b1["late_transfers"])
    sans_les_retards = montant(b1["to_finish"]["balance"])
    assert sans_les_retards is not None

    annonce(duo, 2)
    assert montant(etat(duo, duo.sam, LE_3_DECEMBRE)["to_finish"]["balance"]) == sans_les_retards + lea
    annonce(duo, 1)
    assert montant(etat(duo, duo.sam, LE_3_DECEMBRE)["to_finish"]["balance"]) == sans_les_retards + lea + sam


def test_sans_banque_et_sans_virement_le_bloc_n_a_pas_encore_de_solde(duo: Foyers) -> None:
    pose_et_accepte(duo, OCTOBRE_15, OCTOBRE_20)
    b1 = etat(duo, duo.sam, VENDREDI_13)
    assert b1["to_finish"]["state"] == "no_balance_yet" and b1["to_finish"]["amount"] is None


# ── Le début du mois, les quatre variantes ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("instant", "recus", "mode", "note", "somme"),
    [
        (LE_3_NOVEMBRE, [], "on_account", "awaiting_both_transfers", 0),
        (LE_3_NOVEMBRE, [(1, "2026-11-02")], "on_account", "missing_other_transfer", 69100),
        (LE_3_NOVEMBRE, [(2, "2026-11-02")], "on_account", "other_paid_missing_mine", 37200),
        (LE_3_NOVEMBRE, [(1, "2026-11-02"), (2, "2026-11-03")], "whole_month", COUVERT, 106300),
        (LE_3_NOVEMBRE, [(1, "2026-11-02"), (2, "2026-11-02")], "finish", None, None),
        ("2026-11-01 09:00:00+01", [(1, "2026-10-30"), (2, "2026-10-31")], "whole_month", COUVERT, 106300),
        ("2026-11-02 09:00:00+01", [(1, "2026-10-30"), (2, "2026-10-31")], "finish", None, None),
        # « Pour finir novembre » revenu, un virement qui manque se dit encore (§ 6).
        (LE_6_NOVEMBRE, [], "finish", "awaiting_both_transfers", None),
        (LE_6_NOVEMBRE, [(1, "2026-11-02")], "finish", "missing_other_transfer", None),
        (LE_6_NOVEMBRE, [(2, "2026-11-02")], "finish", "other_paid_missing_mine", None),
        (LE_6_NOVEMBRE, [(1, "2026-11-02"), (2, "2026-11-04")], "finish", None, None),
    ],
)  # fmt: skip
def test_la_variante_du_debut_du_mois_va_du_1er_au_5_avec_une_banque(
    duo: Foyers, instant: str, recus: list[tuple[int, str]], mode: str, note: str | None, somme: int | None
) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    for place, jour in recus:
        recoit(duo, place, jour)
    bloc = etat(duo, duo.sam, instant, banque=banque(37930))["to_finish"]
    assert (bloc["mode"], bloc["note"]) == (mode, note)
    if somme is not None:
        assert montant(bloc["amount"]) == somme and bloc["per_day"] is None


def test_la_variante_du_debut_du_mois_n_existe_pas_sans_banque(duo: Foyers) -> None:
    commence_en_novembre(duo)
    recoit(duo, 1, "2026-11-02")
    bloc = etat(duo, duo.sam, LE_3_NOVEMBRE)["to_finish"]
    assert (bloc["mode"], bloc["note"]) == ("finish", "missing_other_transfer")


def test_un_virement_recu_en_partie_manque_encore(duo: Foyers) -> None:
    commence_en_novembre(duo)
    recoit(duo, 1, "2026-11-02")
    recoit(duo, 2, "2026-11-03", cents=20000)
    bloc = etat(duo, duo.sam, LE_6_NOVEMBRE, banque=banque(37930))["to_finish"]
    assert (bloc["mode"], bloc["note"]) == ("finish", "missing_other_transfer")


def test_budget_pose_mais_pas_commence_aucun_montant(duo: Foyers) -> None:
    pose_et_accepte(duo, NOVEMBRE_15, NOVEMBRE_20)
    b1 = etat(duo, duo.sam, VENDREDI_13, banque=banque(37930))
    bloc = b1["to_finish"]
    assert (bloc["mode"], bloc["starts_on"], bloc["amount"], bloc["per_day"]) == (
        "not_started",
        "2026-12-01",
        None,
        None,
    )
    assert b1["setup"]["started"] is False and b1["transfers"] == []
    assert b1["tile"] == {"state": "not_started", "starts_on": "2026-12-01"}
    assert b1["bubble"]["situation"] == "all_sorted"
