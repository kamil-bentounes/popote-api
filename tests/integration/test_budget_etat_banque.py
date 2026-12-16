"""Ce que B1 lit de la banque (migration 0443) : l'accès au joint, sa lecture, les comptes perso.

Les connexions sont posées en administrateur, dans l'état voulu : la lecture réelle est prouvée ailleurs
(K5) ; ici, seul compte ce que les deux crochets de 0169 en rendent, et ce que la tuile et « pour finir »
en font.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_etat import (
    VENDREDI_13,
    commence_en_novembre,
    etat,
    sans_virement_en_retard,
    voit_les_charges_mensuelles,
)
from _budget_foyers import Foyers
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

# Vendredi 13 novembre 2026, 21 h à Paris : l'instant de l'exemple de la spec.
MAINTENANT = datetime(2026, 11, 13, 20, 0, tzinfo=UTC)
JUSQU_AU_12_MAI = datetime(2027, 5, 12, tzinfo=UTC)
BANQUE = "Banque d'exemple"
CROCHET_BANQUE = "select private.budget_etat_banque(%s, %s, %s)"
CROCHET_PERSO = "select private.budget_etat_du_perso(%s, %s)"


def branche(
    duo: Foyers,
    donneur: UUID,
    *,
    usage: str = "joint",
    etat_connexion: str = "connected",
    valable_jusqu_au: datetime = JUSQU_AU_12_MAI,
    lu_il_y_a: timedelta | None = timedelta(hours=1),
    solde: int | None = 37930,
    cree_le: datetime = MAINTENANT - timedelta(days=30),
) -> tuple[UUID, UUID]:
    """Une connexion du foyer A et son compte choisi : (connexion, compte). Seul le joint a un solde."""
    connexion, compte = uuid4(), uuid4()
    lu_a = None if lu_il_y_a is None else MAINTENANT - lu_il_y_a
    duo.admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state, valid_until, last_ok_read_at, unreachable_since, created_at)"
        " values (%s, %s, %s, %s, %s, 'FR', %s, %s, %s, %s, %s)",
        (connexion, duo.a, donneur, usage, BANQUE, etat_connexion, valable_jusqu_au, lu_a,
         MAINTENANT - timedelta(hours=26) if etat_connexion == "unreachable" else None, cree_le),
    )  # fmt: skip
    if etat_connexion == "choosing_account":
        return connexion, compte
    duo.admin.execute(
        "insert into public.budget_bank_account (id, connection_id, account_use, owner_person_id, ordinal,"
        " last4, identity_hmac, kind, chosen) values (%s, %s, %s, %s, 0, '0001', %s, 'CACC', true)",
        (compte, connexion, usage, donneur if usage == "personal" else None, uuid4().bytes * 2),
    )
    if usage == "joint" and solde is not None and lu_a is not None:
        duo.admin.execute(
            "insert into public.budget_balance (account_id, balance_cents, pending_debit_cents,"
            " pending_charge_ids, balance_kind, read_at) values (%s, %s, 3000, '{}', 'ITBD', %s)",
            (compte, solde, lu_a),
        )
    return connexion, compte


def lecture(duo: Foyers, connexion: UUID, resultat: str, il_y_a: timedelta) -> None:
    duo.admin.execute(
        "insert into public.budget_bank_read (id, connection_id, kind, with_psu, outcome, started_at,"
        " finished_at) values (%s, %s, 'evening', false, %s, %s, %s)",
        (uuid4(), connexion, resultat, MAINTENANT - il_y_a,
         None if resultat == "running" else MAINTENANT - il_y_a + timedelta(seconds=7)),
    )  # fmt: skip


def operation_perso(duo: Foyers, titulaire: UUID, compte: UUID, etat_operation: str) -> None:
    duo.admin.execute(
        "insert into public.budget_operation (household_id, account_id, op_date, amount_cents, label,"
        " dedupe_key, state, scope, owner_person_id)"
        " values (%s, %s, '2026-11-12', -1250, 'CARTE CAFE', %s, %s, 'personal', %s)",
        (duo.a, compte, uuid4().bytes * 2, etat_operation, titulaire),
    )


def banque_vue(duo: Foyers, personne: UUID, foyer: UUID | None = None, instant: datetime = MAINTENANT) -> Any:
    ligne = duo.admin.execute(CROCHET_BANQUE, (foyer or duo.a, personne, instant)).fetchone()
    assert ligne is not None
    return ligne[0]


def perso_vu(duo: Foyers, personne: UUID) -> Any:
    with duo.admin.transaction(force_rollback=True):
        duo.admin.execute("select set_config('popote.maintenant', %s, true)", (MAINTENANT.isoformat(),))
        ligne = duo.admin.execute(CROCHET_PERSO, (duo.a, personne)).fetchone()
    assert ligne is not None
    return ligne[0]


def prenom(duo: Foyers, personne: UUID) -> str:
    ligne = duo.admin.execute(
        "select display_name from public.user_profile where id = %s", (personne,)
    ).fetchone()
    assert ligne is not None
    return str(ligne[0])


# ── Le joint : l'accès ──────────────────────────────────────────────────────────────────────────────────────


def test_sans_joint_la_banque_est_absente(duo: Foyers) -> None:
    branche(duo, duo.sam, usage="personal")
    vue = banque_vue(duo, duo.sam)
    assert vue["bank"]["state"] == "none"
    assert vue["bank"]["bank_name"] is None
    assert vue["reading"]["connected"] is False


def test_le_joint_lu_dit_sa_banque_son_donneur_et_ses_jours(duo: Foyers) -> None:
    _, compte = branche(duo, duo.sam)
    electricite = uuid4()
    duo.admin.execute(
        "update public.budget_balance set pending_charge_ids = %s where account_id = %s",
        ([electricite], compte),
    )
    sam, jusqu_au = {"first_name": prenom(duo, duo.sam), "is_me": True}, JUSQU_AU_12_MAI.isoformat()
    vue = banque_vue(duo, duo.sam)
    assert vue["bank"] == {
        "state": "connected", "bank_name": BANQUE, "granted_by": sam, "valid_until": jusqu_au,
        "access_days_left": 180, "can_take_over": False, "unreachable_since": None,
        "consents": [{"account_use": "joint", "owner": sam, "state": "connected",
                      "valid_until": jusqu_au, "read_state": "fresh"}],
    }  # fmt: skip
    assert vue["reading"] == {
        "connected": True, "read_state": "fresh", "read_at": "2026-11-13T19:00:00+00:00",
        "balance_cents": 37930, "balance_kind": "ITBD", "pending_debit_cents": 3000,
        "pending_charge_ids": [str(electricite)], "partial": False,
    }  # fmt: skip


def test_l_autre_membre_peut_reprendre_le_joint(duo: Foyers) -> None:
    branche(duo, duo.sam)
    vue = banque_vue(duo, duo.lea)
    assert vue["bank"]["granted_by"] == {"first_name": prenom(duo, duo.sam), "is_me": False}
    assert vue["bank"]["can_take_over"] is True


@pytest.mark.parametrize(
    ("jours", "attendu"), [(8, "connected"), (7, "expiring"), (1, "expiring"), (0, "stopped")]
)
def test_l_acces_s_arrete_dans_sept_jours_ou_moins(duo: Foyers, jours: int, attendu: str) -> None:
    branche(duo, duo.sam, valable_jusqu_au=MAINTENANT + timedelta(days=jours))
    vue = banque_vue(duo, duo.sam)
    assert (vue["bank"]["state"], vue["bank"]["access_days_left"]) == (attendu, max(jours, 0))


def test_un_acces_echu_est_arrete_et_garde_les_chiffres_lus(duo: Foyers) -> None:
    branche(duo, duo.sam, etat_connexion="expired", lu_il_y_a=timedelta(days=3))
    vue = banque_vue(duo, duo.sam)
    assert vue["bank"]["state"] == "stopped"
    assert vue["bank"]["can_take_over"] is False
    assert (vue["reading"]["connected"], vue["reading"]["read_state"], vue["reading"]["balance_cents"]) == (
        True, "stale", 37930,
    )  # fmt: skip


def test_une_banque_qui_ne_repond_pas_le_dit_depuis_quand(duo: Foyers) -> None:
    branche(duo, duo.sam, etat_connexion="unreachable", lu_il_y_a=timedelta(hours=26))
    vue = banque_vue(duo, duo.sam)
    assert vue["bank"]["state"] == "unreachable"
    assert vue["bank"]["unreachable_since"] == "2026-11-12T18:00:00+00:00"
    assert (vue["reading"]["connected"], vue["reading"]["read_state"]) == (True, "stale")


def test_un_choix_de_compte_en_cours_ne_lit_rien(duo: Foyers) -> None:
    branche(duo, duo.sam, etat_connexion="choosing_account", lu_il_y_a=None)
    vue = banque_vue(duo, duo.sam)
    assert vue["bank"]["state"] == "choosing_account"
    assert vue["reading"]["connected"] is False


def test_un_renouvellement_en_cours_laisse_voir_le_joint_qui_lit(duo: Foyers) -> None:
    branche(duo, duo.sam)
    branche(duo, duo.lea, etat_connexion="choosing_account", lu_il_y_a=None, cree_le=MAINTENANT)
    vue = banque_vue(duo, duo.sam)
    assert vue["bank"]["state"] == "connected"
    assert vue["bank"]["granted_by"]["is_me"] is True
    assert [c["state"] for c in vue["bank"]["consents"]] == ["connected"]


def test_la_premiere_lecture_en_cours_n_a_pas_encore_de_chiffres(duo: Foyers) -> None:
    branche(duo, duo.sam, etat_connexion="reading", lu_il_y_a=None)
    vue = banque_vue(duo, duo.sam)
    assert vue["bank"]["state"] == "reading"
    assert (vue["reading"]["connected"], vue["reading"]["read_state"], vue["reading"]["balance_cents"]) == (
        True, "none", None,
    )  # fmt: skip


def test_un_joint_coupe_par_le_depart_de_son_donneur_laisse_la_banque_absente(duo: Foyers) -> None:
    connexion, compte = branche(duo, duo.sam)
    duo.admin.execute("delete from public.budget_bank_account where id = %s", (compte,))
    duo.admin.execute(
        "update public.budget_bank_connection set state = 'revoked', revoked_at = %s, granted_by = null,"
        " version = version + 1 where id = %s",
        (MAINTENANT, connexion),
    )
    vue = banque_vue(duo, duo.lea)
    banque = vue["bank"]
    assert (banque["state"], banque["bank_name"], banque["granted_by"], banque["valid_until"]) == (
        "none", None, None, None,
    )  # fmt: skip
    assert banque["can_take_over"] is False
    assert banque["consents"] == []
    assert (vue["reading"]["connected"], vue["reading"]["balance_cents"]) == (False, None)


def test_un_joint_debranche_par_son_donneur_laisse_la_banque_absente(duo: Foyers) -> None:
    connexion, compte = branche(duo, duo.sam)
    duo.admin.execute("delete from public.budget_bank_account where id = %s", (compte,))
    duo.admin.execute(
        "update public.budget_bank_connection set state = 'revoked', revoked_at = %s, version = version + 1"
        " where id = %s",
        (MAINTENANT, connexion),
    )
    banque = banque_vue(duo, duo.lea)["bank"]
    assert (banque["state"], banque["bank_name"], banque["valid_until"]) == ("none", None, None)


def test_la_derniere_lecture_finie_dit_si_elle_est_partielle(duo: Foyers) -> None:
    connexion, _ = branche(duo, duo.sam)
    lecture(duo, connexion, "ok", timedelta(hours=13))
    lecture(duo, connexion, "partial", timedelta(hours=1))
    assert banque_vue(duo, duo.sam)["reading"]["partial"] is True
    lecture(duo, connexion, "running", timedelta(minutes=1))
    assert banque_vue(duo, duo.sam)["reading"]["partial"] is True
    lecture(duo, connexion, "ok", timedelta(minutes=30))
    assert banque_vue(duo, duo.sam)["reading"]["partial"] is False


def test_un_autre_foyer_ne_voit_rien_du_joint(duo: Foyers, fabrique: Fabrique) -> None:
    branche(duo, duo.sam)
    autre = fabrique.foyer()
    eve = fabrique.personne(autre).id
    vue = banque_vue(duo, eve, foyer=autre)
    assert vue["bank"]["state"] == "none"
    assert vue["reading"]["balance_cents"] is None


# ── Les consentements et les comptes perso ──────────────────────────────────────────────────────────────────


def test_les_consentements_disent_le_joint_puis_mes_comptes_perso_jamais_ceux_de_l_autre(duo: Foyers) -> None:
    branche(duo, duo.sam)
    branche(
        duo,
        duo.sam,
        usage="personal",
        lu_il_y_a=timedelta(hours=30),
        valable_jusqu_au=MAINTENANT + timedelta(days=3),
    )
    branche(duo, duo.lea, usage="personal")
    consentements = banque_vue(duo, duo.sam)["bank"]["consents"]
    assert [(c["account_use"], c["owner"]["is_me"], c["state"], c["read_state"]) for c in consentements] == [
        ("joint", True, "connected", "fresh"),
        ("personal", True, "expiring", "stale"),
    ]
    assert [c["account_use"] for c in banque_vue(duo, duo.lea)["bank"]["consents"]] == ["joint", "personal"]


def test_un_compte_perso_en_panne_ne_change_rien_au_joint(duo: Foyers) -> None:
    branche(duo, duo.sam, usage="personal", etat_connexion="expired", lu_il_y_a=timedelta(days=4))
    branche(duo, duo.lea)
    vue = banque_vue(duo, duo.sam)
    assert (vue["bank"]["state"], vue["reading"]["read_state"]) == ("connected", "fresh")


def test_mon_compte_perso_compte_ce_qui_m_attend_et_sa_fraicheur(duo: Foyers) -> None:
    _, compte = branche(duo, duo.sam, usage="personal", lu_il_y_a=timedelta(hours=2))
    for etat_operation in ("proposed", "to_tell", "validated", "history"):
        operation_perso(duo, duo.sam, compte, etat_operation)
    assert perso_vu(duo, duo.sam) == {
        "any_connected": True, "mine": {"connected": True, "to_sort": 2, "read_state": "fresh"},
        "partner": {"connected": False},
    }  # fmt: skip
    assert perso_vu(duo, duo.lea) == {
        "any_connected": True, "mine": {"connected": False, "to_sort": 0, "read_state": "none"},
        "partner": {"connected": True},
    }  # fmt: skip


def test_le_plus_ancien_de_mes_comptes_perso_dit_la_fraicheur(duo: Foyers) -> None:
    branche(duo, duo.sam, usage="personal", lu_il_y_a=timedelta(hours=2))
    branche(duo, duo.sam, usage="personal", lu_il_y_a=timedelta(hours=25))
    assert perso_vu(duo, duo.sam)["mine"]["read_state"] == "stale"


def test_un_compte_perso_jamais_lu_n_est_pas_cache_par_un_autre_a_jour(duo: Foyers) -> None:
    branche(duo, duo.sam, usage="personal", lu_il_y_a=timedelta(hours=2))
    branche(duo, duo.sam, usage="personal", etat_connexion="unreachable", lu_il_y_a=None)
    assert perso_vu(duo, duo.sam)["mine"]["read_state"] == "none"


def test_un_compte_perso_en_choix_n_est_pas_branche(duo: Foyers) -> None:
    branche(duo, duo.sam, usage="personal", etat_connexion="choosing_account", lu_il_y_a=None)
    assert perso_vu(duo, duo.sam) == {
        "any_connected": False, "mine": {"connected": False, "to_sort": 0, "read_state": "none"},
        "partner": {"connected": False},
    }  # fmt: skip


# ── Ce que B1 en fait ───────────────────────────────────────────────────────────────────────────────────────


def test_b1_lit_le_solde_du_joint_pour_finir_le_mois(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    sans_virement_en_retard(duo)
    branche(duo, duo.sam, solde=37930 + 3000)
    b1 = etat(duo, duo.sam, VENDREDI_13)
    assert b1["tile"] == {"state": "remaining", "remaining_cents": 29900, "month": "2026-11"}
    assert (b1["to_finish"]["read_state"], b1["to_finish"]["balance"]["amount_cents"]) == ("fresh", 40930)
    assert b1["bank"]["state"] == "connected"


def test_b1_dit_banque_pas_a_jour_apres_vingt_quatre_heures(duo: Foyers) -> None:
    commence_en_novembre(duo)
    voit_les_charges_mensuelles(duo)
    sans_virement_en_retard(duo)
    branche(duo, duo.sam, lu_il_y_a=timedelta(hours=25))
    assert etat(duo, duo.sam, VENDREDI_13)["tile"] == {"state": "bank_stale"}


def test_b1_demande_de_renouveler_un_acces_qui_s_arrete(duo: Foyers) -> None:
    commence_en_novembre(duo)
    branche(duo, duo.sam, valable_jusqu_au=MAINTENANT + timedelta(days=5))
    b1 = etat(duo, duo.sam, VENDREDI_13)
    assert b1["tile"] == {"state": "bank_access", "reason": "renew"}
    assert b1["bubble"]["situation"] == "bank_access_expiring"


def test_b1_dit_un_compte_perso_branche(duo: Foyers) -> None:
    commence_en_novembre(duo)
    branche(duo, duo.lea, usage="personal")
    assert etat(duo, duo.sam, VENDREDI_13)["personal"]["partner"] == {"connected": True}
