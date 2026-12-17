"""Le point du mois (C9a, spec Budget § 10) : quand il est dû, ce qu'il compte, ce qu'il propose à un manque.

Novembre : 1 462,40 € prévus (le vecteur et 400 € de courses) ; le point est lu le 1er décembre.
"""

from datetime import date, datetime
from typing import Any
from uuid import UUID

import pytest
from _budget_etat import annonce, etat, recoit
from _budget_foyers import Foyers, pose
from _budget_mois import admin_a, ouvre, prepare
from _budget_point import (
    DECEMBRE,
    JANVIER,
    LE_1ER_DECEMBRE_A_0_H,
    LE_1ER_DECEMBRE_A_7_H,
    LE_1ER_DECEMBRE_A_12_H,
    LE_30_NOVEMBRE_A_21_H,
    NOVEMBRE,
    banque,
    charge,
    commence_avec_les_courses,
    coussin,
    euros,
    lecture,
    les_virements_arrivent,
    lit,
    operation,
    passe_les_charges_fixes,
    valide,
)
from _fabrique import Fabrique

pytestmark = [pytest.mark.integration, pytest.mark.serie("tourne le calendrier de tous les foyers")]

CALENDRIER = "select private.budget_tourne_le_calendrier(%s)"


def calendrier(duo: Foyers, instant: str) -> dict[str, int]:
    with admin_a(duo, instant) as curseur:
        ligne = curseur.execute(CALENDRIER, (instant,)).fetchone()
    assert ligne is not None
    resultat: dict[str, int] = ligne[0]
    return resultat


def novembre_a_48_euros_de_plus(duo: Foyers) -> None:
    """Les charges fixes passent, pile ; les courses coûtent 448 € au lieu de 400 : il manque 48 €."""
    courses = commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -30000, "2026-11-07", genre="post", charge_id=courses)
    operation(duo, -14800, "2026-11-21", genre="post", charge_id=courses)


def instant(texte: str | None) -> datetime | None:
    return datetime.fromisoformat(texte) if texte else None


def resume(point: dict[str, Any]) -> tuple[Any, ...]:
    return (
        point["planned"]["amount_cents"],
        point["spent"]["amount_cents"],
        point["leftover"]["amount_cents"],
        point["shortfall"]["amount_cents"],
    )


def test_avec_la_banque_le_point_attend_la_lecture_du_matin_ou_midi(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    joint = banque(duo)
    lecture(duo, joint, LE_30_NOVEMBRE_A_21_H, genre="evening")

    assert lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_7_H) == {"status": "point_pas_encore_du"}
    assert etat(duo, duo.sam, LE_1ER_DECEMBRE_A_7_H)["review"]["state"] == "not_due"

    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    lu_le = instant(point["figures_read_at"])
    assert (point["status"], point["state"], lu_le, point["figures_outdated"]) == (
        "ok", "due", instant(LE_30_NOVEMBRE_A_21_H), True)  # fmt: skip
    revue = etat(duo, duo.sam, LE_1ER_DECEMBRE_A_12_H)["review"]
    assert (revue["state"], revue["month"], instant(revue["figures_read_at"])) == (
        "due", "2026-11", instant(LE_30_NOVEMBRE_A_21_H))  # fmt: skip


def test_la_lecture_du_matin_reussie_rend_le_point_du_avec_des_chiffres_a_jour(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    joint = banque(duo)
    lecture(duo, joint, "2026-12-01 06:00:00+01", issue="failed")
    assert lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_7_H)["status"] == "point_pas_encore_du"

    lecture(duo, joint, "2026-12-01 06:30:00+01", issue="partial")
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_7_H)
    assert (point["state"], instant(point["figures_read_at"]), point["figures_outdated"]) == (
        "due", instant("2026-12-01 06:30:00+01"), False)  # fmt: skip


def test_sans_banque_le_point_est_du_des_minuit_et_ne_date_pas_ses_chiffres(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    assert lit(duo, NOVEMBRE, "2026-11-30 23:59:00+01") == {"status": "point_pas_encore_du"}
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_0_H)
    assert (point["state"], point["figures_read_at"], point["figures_outdated"]) == ("due", None, False)


def test_une_banque_debranchee_ne_retient_pas_le_point(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    banque(duo, "expired")
    assert lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_0_H)["state"] == "due"


@pytest.mark.parametrize("mois", ["2026-10-01", "2026-11-15", JANVIER])
def test_un_mois_avant_le_debut_ou_sans_mois_est_introuvable(duo: Foyers, mois: str) -> None:
    commence_avec_les_courses(duo)
    assert lit(duo, mois, LE_1ER_DECEMBRE_A_12_H) == {"status": "point_introuvable"}


def test_le_mois_courant_n_a_pas_encore_de_point(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    assert lit(duo, DECEMBRE, LE_1ER_DECEMBRE_A_12_H) == {"status": "point_pas_encore_du"}


def test_le_point_ne_se_lit_que_dans_son_foyer(duo: Foyers, fabrique: Fabrique) -> None:
    commence_avec_les_courses(duo)
    ailleurs = fabrique.personne(fabrique.foyer()).id
    assert lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H, ailleurs) == {"status": "aucune_place"}


def test_un_manque_de_48_euros_propose_de_verser_plus_vers_janvier(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert resume(point) == (146240, 151040, 0, 4800)
    assert [
        (p["label"], p["planned"]["amount_cents"], p["spent"]["amount_cents"], p["gap"]["amount_cents"])
        for p in point["posts"]
    ] == [("Courses", 40000, 44800, 4800)]
    assert point["fixed"] == {"planned": euros(106240), "counted": euros(106240)}
    verser_plus = point["choices"]["pay_more"]
    assert verser_plus["target_month"] == "2027-01"
    assert [
        (p["seat_id"], p["slot"], p["amount"]["amount_cents"], p["person"]["is_me"])
        for p in verser_plus["shares"]
    ] == [
        (str(duo.place_sam), 1, 3200, True),
        (str(duo.place_lea), 2, 1700, False),
    ]
    assert point["choices"]["cover_from_cushion"] is False
    assert (point["decision"], point["validated_at"], point["to_sort_count"]) == (None, None, 0)


@pytest.mark.parametrize(("dans_le_coussin", "propose"), [(1000, False), (4740, False), (4800, True)])
def test_le_coussin_n_est_propose_que_s_il_couvre_le_manque(
    duo: Foyers, dans_le_coussin: int, propose: bool
) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, dans_le_coussin)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert (point["cushion"]["amount_cents"], point["choices"]["cover_from_cushion"]) == (
        dans_le_coussin,
        propose,
    )


def test_une_charge_trimestrielle_compte_pour_sa_mensualite_pas_pour_son_debit(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -24000, "2026-11-08", genre="fixed", charge_id=charge(duo, "charge-7"))
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert point["fixed"] == {"planned": euros(106240), "counted": euros(106240)}


def test_le_complement_d_un_poste_annuel_entre_dans_son_enveloppe_le_mois_de_l_echeance(duo: Foyers) -> None:
    # Posé en octobre, dû en novembre : 100 € de mensualité et 1 100 € de complément versés avec novembre.
    vacances = pose(duo, label="Vacances", natural_key="vacances", amount_cents=120000, nature="post",
                    period="year", due_month=11)  # fmt: skip
    courses = commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -40000, "2026-11-12", genre="post", charge_id=courses)
    operation(duo, -6621, "2026-11-20", genre="post", charge_id=vacances)
    postes = etat(duo, duo.sam, "2026-11-25 12:00:00+01")["posts"]
    en_cours = next(p for p in postes if p["label"] == "Vacances")
    assert (en_cours["planned"], en_cours["over_by"]) == (euros(120000), None)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert next(p for p in point["posts"] if p["label"] == "Vacances") == {
        "charge_id": str(vacances),
        "label": "Vacances",
        "planned": euros(120000),
        "spent": euros(6621),
        "gap": euros(6621 - 120000),
        "due_month": "2026-11",
    }
    # Le reste se dit à l'euro inférieur : 1 133 €.
    assert resume(point) == (146240 + 120000, 146240 + 6621, 113300, 0)


def test_un_poste_annuel_garde_sa_mensualite_les_mois_d_avant_son_echeance(duo: Foyers) -> None:
    # Vacances, 1 200 € par an dus en décembre : novembre en garde 100 €, et 30 € d'arrhes en sortent déjà.
    vacances = pose(duo, label="Vacances", natural_key="vacances", amount_cents=120000, nature="post",
                    period="year", due_month=12)  # fmt: skip
    commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -3000, "2026-11-20", genre="post", charge_id=vacances)
    b1 = etat(duo, duo.sam, "2026-11-25 12:00:00+01")
    assert next(p for p in b1["posts"] if p["label"] == "Vacances") == {
        "charge_id": str(vacances),
        "label": "Vacances",
        "planned": euros(10000),
        "spent": euros(3000),
        "over_by": None,
        "due_month": "2026-12",
    }
    gardes = b1["to_finish"]["reserved"]["items"]
    assert [(g["label"], g["due_month"], g["amount"]) for g in gardes if g["label"] == "Vacances"] == [
        ("Vacances", "2026-12", euros(7000))
    ]
    # Au point, la mensualité est mise de côté : elle ne revient pas au reste ; les arrhes compteront en
    # décembre.
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert next(p for p in point["posts"] if p["label"] == "Vacances") == {
        "charge_id": str(vacances),
        "label": "Vacances",
        "planned": euros(10000),
        "spent": euros(10000),
        "gap": euros(0),
        "due_month": "2026-12",
    }
    assert resume(point) == (146240 + 10000, 106240 + 10000, 40000, 0)


def test_le_mois_de_l_echeance_l_enveloppe_est_le_montant_entier_contre_tout_le_cycle(duo: Foyers) -> None:
    vacances = pose(duo, label="Vacances", natural_key="vacances", amount_cents=120000, nature="post",
                    period="year", due_month=12)  # fmt: skip
    commence_avec_les_courses(duo)
    operation(duo, -3000, "2026-11-20", genre="post", charge_id=vacances)
    ouvre(duo, DECEMBRE, LE_1ER_DECEMBRE_A_0_H)
    operation(duo, -125000, "2026-12-10", genre="post", charge_id=vacances)
    b1 = etat(duo, duo.sam, "2026-12-15 12:00:00+01")
    en_cours = next(p for p in b1["posts"] if p["label"] == "Vacances")
    assert (en_cours["planned"], en_cours["spent"], en_cours["over_by"], en_cours["due_month"]) == (
        euros(120000), euros(128000), euros(8000), "2026-12")  # fmt: skip
    assert "Vacances" not in [g["label"] for g in b1["to_finish"]["reserved"]["items"]]
    point = lit(duo, DECEMBRE, "2027-01-01 12:00:00+01")
    assert next(p for p in point["posts"] if p["label"] == "Vacances") == {
        "charge_id": str(vacances),
        "label": "Vacances",
        "planned": euros(120000),
        "spent": euros(128000),
        "gap": euros(8000),
        "due_month": "2026-12",
    }


def test_le_cycle_d_un_poste_annuel_ne_remonte_pas_avant_le_debut_du_budget(duo: Foyers) -> None:
    # Spec § 4, « Le premier mois » : le budget commence en novembre. Vacances, dus en juin, a un cycle
    # ouvert en juillet ; une dépense d'octobre, faite avant que rien ne soit gardé, ne sort pas de son
    # enveloppe de novembre.
    vacances = pose(duo, label="Vacances", natural_key="vacances", amount_cents=120000, nature="post",
                    period="year", due_month=6)  # fmt: skip
    commence_avec_les_courses(duo)
    operation(duo, -3000, "2026-10-15", genre="post", charge_id=vacances)

    en_octobre = etat(duo, duo.sam, "2026-10-25 12:00:00+02")["posts"]
    assert [p["spent"] for p in en_octobre if p["label"] == "Vacances"] == [euros(3000)]
    b1 = etat(duo, duo.sam, "2026-11-25 12:00:00+01")
    en_novembre = next(p for p in b1["posts"] if p["label"] == "Vacances")
    assert (en_novembre["planned"], en_novembre["spent"], en_novembre["due_month"]) == (
        euros(10000), euros(0), "2027-06")  # fmt: skip
    gardes = b1["to_finish"]["reserved"]["items"]
    assert [g["amount"] for g in gardes if g["label"] == "Vacances"] == [euros(10000)]


def test_un_poste_mensuel_n_a_pas_de_mois_d_echeance(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert [p["due_month"] for p in point["posts"]] == [None]
    assert [p["due_month"] for p in etat(duo, duo.sam, "2026-11-25 12:00:00+01")["posts"]] == [None]


def test_avec_la_banque_une_charge_mensuelle_qui_n_est_pas_passee_ne_compte_pas(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    lecture(duo, banque(duo), LE_1ER_DECEMBRE_A_7_H)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    # Seule la copropriété compte (sa mensualité) ; rien n'est passé sur le compte.
    assert point["fixed"] == {"planned": euros(106240), "counted": euros(8000)}
    assert resume(point) == (146240, 8000, 138200, 0)


def test_sans_banque_les_charges_fixes_sont_comptees_payees(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert point["fixed"] == {"planned": euros(106240), "counted": euros(106240)}


def test_pile_sans_reste_ni_manque(duo: Foyers) -> None:
    courses = commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -40000, "2026-11-12", genre="post", charge_id=courses)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert resume(point) == (146240, 146240, 0, 0)
    assert point["choices"] == {"pay_more": None, "cover_from_cushion": False}


def test_un_remboursement_ou_une_avance_comptent_dans_leur_poste(duo: Foyers) -> None:
    courses = commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -45000, "2026-11-12", genre="post", charge_id=courses)
    duo.admin.execute(
        "with a as (insert into public.budget_advance (id, household_id, payer_seat_id, incurred_on,"
        " counted_month, mode, state, total_cents)"
        " values (gen_random_uuid(), %s, %s, '2026-11-14', %s, 'reimburse', 'confirmed', 2500) returning id)"
        " insert into public.budget_advance_line (advance_id, position, kind, charge_id, label, amount_cents)"
        " select id, 1, 'post', %s, 'Courses', 2500 from a",
        (duo.a, duo.place_lea, NOVEMBRE, courses),
    )
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert [(p["spent"]["amount_cents"], p["gap"]["amount_cents"]) for p in point["posts"]] == [(47500, 7500)]


def test_les_autres_depenses_et_les_operations_perso_ou_hors_mois(duo: Foyers) -> None:
    courses = commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -1990, "2026-11-09", genre="other")
    operation(duo, -9000, "2026-11-10", genre="other", titulaire=duo.lea)
    operation(duo, -5000, "2026-11-11", genre="post", charge_id=courses, etat="proposed")
    operation(duo, -7000, "2026-12-01", genre="post", charge_id=courses)
    operation(duo, -3000, "2026-11-13", genre="not_shared")
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert point["other"]["amount_cents"] == 1990
    assert [p["spent"]["amount_cents"] for p in point["posts"]] == [0]
    assert point["spent"]["amount_cents"] == 106240 + 1990
    # Le point renvoie vers ce qui reste à ranger dans le mois ; une opération perso n'y est pas.
    assert point["to_sort_count"] == 1


def test_un_poste_retire_du_budget_mais_depense_reste_au_point(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    cadeaux = pose(
        duo, label="Cadeaux", code="gifts", amount_cents=5000, natural_key="cadeaux", nature="post", theme=6
    )
    operation(duo, -2000, "2026-11-20", genre="post", charge_id=cadeaux)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert [
        (p["label"], p["planned"]["amount_cents"], p["spent"]["amount_cents"]) for p in point["posts"]
    ] == [
        ("Courses", 40000, 0),
        ("Cadeaux", 0, 2000),
    ]


def test_le_calendrier_ouvre_le_point_une_fois_et_le_coussin_se_dit_au_centime(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    assert calendrier(duo, "2026-11-30 23:00:00+01")["reviews"] == 0
    assert calendrier(duo, LE_1ER_DECEMBRE_A_0_H) == {"prepared": 0, "opened": 1, "reviews": 1, "failed": 0}
    assert calendrier(duo, LE_1ER_DECEMBRE_A_7_H)["reviews"] == 0
    ouvert = duo.admin.execute(
        "select opened_at, validated_at, version from public.budget_review"
        " where household_id = %s and month = %s",
        (duo.a, NOVEMBRE),
    ).fetchall()
    assert ouvert == [(instant(LE_1ER_DECEMBRE_A_0_H), None, 1)]
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert (point["cushion"]["amount_cents"], point["version"]) == (60, 1)


def test_le_calendrier_attend_la_lecture_du_matin_pour_ouvrir_le_point(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    joint = banque(duo)
    assert calendrier(duo, LE_1ER_DECEMBRE_A_0_H)["reviews"] == 0
    lecture(duo, joint, "2026-12-01 06:10:00+01")
    assert calendrier(duo, LE_1ER_DECEMBRE_A_7_H)["reviews"] == 1


def test_un_point_valide_est_fait_et_l_operation_arrivee_apres_compte_dans_le_mois_ouvert(
    duo: Foyers,
) -> None:
    commence_avec_les_courses(duo)
    compte = "select private.budget_mois_compte(%s, '2026-11-30')"
    assert duo.admin.execute(compte, (duo.a,)).fetchone() == (date(2026, 11, 1),)
    valide(duo)
    assert duo.admin.execute(compte, (duo.a,)).fetchone() == (date(2026, 12, 1),)
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
    assert (point["state"], point["validated_by"]["is_me"]) == ("done", True)
    assert lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H, duo.lea)["validated_by"]["is_me"] is False
    revue = etat(duo, duo.lea, LE_1ER_DECEMBRE_A_12_H)["review"]
    assert (revue["state"], revue["month"]) == ("done", "2026-11")


def test_deux_mois_a_boucler(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    les_virements_arrivent(duo)
    with admin_a(duo, "2026-12-01 08:00:00+01") as curseur:
        curseur.execute(
            "select private.budget_ouvre_le_mois(%s, %s, %s)", (duo.a, DECEMBRE, "2026-12-01 08:00:00+01")
        )
    prepare(duo, JANVIER, "2026-12-29 00:00:00+01")
    instant = "2027-01-01 12:00:00+01"
    revue = etat(duo, duo.sam, instant)["review"]
    assert (revue["state"], revue["month"]) == ("due", "2026-11")
    assert etat(duo, duo.sam, instant)["bubble"]["months"] == 2
    valide(duo)
    assert etat(duo, duo.sam, instant)["review"]["month"] == "2026-12"


def test_le_point_dit_la_decision_prise_et_par_qui(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    with admin_a(duo, LE_1ER_DECEMBRE_A_12_H) as curseur:
        curseur.execute(
            "insert into public.budget_review (household_id, month, opened_at, decision, decision_cents,"
            " decided_by_seat_id) values (%s, %s, now(), 'cover_from_cushion', 4800, %s)",
            (duo.a, NOVEMBRE, duo.place_lea),
        )
    decision = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)["decision"]
    assert (decision["choice"], decision["amount"]["amount_cents"], decision["decided_by"]["is_me"]) == (
        "cover_from_cushion", 4800, False)  # fmt: skip
    assert (decision["proposal_id"], decision["proposal_state"]) == (None, None)


# ── Le virement qui manque (spec § 4 : le point attend qu'il arrive) ────────────────────────────────


def manquants(duo: Foyers, personne: UUID) -> list[tuple[bool, dict[str, Any]]]:
    """Les virements de novembre qui manquent au point, lu par `personne` : (le sien, ce qui manque)."""
    point = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H, personne)
    return [(manque["person"]["is_me"], manque["amount"]) for manque in point["missing_transfers"]]


def test_avec_la_banque_le_point_dit_ce_qui_manque_de_chaque_virement_pas_recu(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    joint = banque(duo)
    lecture(duo, joint, LE_1ER_DECEMBRE_A_7_H)
    recoit(duo, 1, "2026-11-02")
    annonce(duo, 2)
    recoit(duo, 2, "2026-11-04", cents=20000)

    assert manquants(duo, duo.lea) == [(True, euros(31200))]
    assert manquants(duo, duo.sam) == [(False, euros(31200))]
    recoit(duo, 2, "2026-11-04")
    assert manquants(duo, duo.lea) == []


def test_sans_banque_un_virement_annonce_tient_lieu_de_recu_au_point(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    annonce(duo, 2)

    assert manquants(duo, duo.sam) == [(True, euros(95100))]
