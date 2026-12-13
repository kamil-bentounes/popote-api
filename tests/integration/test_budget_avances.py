"""Dépenses en liquide et avances (0212, spec Budget § 9 ; D24, D28) : ce qu'on a payé pour le foyer.

Le budget du vecteur (Sam 691 €, Léa 372 €) commence en novembre ; on joue le vendredi 13 novembre. Une avance
se retire du prochain virement de la place qui l'a payée : le premier qui n'est ni annoncé ni reçu (D24).
"""

from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_etat import VENDREDI_13, annonce, commence_en_novembre, etat, recoit, sans_virement_en_retard
from _budget_foyers import Foyers, appelle_a, comme, pose
from _budget_mois import LE_29_A_ZERO_HEURE, prepare, transferts
from _fabrique import Fabrique
from psycopg import errors
from psycopg.types.json import Jsonb

from popote_api.schemas.budget_etat import DoublePaiement

pytestmark = pytest.mark.integration

NOTE = "select public.budget_note_une_avance(%s, %s, %s, %s, %s)"
DEPENSE = "select public.budget_note_une_depense(%s, %s, %s, %s, %s)"
CONFIRME = "select public.budget_confirme_une_avance(%s)"
ANNULE = "select public.budget_annule_une_avance(%s)"
REGLE = "select public.budget_regle_une_avance(%s, %s, %s)"
REMBOURSE = "select public.budget_rembourse_une_avance(%s)"
PREVUS = "select public.budget_virements_prevus(%s)"
TRANCHE = "select public.budget_tranche_un_double_paiement(%s, %s, %s)"
ETIQUETTE = "select public.budget_etiquette_une_operation(%s, %s, %s, %s, %s)"
NOVEMBRE, DECEMBRE, JANVIER, FEVRIER = "2026-11-01", "2026-12-01", "2027-01-01", "2027-02-01"
LE_30_NOVEMBRE = "2026-11-30 10:00:00+01"
LE_29_DECEMBRE = "2026-12-29 00:00:00+01"
LE_10_JANVIER = "2027-01-10 10:00:00+01"
LE_29_JANVIER = "2027-01-29 00:00:00+01"
POINT_DE_NOVEMBRE_VALIDE = (
    "create or replace function private.budget_point_valide(p_foyer uuid, p_mois date) returns boolean"
    " language sql stable set search_path = '' as $$ select p_mois = '2026-11-01' $$"
)


@pytest.fixture
def novembre(duo: Foyers) -> Foyers:
    """Novembre ouvert ; une charge « Courses » (500 €) où 325 € sont déjà passés sur le joint."""
    commence_en_novembre(duo)
    courses = pose(
        duo,
        label="Courses",
        code="groceries",
        amount_cents=50000,
        natural_key="courses",
        nature="post",
        theme=4,
    )
    operation(duo, courses, "post", -32500, "2026-11-08", "validated")
    return duo


@pytest.fixture
def paye(novembre: Foyers) -> Foyers:
    """Les deux virements de novembre sont reçus : le prochain de chacun est celui de décembre."""
    sans_virement_en_retard(novembre)
    return novembre


def charge(duo: Foyers, cle: str) -> UUID:
    ligne = duo.admin.execute(
        "select id from public.budget_charge where household_id = %s and natural_key = %s", (duo.a, cle)
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def operation(duo: Foyers, charge_id: UUID, genre: str, centimes: int, le: str, etat_: str) -> None:
    """Une opération du joint rangée sur la charge (validée, ou proposée par le classement)."""
    duo.admin.execute(
        "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key, state,"
        " label_kind, charge_id, counted_month, estimated)"
        " values (%s, %s, %s, 'CB', %s, %s, %s, %s, date_trunc('month', %s::date), %s)",
        (duo.a, le, centimes, uuid4().bytes * 2, etat_, genre, charge_id, le, etat_ == "proposed"),
    )


def ligne(genre: str, charge_id: UUID, centimes: int) -> dict[str, Any]:
    return {"kind": genre, "charge_id": str(charge_id), "amount_cents": centimes}


def note(
    duo: Foyers,
    qui: UUID,
    place: UUID,
    lignes: list[dict[str, Any]],
    *,
    mode: str = "deduct",
    le: str = "2026-11-13",
    instant: str = VENDREDI_13,
    bloc: UUID | None = None,
) -> dict[str, Any]:
    return appelle_a(qui, instant, NOTE, bloc or uuid4(), place, le, Jsonb(lignes), mode)


def trois_charges(duo: Foyers) -> list[dict[str, Any]]:
    """Électricité 60 €, Internet 30 €, Assurance habitation 12,40 € : 102,40 €."""
    return [
        ligne("fixed", charge(duo, "charge-2"), 6000),
        ligne("fixed", charge(duo, "charge-3"), 3000),
        ligne("fixed", charge(duo, "charge-4"), 1240),
    ]


def prevus(duo: Foyers, mois: str, instant: str = VENDREDI_13) -> list[int]:
    """Les montants du mois, par place (Sam, Léa) : préparés, sinon prévus."""
    return [t["amount_cents"] for t in appelle_a(duo.sam, instant, PREVUS, mois)["transfers"]]


def depense_par_poste(duo: Foyers, mois: str = NOVEMBRE) -> dict[str, int]:
    ligne_ = duo.admin.execute(
        "select private.budget_etat_operations(%s, %s, %s)", (duo.a, duo.sam, mois)
    ).fetchone()
    assert ligne_ is not None
    return dict(ligne_[0]["spent_by_post"])


def avances(duo: Foyers, personne: UUID, mois: str = NOVEMBRE) -> dict[str, Any]:
    ligne_ = duo.admin.execute(
        "select private.budget_etat_avances(%s, %s, %s)", (duo.a, personne, mois)
    ).fetchone()
    assert ligne_ is not None
    return dict(ligne_[0])


def avance(duo: Foyers, identifiant: Any) -> tuple[Any, ...]:
    """État, mode, mois de déduction, total, version."""
    ligne_ = duo.admin.execute(
        "select state, mode, deduct_month::text, total_cents, version from public.budget_advance"
        " where id = %s",
        (identifiant,),
    ).fetchone()
    assert ligne_ is not None
    return tuple(ligne_)


def appelle_point_valide(duo: Foyers, personne: UUID, texte: str, *parametres: Any) -> dict[str, Any]:
    """Comme la personne, le point de novembre validé : la transaction est annulée ensuite, rien ne reste."""
    with comme(duo.admin, personne) as curseur:
        curseur.execute(POINT_DE_NOVEMBRE_VALIDE)
        curseur.execute("select set_config('popote.maintenant', %s, true)", (VENDREDI_13,))
        curseur.execute("set local role authenticated")
        resultat = curseur.execute(texte, parametres).fetchone()
    assert resultat is not None
    return dict(resultat[0])


# ── noter ───────────────────────────────────────────────────────────────────────────────────────────


def test_une_depense_en_liquide_compte_dans_son_poste_et_baisse_le_virement_suivant(paye: Foyers) -> None:
    courses = charge(paye, "courses")
    assert depense_par_poste(paye)[str(courses)] == 32500
    resultat = appelle_a(paye.sam, VENDREDI_13, DEPENSE, uuid4(), paye.place_sam, "2026-11-13", courses, 2000)
    assert (resultat["status"], resultat["state"], resultat["deduct_month"], resultat["total_cents"]) == (
        "ok",
        "confirmed",
        DECEMBRE,
        2000,
    )
    assert depense_par_poste(paye)[str(courses)] == 34500
    assert prevus(paye, DECEMBRE) == [67100, 37200]


def test_trois_charges_avancees_sont_passees_et_baissent_decembre(paye: Foyers) -> None:
    resultat = note(paye, paye.sam, paye.place_sam, trois_charges(paye))
    assert (resultat["status"], resultat["total_cents"]) == ("ok", 10240)
    assert prevus(paye, DECEMBRE) == [58860, 37200]
    b1 = etat(paye, paye.sam, VENDREDI_13)
    avancees = {charge(paye, f"charge-{rang}") for rang in (2, 3, 4)}
    assert {UUID(i["charge_id"]) for i in b1["fixed"]["items"] if i["passed"]} >= avancees
    carte = b1["advances"]
    assert [
        (
            c["person"]["is_me"],
            c["advanced"]["amount_cents"],
            c["next_month"],
            c["next_transfer"]["amount_cents"],
        )
        for c in carte
    ] == [(True, 10240, "2026-12", 58860)]
    assert etat(paye, paye.lea, VENDREDI_13)["advances"][0]["person"]["is_me"] is False


def test_rejouer_le_meme_bloc_ne_note_qu_une_avance(paye: Foyers) -> None:
    bloc = uuid4()
    premier = note(paye, paye.sam, paye.place_sam, trois_charges(paye), bloc=bloc)
    second = note(paye, paye.sam, paye.place_sam, trois_charges(paye), bloc=bloc)
    assert second == premier
    assert paye.admin.execute(
        "select count(*) from public.budget_advance where household_id = %s", (paye.a,)
    ).fetchone() == (1,)
    assert prevus(paye, DECEMBRE) == [58860, 37200]


def test_une_avance_plus_grande_que_le_virement_le_met_a_zero_et_reporte_le_reste(paye: Foyers) -> None:
    prepare(paye, DECEMBRE, LE_29_A_ZERO_HEURE)
    courses = charge(paye, "courses")
    resultat = note(
        paye,
        paye.sam,
        paye.place_sam,
        [ligne("post", courses, 80000)],
        le="2026-11-30",
        instant=LE_30_NOVEMBRE,
    )
    assert (resultat["status"], resultat["deduct_month"]) == ("ok", DECEMBRE)
    # Place, part, manque, ajustement, avances, report reçu, montant, report donné, reçu le.
    assert transferts(paye, DECEMBRE)[0] == (1, 69100, 0, 0, 80000, 0, 0, 10900, None)
    janvier = appelle_a(paye.sam, LE_30_NOVEMBRE, PREVUS, JANVIER)["transfers"][0]
    assert janvier["carry_in_cents"] == 10900


@pytest.mark.parametrize("etat_", ["validated", "proposed"])
def test_une_charge_deja_passee_sur_le_joint_n_est_pas_notee(paye: Foyers, etat_: str) -> None:
    operation(paye, charge(paye, "charge-3"), "fixed", -3000, "2026-11-10", etat_)
    resultat = note(paye, paye.sam, paye.place_sam, trois_charges(paye))
    assert resultat == {"status": "deja_passee", "line": 2, "op_date": "2026-11-10"}
    assert paye.admin.execute(
        "select count(*) from public.budget_advance where household_id = %s", (paye.a,)
    ).fetchone() == (0,)
    assert prevus(paye, DECEMBRE) == [69100, 37200]


def test_une_charge_ne_s_avance_qu_une_fois_par_mois(paye: Foyers) -> None:
    assert note(paye, paye.sam, paye.place_sam, trois_charges(paye)[:1])["status"] == "ok"
    deuxieme = note(paye, paye.lea, paye.place_lea, trois_charges(paye)[:1])
    assert deuxieme == {"status": "deja_avancee", "line": 1}
    assert prevus(paye, DECEMBRE) == [63100, 37200]


@pytest.mark.parametrize(
    ("lignes", "mode", "le", "attendu"),
    [
        ("vide", "deduct", "2026-11-13", "parametre_invalide"),
        ("pas_un_uuid", "deduct", "2026-11-13", "parametre_invalide"),
        ("sorte_inconnue", "deduct", "2026-11-13", "parametre_invalide"),
        ("zero", "deduct", "2026-11-13", "parametre_invalide"),
        ("onze", "deduct", "2026-11-13", "parametre_invalide"),
        ("doublon", "deduct", "2026-11-13", "parametre_invalide"),
        ("une", "gift", "2026-11-13", "parametre_invalide"),
        ("une", "deduct", "2026-11-14", "date_invalide"),
        ("une", "deduct", "2026-09-30", "date_invalide"),
        ("poste_sur_fixe", "deduct", "2026-11-13", "charge_invalide"),
        ("inconnue", "deduct", "2026-11-13", "charge_invalide"),
    ],
)  # fmt: skip
def test_un_bloc_mal_forme_ou_hors_suivi_est_refuse_sans_rien_ecrire(
    paye: Foyers, lignes: str, mode: str, le: str, attendu: str
) -> None:
    electricite = charge(paye, "charge-2")
    bloc = {
        "vide": [],
        "pas_un_uuid": [{"kind": "fixed", "charge_id": "pas-un-uuid", "amount_cents": 100}],
        "sorte_inconnue": [ligne("other", electricite, 100)],
        "zero": [ligne("fixed", electricite, 0)],
        "onze": [ligne("post", uuid4(), 100) for _ in range(11)],
        "doublon": [ligne("fixed", electricite, 100), ligne("fixed", electricite, 200)],
        "une": [ligne("fixed", electricite, 100)],
        "poste_sur_fixe": [ligne("post", electricite, 100)],
        "inconnue": [ligne("post", uuid4(), 100)],
    }[lignes]
    assert note(paye, paye.sam, paye.place_sam, bloc, mode=mode, le=le)["status"] == attendu
    assert paye.admin.execute(
        "select count(*) from public.budget_advance where household_id = %s", (paye.a,)
    ).fetchone() == (0,)


def test_une_place_d_un_autre_foyer_est_introuvable(paye: Foyers, fabrique: Fabrique) -> None:
    eve = fabrique.personne(fabrique.foyer()).id
    assert note(paye, eve, paye.place_sam, trois_charges(paye))["status"] == "introuvable"
    assert note(paye, paye.sam, uuid4(), trois_charges(paye))["status"] == "introuvable"
    assert note(paye, uuid4(), paye.place_sam, trois_charges(paye))["status"] == "aucun_foyer"


# ── l'autre confirme ────────────────────────────────────────────────────────────────────────────────


def test_l_avance_dite_pour_l_autre_attend_sa_confirmation(paye: Foyers) -> None:
    restaurant = [ligne("post", charge(paye, "courses"), 4500)]
    dite = note(paye, paye.sam, paye.place_lea, restaurant)
    assert (dite["status"], dite["state"]) == ("ok", "pending_confirmation")
    assert prevus(paye, DECEMBRE) == [69100, 37200]
    assert depense_par_poste(paye)[str(charge(paye, "courses"))] == 32500
    a_confirmer = avances(paye, paye.lea)["to_confirm"]
    assert [(c["id"], c["total"]["amount_cents"], c["said_by"]["is_me"]) for c in a_confirmer] == [
        (dite["id"], 4500, False)
    ]
    assert avances(paye, paye.sam)["to_confirm"] == []
    assert appelle_a(paye.sam, VENDREDI_13, CONFIRME, dite["id"]) == {"status": "reserve_au_payeur"}
    confirmee = appelle_a(paye.lea, VENDREDI_13, CONFIRME, dite["id"])
    assert (confirmee["status"], confirmee["state"], confirmee["deduct_month"]) == (
        "ok",
        "confirmed",
        DECEMBRE,
    )
    assert prevus(paye, DECEMBRE) == [69100, 32700]
    assert "replayed" not in confirmee
    assert appelle_a(paye.lea, VENDREDI_13, CONFIRME, dite["id"])["replayed"] is True
    assert prevus(paye, DECEMBRE) == [69100, 32700]


def test_l_autre_peut_annuler_l_avance_qu_on_a_dite_pour_lui(paye: Foyers) -> None:
    dite = note(paye, paye.sam, paye.place_lea, [ligne("post", charge(paye, "courses"), 4500)])
    assert appelle_a(paye.lea, VENDREDI_13, ANNULE, dite["id"])["status"] == "ok"
    assert avance(paye, dite["id"])[0] == "cancelled"
    assert appelle_a(paye.lea, VENDREDI_13, CONFIRME, dite["id"]) == {"status": "annulee"}
    assert avances(paye, paye.lea)["to_confirm"] == []


# ── annuler, se faire rembourser ────────────────────────────────────────────────────────────────────


def test_annuler_remet_le_poste_et_le_virement(paye: Foyers) -> None:
    courses = charge(paye, "courses")
    notee = appelle_a(paye.sam, VENDREDI_13, DEPENSE, uuid4(), paye.place_sam, "2026-11-13", courses, 2000)
    assert "replayed" not in appelle_a(paye.sam, VENDREDI_13, ANNULE, notee["id"])
    assert depense_par_poste(paye)[str(courses)] == 32500
    assert prevus(paye, DECEMBRE) == [69100, 37200]
    assert appelle_a(paye.sam, VENDREDI_13, ANNULE, notee["id"])["replayed"] is True
    assert prevus(paye, DECEMBRE) == [69100, 37200]


def test_seuls_le_payeur_et_celui_qui_l_a_dite_annulent(paye: Foyers, fabrique: Fabrique) -> None:
    notee = note(paye, paye.sam, paye.place_sam, trois_charges(paye))
    assert appelle_a(paye.lea, VENDREDI_13, ANNULE, notee["id"]) == {"status": "reserve_au_payeur"}
    eve = fabrique.personne(fabrique.foyer()).id
    assert appelle_a(eve, VENDREDI_13, ANNULE, notee["id"]) == {"status": "introuvable"}
    assert appelle_a(eve, VENDREDI_13, CONFIRME, notee["id"]) == {"status": "introuvable"}
    assert avance(paye, notee["id"])[0] == "confirmed"


def test_annuler_apres_la_validation_du_point_est_refuse(paye: Foyers) -> None:
    notee = note(paye, paye.sam, paye.place_sam, trois_charges(paye))
    assert appelle_point_valide(paye, paye.sam, ANNULE, notee["id"]) == {"status": "mois_valide"}
    assert appelle_point_valide(paye, paye.sam, REMBOURSE, notee["id"]) == {"status": "mois_valide"}


def test_me_rembourser_plutot_ne_baisse_rien(paye: Foyers) -> None:
    plutot = note(paye, paye.sam, paye.place_sam, trois_charges(paye), mode="reimburse")
    assert (plutot["status"], plutot["deduct_month"]) == ("ok", None)
    assert prevus(paye, DECEMBRE) == [69100, 37200]
    assert avances(paye, paye.sam)["advanced_charge_ids"] != []
    deduite = note(paye, paye.sam, paye.place_sam, [ligne("post", charge(paye, "courses"), 2000)])
    assert prevus(paye, DECEMBRE) == [67100, 37200]
    assert "replayed" not in appelle_a(paye.sam, VENDREDI_13, REMBOURSE, deduite["id"])
    assert avance(paye, deduite["id"])[:3] == ("confirmed", "reimburse", None)
    assert prevus(paye, DECEMBRE) == [69100, 37200]
    assert appelle_a(paye.sam, VENDREDI_13, REMBOURSE, deduite["id"])["replayed"] is True
    assert appelle_a(paye.lea, VENDREDI_13, REMBOURSE, deduite["id"]) == {"status": "reserve_au_payeur"}


# ── le prochain virement (D24) ──────────────────────────────────────────────────────────────────────


def test_l_avance_se_retire_du_virement_du_mois_tant_qu_il_n_est_ni_annonce_ni_recu(novembre: Foyers) -> None:
    annonce(novembre, 1)
    de_sam = note(novembre, novembre.sam, novembre.place_sam, trois_charges(novembre)[:1])
    assert de_sam["deduct_month"] == DECEMBRE
    assert prevus(novembre, DECEMBRE) == [63100, 37200]
    de_lea = note(novembre, novembre.lea, novembre.place_lea, trois_charges(novembre)[1:2])
    assert de_lea["deduct_month"] == NOVEMBRE
    sam, lea = transferts(novembre, NOVEMBRE)
    assert (sam[4], sam[6], lea[4], lea[6]) == (0, 69100, 3000, 34200)


def test_annuler_apres_la_reception_ajoute_au_virement_suivant(novembre: Foyers) -> None:
    notee = note(novembre, novembre.sam, novembre.place_sam, trois_charges(novembre)[:1])
    assert notee["deduct_month"] == NOVEMBRE
    assert transferts(novembre, NOVEMBRE)[0][6] == 63100
    recoit(novembre, 1, "2026-11-12")
    assert appelle_a(novembre.sam, VENDREDI_13, ANNULE, notee["id"])["status"] == "ok"
    assert transferts(novembre, NOVEMBRE)[0][6] == 63100
    assert novembre.admin.execute(
        "select amount_cents, sign, advance_id, consumed_transfer_id from public.budget_transfer_deduction"
        " where household_id = %s",
        (novembre.a,),
    ).fetchall() == [(6000, "add", UUID(notee["id"]), None)]
    assert prevus(novembre, DECEMBRE) == [75100, 37200]


def test_quand_le_report_est_deja_pris_l_avance_se_retire_du_mois_d_apres(novembre: Foyers) -> None:
    prepare(novembre, DECEMBRE, LE_29_A_ZERO_HEURE)
    grosse = note(
        novembre,
        novembre.sam,
        novembre.place_sam,
        [ligne("post", charge(novembre, "courses"), 80000)],
        le="2026-11-30",
        instant=LE_30_NOVEMBRE,
    )
    assert grosse["deduct_month"] == DECEMBRE
    assert transferts(novembre, NOVEMBRE)[0][4:8] == (0, 0, 69100, 0)
    assert transferts(novembre, DECEMBRE)[0][4:8] == (80000, 0, 0, 10900)


# ── une avance répétée ──────────────────────────────────────────────────────────────────────────────


def test_une_avance_repetee_est_recopiee_chaque_mois_jusqu_a_ce_qu_on_l_arrete(paye: Foyers) -> None:
    racine = note(paye, paye.sam, paye.place_sam, trois_charges(paye)[:1])
    assert appelle_a(paye.lea, VENDREDI_13, REGLE, racine["id"], True, racine["version"]) == {
        "status": "reserve_au_payeur"
    }
    assert appelle_a(paye.sam, VENDREDI_13, REGLE, racine["id"], True, racine["version"] + 1) == {
        "status": "version_perimee"
    }
    reglee = appelle_a(paye.sam, VENDREDI_13, REGLE, racine["id"], True, racine["version"])
    assert (reglee["status"], reglee["recurring"]) == ("ok", True)
    prepare(paye, DECEMBRE, LE_29_A_ZERO_HEURE)
    assert transferts(paye, DECEMBRE)[0][4] == 12000
    prepare(paye, JANVIER, LE_29_DECEMBRE)
    assert transferts(paye, JANVIER)[0][4] == 6000
    assert appelle_a(paye.sam, LE_10_JANVIER, REGLE, racine["id"], False, reglee["version"])["status"] == "ok"
    prepare(paye, FEVRIER, LE_29_JANVIER)
    assert transferts(paye, FEVRIER)[0][4] == 0
    assert paye.admin.execute(
        "select counted_month::text, deduct_month::text, state, recurring from public.budget_advance"
        " where repeat_of = %s order by counted_month",
        (racine["id"],),
    ).fetchall() == [(DECEMBRE, DECEMBRE, "confirmed", False), (JANVIER, JANVIER, "confirmed", False)]


def test_dire_chaque_mois_apres_la_preparation_recopie_le_mois_deja_prepare(paye: Foyers) -> None:
    prepare(paye, DECEMBRE, LE_29_A_ZERO_HEURE)
    racine = note(
        paye, paye.sam, paye.place_sam, trois_charges(paye)[:1], le="2026-11-30", instant=LE_30_NOVEMBRE
    )
    assert transferts(paye, DECEMBRE)[0][4] == 6000
    assert appelle_a(paye.sam, LE_30_NOVEMBRE, REGLE, racine["id"], True, racine["version"])["status"] == "ok"
    assert transferts(paye, DECEMBRE)[0][4] == 12000
    assert (
        appelle_a(paye.sam, LE_30_NOVEMBRE, REGLE, racine["id"], True, racine["version"] + 1)["status"]
        == "ok"
    )
    assert paye.admin.execute(
        "select count(*) from public.budget_advance where household_id = %s", (paye.a,)
    ).fetchone() == (2,)


def test_une_avance_a_confirmer_ne_se_regle_pas(paye: Foyers) -> None:
    dite = note(paye, paye.sam, paye.place_lea, trois_charges(paye)[:1])
    assert appelle_a(paye.lea, VENDREDI_13, REGLE, dite["id"], True, dite["version"]) == {
        "status": "a_confirmer"
    }


# ── payée deux fois ─────────────────────────────────────────────────────────────────────────────────


def arrive(duo: Foyers, centimes: int, libelle: str, le: str) -> UUID:
    """Une opération du joint lue par la banque, rangée comme après une lecture."""
    ligne_ = duo.admin.execute(
        "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key, state)"
        " values (%s, %s, %s, %s, %s, 'to_tell') returning id",
        (duo.a, le, centimes, libelle, uuid4().bytes * 2),
    ).fetchone()
    assert ligne_ is not None
    duo.admin.execute("select private.budget_apres_une_lecture(%s, null, %s::uuid[])", (duo.a, [ligne_[0]]))
    return UUID(str(ligne_[0]))


def rangee(duo: Foyers, op: UUID) -> tuple[Any, ...]:
    """État, étiquette, charge, ligne d'avance en conflit, version."""
    ligne_ = duo.admin.execute(
        "select state, label_kind, charge_id, conflict_advance_line_id, version from public.budget_operation"
        " where id = %s",
        (op,),
    ).fetchone()
    assert ligne_ is not None
    return tuple(ligne_)


def ligne_avancee(duo: Foyers, avance_id: Any) -> UUID:
    ligne_ = duo.admin.execute(
        "select id from public.budget_advance_line where advance_id = %s", (avance_id,)
    ).fetchone()
    assert ligne_ is not None
    return UUID(str(ligne_[0]))


def double_paiement(duo: Foyers, avance_id: Any) -> bool:
    ligne_ = duo.admin.execute(
        "select double_payment from public.budget_advance where id = %s", (avance_id,)
    ).fetchone()
    assert ligne_ is not None
    return bool(ligne_[0])


def payee_deux_fois(duo: Foyers) -> tuple[dict[str, Any], UUID]:
    """Sam a avancé l'électricité (60 €) le 13 ; le prélèvement du 12 arrive ensuite sur le joint."""
    avancee = note(duo, duo.sam, duo.place_sam, [ligne("fixed", charge(duo, "charge-2"), 6000)])
    assert avancee["status"] == "ok"
    return avancee, arrive(duo, -6000, "PRLV CHARGE 2", "2026-11-12")


def tranche(duo: Foyers, qui: UUID, op: UUID, reponse: str, version: int | None = None) -> dict[str, Any]:
    if version is None:
        version = rangee(duo, op)[4]
    return appelle_a(qui, VENDREDI_13, TRANCHE, op, reponse, version)


def test_une_charge_avancee_qui_passe_ensuite_sur_le_joint_demande_payee_deux_fois(paye: Foyers) -> None:
    avancee, op = payee_deux_fois(paye)
    assert rangee(paye, op) == ("to_tell", None, None, ligne_avancee(paye, avancee["id"]), 1)
    assert double_paiement(paye, avancee["id"])
    assert avance(paye, avancee["id"])[4] == avancee["version"] + 1
    assert prevus(paye, DECEMBRE) == [63100, 37200]
    for personne, a_moi in ((paye.sam, True), (paye.lea, False)):
        [question] = avances(paye, personne)["double_payments"]
        assert DoublePaiement.model_validate(question).model_dump(mode="json") == question
        assert question == {
            "operation_id": str(op),
            "operation_version": 1,
            "op_date": "2026-11-12",
            "paid": {"amount_cents": 6000, "currency": "EUR"},
            "advance_id": avancee["id"],
            "incurred_on": "2026-11-13",
            "advanced": {"amount_cents": 6000, "currency": "EUR"},
            "charge_id": str(charge(paye, "charge-2")),
            "label": "Charge 2",
            "payer": {"first_name": question["payer"]["first_name"], "is_me": a_moi},
            "can_answer": a_moi,
        }


@pytest.mark.parametrize("cas", ["annulee", "autre_charge", "autre_mois"])
def test_sans_avance_du_mois_sur_la_charge_l_operation_est_rangee_comme_d_habitude(
    paye: Foyers, cas: str
) -> None:
    electricite = charge(paye, "charge-2")
    avancee_sur = charge(paye, "charge-3") if cas == "autre_charge" else electricite
    avancee = note(paye, paye.sam, paye.place_sam, [ligne("fixed", avancee_sur, 6000)])
    if cas == "annulee":
        assert appelle_a(paye.sam, VENDREDI_13, ANNULE, avancee["id"])["status"] == "ok"
    op = arrive(paye, -6000, "PRLV CHARGE 2", "2026-12-02" if cas == "autre_mois" else "2026-11-12")
    assert rangee(paye, op)[:4] == ("proposed", "fixed", electricite, None)
    assert not double_paiement(paye, avancee["id"])
    assert avances(paye, paye.sam)["double_payments"] == []


def test_oui_deux_fois_garde_l_avance_et_range_l_operation_sur_la_charge(paye: Foyers) -> None:
    avancee, op = payee_deux_fois(paye)
    resultat = tranche(paye, paye.sam, op, "paid_twice")
    assert resultat == {"status": "ok", "version": 2, "retained_rule": None}
    assert rangee(paye, op) == (
        "proposed",
        "fixed",
        charge(paye, "charge-2"),
        ligne_avancee(paye, avancee["id"]),
        2,
    )
    assert avance(paye, avancee["id"])[0] == "confirmed"
    assert double_paiement(paye, avancee["id"])
    assert prevus(paye, DECEMBRE) == [63100, 37200]
    assert avances(paye, paye.sam)["double_payments"] == []


def test_je_m_etais_trompe_annule_l_avance_et_recalcule_le_virement(paye: Foyers) -> None:
    avancee, op = payee_deux_fois(paye)
    assert tranche(paye, paye.sam, op, "mistaken")["status"] == "ok"
    assert rangee(paye, op)[:3] == ("proposed", "fixed", charge(paye, "charge-2"))
    assert avance(paye, avancee["id"])[0] == "cancelled"
    assert prevus(paye, DECEMBRE) == [69100, 37200]
    assert avances(paye, paye.sam)["double_payments"] == []


def test_celui_qui_a_dit_l_avance_pour_l_autre_tranche_aussi(paye: Foyers) -> None:
    dite = note(paye, paye.sam, paye.place_lea, [ligne("fixed", charge(paye, "charge-2"), 6000)])
    op = arrive(paye, -6000, "PRLV CHARGE 2", "2026-11-12")
    assert [q["can_answer"] for q in avances(paye, paye.sam)["double_payments"]] == [True]
    assert [q["can_answer"] for q in avances(paye, paye.lea)["double_payments"]] == [True]
    assert tranche(paye, paye.sam, op, "mistaken")["status"] == "ok"
    assert avance(paye, dite["id"])[0] == "cancelled"


def test_seuls_le_payeur_et_celui_qui_l_a_dite_tranchent(paye: Foyers, fabrique: Fabrique) -> None:
    avancee, op = payee_deux_fois(paye)
    assert tranche(paye, paye.lea, op, "mistaken") == {"status": "reserve_au_payeur"}
    eve = fabrique.personne(fabrique.foyer()).id
    assert tranche(paye, eve, op, "mistaken") == {"status": "introuvable"}
    assert rangee(paye, op)[:2] == ("to_tell", None)
    assert avance(paye, avancee["id"])[0] == "confirmed"


def test_trancher_une_version_perimee_ou_une_question_tombee_est_refuse(paye: Foyers) -> None:
    avancee, op = payee_deux_fois(paye)
    assert tranche(paye, paye.sam, op, "never") == {"status": "parametre_invalide"}
    assert tranche(paye, paye.sam, op, "mistaken", 7) == {"status": "version_perimee", "version": 1}
    assert tranche(paye, paye.sam, op, "paid_twice", 1)["status"] == "ok"
    assert tranche(paye, paye.sam, op, "mistaken", 1) == {"status": "version_perimee", "version": 2}
    assert tranche(paye, paye.sam, op, "mistaken") == {"status": "sans_double_paiement"}
    assert avance(paye, avancee["id"])[0] == "confirmed"


def test_l_avance_annulee_entre_temps_fait_tomber_la_question(paye: Foyers) -> None:
    avancee, op = payee_deux_fois(paye)
    assert appelle_a(paye.sam, VENDREDI_13, ANNULE, avancee["id"])["status"] == "ok"
    assert avances(paye, paye.sam)["double_payments"] == []
    assert tranche(paye, paye.sam, op, "paid_twice") == {"status": "sans_double_paiement"}
    assert rangee(paye, op)[:2] == ("to_tell", None)


def test_ranger_l_operation_autrement_fait_tomber_la_question_et_garde_l_avance(paye: Foyers) -> None:
    avancee, op = payee_deux_fois(paye)
    rangee_autrement = appelle_a(paye.lea, VENDREDI_13, ETIQUETTE, op, "other", None, False, 1)
    assert rangee_autrement["status"] == "ok"
    assert avances(paye, paye.sam)["double_payments"] == []
    assert tranche(paye, paye.sam, op, "mistaken") == {"status": "sans_double_paiement"}
    assert avance(paye, avancee["id"])[0] == "confirmed"


def test_je_m_etais_trompe_apres_la_validation_du_point_est_refuse(paye: Foyers) -> None:
    avancee, op = payee_deux_fois(paye)
    refus = appelle_point_valide(paye, paye.sam, TRANCHE, op, "mistaken", 1)
    assert refus == {"status": "mois_valide"}
    assert avance(paye, avancee["id"])[0] == "confirmed"


# ── lecture, droits, export ─────────────────────────────────────────────────────────────────────────


def test_le_foyer_lit_ses_avances_et_rien_d_un_autre(paye: Foyers, fabrique: Fabrique) -> None:
    note(paye, paye.sam, paye.place_sam, trois_charges(paye))
    eve = fabrique.personne(fabrique.foyer()).id
    for personne, attendu in ((paye.lea, (1, 3)), (eve, (0, 0))):
        with comme(paye.admin, personne, role="authenticated") as curseur:
            assert (
                curseur.execute(
                    "select (select count(*) from public.budget_advance),"
                    " (select count(*) from public.budget_advance_line)"
                ).fetchone()
                == attendu
            )


@pytest.mark.parametrize(
    "ecriture",
    [
        "update public.budget_advance set total_cents = 1",
        "delete from public.budget_advance_line",
        "insert into public.budget_advance_line (advance_id, position, kind, label, amount_cents)"
        " values (gen_random_uuid(), 1, 'post', 'x', 1)",
    ],
)
def test_aucune_ecriture_directe_pour_un_membre_ni_pour_le_service(paye: Foyers, ecriture: str) -> None:
    note(paye, paye.sam, paye.place_sam, trois_charges(paye))
    for role in ("authenticated", "service_role"):
        with pytest.raises(errors.InsufficientPrivilege), comme(paye.admin, paye.sam, role=role) as curseur:
            curseur.execute(ecriture)


def test_l_export_rend_les_avances_du_foyer(paye: Foyers) -> None:
    note(paye, paye.sam, paye.place_sam, trois_charges(paye))
    with comme(paye.admin, paye.lea, role="authenticated") as curseur:
        export = curseur.execute("select public.export_my_data()").fetchone()
    assert export is not None
    assert [a["total_cents"] for a in export[0]["budget_advances"]] == [10240]
    assert sorted(ligne_["amount_cents"] for ligne_ in export[0]["budget_advance_lines"]) == [
        1240,
        3000,
        6000,
    ]


def test_une_avance_ne_se_retire_que_d_un_virement(paye: Foyers) -> None:
    note(paye, paye.sam, paye.place_sam, trois_charges(paye))
    prepare(paye, DECEMBRE, LE_29_A_ZERO_HEURE)
    assert transferts(paye, DECEMBRE)[0][4] == 10240
    janvier = appelle_a(paye.sam, LE_30_NOVEMBRE, PREVUS, JANVIER)["transfers"]
    assert [t["advances_cents"] for t in janvier] == [0, 0]
