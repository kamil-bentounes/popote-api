"""La bulle et la tuile : des fonctions pures sur des faits (0169). Chaque rang l'emporte sur le suivant."""

import json
from typing import Any

import pytest
from _budget_foyers import Foyers, appelle_a, version_du_plan
from _budget_mois import NOVEMBRE_15, NOVEMBRE_20, pose_et_accepte, prepare
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

MA_PART = {
    "month": "2026-11",
    "state": "to_pay",
    "amount_cents": 69100,
    "other_state": "to_pay",
    "since": "month_start",
}

REFUSEE = "6f1d2c3b-4a5e-4f60-9a7b-8c9d0e1f2a3b"

# Les faits qui déclenchent chaque rang, du premier au dernier : la bulle (spec § 6) puis la tuile (§ 13).
BULLE: list[tuple[str, dict[str, Any]]] = [
    ("paused", {"etat": "paused"}),
    ("bank_access_expiring", {"acces": "renew", "jours": 5}),
    ("share_to_confirm", {"part_a_confirmer": True}),
    ("plan_change_to_answer", {"changement_a_repondre": True}),
    ("proposal_refused", {"refus_a_lire": REFUSEE}),
    ("month_review", {"point": {"month": "2026-10", "months": 1}}),
    ("transfer_due", {"virements": [MA_PART]}),
    ("transfer_announced", {"virements": [{**MA_PART, "state": "announced"}]}),
    ("transfer_received_other_pending", {"virements": [{**MA_PART, "state": "received"}]}),
    ("to_sort", {"a_ranger": 4}),
    ("bank_unreachable", {"muette": True}),
    ("all_sorted", {}),
]
TUILE: list[tuple[str, dict[str, Any]]] = [
    ("not_set", {"etat": "drafting"}),
    ("paused", {"etat": "paused"}),
    ("bank_access", {"acces": "stopped"}),
    ("share_to_confirm", {"part_a_confirmer": True}),
    ("monthly_review", {"point": {"month": "2026-10", "months": 1}}),
    ("transfer_due", {"virements": [MA_PART]}),
    ("to_sort", {"a_ranger": 4}),
    ("bank_stale", {"perimee": True}),
    ("not_started", {"commence": False, "starts_on": "2026-12-01"}),
    ("remaining", {"remaining_cents": 29900, "month": "2026-11"}),
]


def appelle_la_fonction(fabrique: Fabrique, fonction: str, faits: dict[str, Any]) -> dict[str, Any]:
    ligne = fabrique.admin.execute(
        f"select private.{fonction}(%s::jsonb)",  # nom de fonction écrit par ce module
        (json.dumps({"etat": "posed", **faits}),),
    ).fetchone()
    assert ligne is not None
    resultat: dict[str, Any] = ligne[0]
    return resultat


def les_faits_des_rangs(rangs: list[tuple[str, dict[str, Any]]], a_partir_de: int) -> dict[str, Any]:
    """Les faits de ce rang et des suivants ; le premier rang l'emporte, les virements s'ajoutent."""
    faits: dict[str, Any] = {}
    for _, patch in reversed(rangs[a_partir_de:]):
        for cle, valeur in patch.items():
            faits[cle] = valeur + faits.get(cle, []) if cle == "virements" else valeur
    return faits


@pytest.mark.parametrize("rang", range(len(BULLE)))
def test_chaque_rang_de_la_bulle_l_emporte_sur_tous_les_suivants(fabrique: Fabrique, rang: int) -> None:
    bulle = appelle_la_fonction(fabrique, "budget_la_bulle", les_faits_des_rangs(BULLE, rang))
    assert bulle["situation"] == BULLE[rang][0]


@pytest.mark.parametrize("rang", range(len(TUILE)))
def test_chaque_rang_de_la_tuile_l_emporte_sur_tous_les_suivants(fabrique: Fabrique, rang: int) -> None:
    tuile = appelle_la_fonction(fabrique, "budget_la_tuile", les_faits_des_rangs(TUILE, rang))
    assert tuile["state"] == TUILE[rang][0]


def test_la_bulle_d_un_virement_dit_son_montant_son_retard_et_si_l_autre_a_deja_verse(
    fabrique: Fabrique,
) -> None:
    faits = {"virements": [{**MA_PART, "state": "late", "other_state": "received", "since": "prepared"}]}
    bulle = appelle_la_fonction(fabrique, "budget_la_bulle", faits)
    assert (bulle["amount"], bulle["late"], bulle["other_already_paid"], bulle["since"]) == (
        {"amount_cents": 69100, "currency": "EUR"}, True, True, "prepared")  # fmt: skip


# 433 € reçus sur 1 343 € (défaut 55) : le reste est à verser, comme un virement pas encore fait.
RECU_EN_PARTIE = {**MA_PART, "state": "partly_received", "amount_cents": 134300, "received_cents": 43300}
CE_QUI_MANQUE = {"amount_cents": 91000, "currency": "EUR"}


@pytest.mark.parametrize("en_retard", [False, True])
def test_un_virement_recu_en_partie_demande_ce_qui_manque(fabrique: Fabrique, en_retard: bool) -> None:
    faits = {"virements": [{**RECU_EN_PARTIE, "announced": False, "overdue": en_retard}]}
    bulle = appelle_la_fonction(fabrique, "budget_la_bulle", faits)
    assert (bulle["situation"], bulle["amount"], bulle["late"]) == ("transfer_due", CE_QUI_MANQUE, en_retard)
    tuile = appelle_la_fonction(fabrique, "budget_la_tuile", faits)
    assert (tuile["state"], tuile["amount_cents"], tuile["late"]) == ("transfer_due", 91000, en_retard)


def test_le_reste_annonce_d_un_virement_recu_en_partie_attend_le_soir(fabrique: Fabrique) -> None:
    faits = {"virements": [{**RECU_EN_PARTIE, "announced": True, "overdue": True}]}
    bulle = appelle_la_fonction(fabrique, "budget_la_bulle", faits)
    assert (bulle["situation"], bulle["amount"]) == ("transfer_announced", CE_QUI_MANQUE)
    annonce = {"virements": [{**MA_PART, "state": "announced"}]}
    assert appelle_la_fonction(fabrique, "budget_la_tuile", faits) == appelle_la_fonction(
        fabrique, "budget_la_tuile", annonce
    )


def test_la_bulle_du_refus_nomme_la_proposition_refusee(fabrique: Fabrique) -> None:
    bulle = appelle_la_fonction(fabrique, "budget_la_bulle", {"refus_a_lire": REFUSEE})
    assert (bulle["situation"], bulle["proposal_id"]) == ("proposal_refused", REFUSEE)
    assert appelle_la_fonction(fabrique, "budget_la_bulle", {})["proposal_id"] is None


def test_la_tuile_ne_montre_jamais_de_mise_en_avant_ni_de_montant_hors_virement_et_reste(
    fabrique: Fabrique,
) -> None:
    for _, patch in TUILE:
        tuile = appelle_la_fonction(fabrique, "budget_la_tuile", {"etat": "posed", **patch})
        assert "highlight" not in tuile
        if tuile["state"] in {"bank_stale", "not_started", "not_set", "paused"}:
            assert not {"remaining_cents", "amount_cents"} & tuile.keys()


def test_un_virement_a_regarder_apres_l_autre_n_est_jamais_oublie(fabrique: Fabrique) -> None:
    # Le mois est payé pour moi, celui d'après est préparé : c'est celui d'après que la bulle dit.
    suivant = {**MA_PART, "month": "2026-12", "since": "prepared"}
    faits = {"virements": [{**MA_PART, "state": "received", "other_state": "received"}, suivant]}
    assert appelle_la_fonction(fabrique, "budget_la_bulle", faits)["month"] == "2026-12"


# ── L'acceptation d'office compare aussi le manque d'échéance (revue de C4d) ───────────────────────────


def test_un_revenu_qui_ne_change_que_le_manque_d_echeance_de_l_autre_est_une_proposition(duo: Foyers) -> None:
    pose_et_accepte(duo, NOVEMBRE_15, NOVEMBRE_20)
    prepare(duo, "2026-12-01", "2026-11-29 00:00:00+01")
    # Sam passe de 2 600 € à 2 598,30 € : la part de Léa en décembre reste 372 €, mais la copropriété manque
    # en janvier et son virement passe de 400 € (399,84) à 401 € (400,01) : sa part du manque, de 28 € à 29 €.
    base = duo.admin.execute(
        "select snapshot from public.budget_plan_baseline where household_id = %s", (duo.a,)
    ).fetchone()
    assert base is not None
    avant = duo.admin.execute(
        "select private.budget_prevision(%s, '2027-01-01', %s::jsonb)", (duo.a, json.dumps(base[0]))
    ).fetchone()
    assert avant is not None
    assert [(p["share_cents"], p["topup_cents"]) for p in avant[0]][1] == (37200, 5200 - 2400)
    resultat = appelle_a(
        duo.sam,
        "2026-11-30 10:00:00+01",
        "select public.budget_pose_un_revenu(%s, 259830, %s)",
        duo.place_sam,
        version_du_plan(duo),
    )
    assert (resultat["status"], resultat["auto_accepted"]) == ("ok", False)
    assert resultat["proposal_id"] is not None


def test_un_revenu_sans_effet_sur_l_autre_reste_accepte_d_office(duo: Foyers) -> None:
    pose_et_accepte(duo, NOVEMBRE_15, NOVEMBRE_20, regle="half")
    resultat = appelle_a(
        duo.sam,
        "2026-11-30 10:00:00+01",
        "select public.budget_pose_un_revenu(%s, 100000, %s)",
        duo.place_sam,
        version_du_plan(duo),
    )
    assert (resultat["auto_accepted"], resultat["proposal_id"]) == (True, None)
