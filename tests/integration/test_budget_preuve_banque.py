"""Le SQL de `ops/preuve_banque.py` sur la vraie base : les nombres du seul foyer de la preuve."""

import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_foyers import Foyers, comme
from _connexions import DSN_ADMIN

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import preuve_banque as script

pytestmark = pytest.mark.integration

PREMIER_429 = datetime.fromisoformat("2026-12-10 21:00:00+00:00")


def consentement(foyers: Foyers, foyer: UUID, usage: str, en_tetes: list[str]) -> UUID:
    identifiant = uuid4()
    foyers.admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state, required_psu_headers, valid_until)"
        " values (%s, %s, %s, %s, 'Banque d''exemple', 'FR', 'connected', %s, now() + interval '90 days')",
        (identifiant, foyer, foyers.sam if foyer == foyers.a else foyers.eve, usage, en_tetes),
    )
    return identifiant


def lecture(
    foyers: Foyers,
    connexion: UUID,
    issue: str,
    debut: datetime,
    duree_ms: int = 1000,
    *,
    requetes: int = 1,
    pages: int = 1,
    en_attente: int = 0,
    avec_psu: bool = False,
) -> None:
    foyers.admin.execute(
        "insert into public.budget_bank_read (id, connection_id, kind, with_psu, outcome, started_at,"
        " finished_at, request_count, pages, pending_count)"
        " values (%s, %s, 'evening', %s, %s, %s, %s, %s, %s, %s)",
        (uuid4(), connexion, avec_psu, issue, debut, debut + timedelta(milliseconds=duree_ms),
         requetes, pages, en_attente),
    )  # fmt: skip


def operation(
    foyers: Foyers, centimes: int, libelle: str, *, titulaire: UUID | None, sans_date: bool = False
) -> None:
    foyers.admin.execute(
        "insert into public.budget_operation (household_id, scope, owner_person_id, op_date, amount_cents,"
        " label, dedupe_key, state, undated)"
        " values (%s, %s, %s, '2026-12-08', %s, %s, %s, 'proposed', %s)",
        (foyers.a, "personal" if titulaire else "household", titulaire, centimes, libelle,
         uuid4().bytes * 2, sans_date),
    )  # fmt: skip


def la_preuve_du_foyer_a(foyers: Foyers) -> None:
    joint = consentement(foyers, foyers.a, "joint", ["Psu-User-Agent", "Psu-Ip-Address"])
    perso = consentement(foyers, foyers.a, "personal", ["Psu-Ip-Address"])
    compte = uuid4()
    foyers.admin.execute(
        "insert into public.budget_bank_account (id, connection_id, account_use, ordinal, last4,"
        " identity_hmac, kind, chosen) values (%s, %s, 'joint', 0, '0001', %s, 'CACC', true)",
        (compte, joint, uuid4().bytes * 2),
    )
    foyers.admin.execute(
        "insert into public.budget_balance (account_id, balance_cents, balance_kind, read_at)"
        " values (%s, 10000, 'CLBD', now())",
        (compte,),
    )
    avant = PREMIER_429 - timedelta(hours=3)
    lecture(foyers, joint, "ok", avant, 1000, requetes=3, pages=2, en_attente=2)
    lecture(foyers, joint, "ok", avant + timedelta(hours=1), 3000, requetes=2)
    lecture(foyers, joint, "partial", avant + timedelta(hours=2), 2000, requetes=4, pages=5)
    lecture(foyers, joint, "ok", avant, 9000, requetes=9, avec_psu=True)
    lecture(foyers, joint, "ok", PREMIER_429 - timedelta(hours=25), 1000, requetes=6)
    lecture(foyers, joint, "rate_limited", PREMIER_429)
    lecture(foyers, joint, "rate_limited", PREMIER_429 + timedelta(hours=1))
    lecture(foyers, perso, "failed", avant)
    operation(foyers, -2500, "CB BOULANGERIE", titulaire=None, sans_date=True)
    operation(foyers, -69100, "VIR SEPA Compte joint Sam et Léa", titulaire=foyers.sam)
    operation(foyers, -5000, "VIREMENT VERS LIVRET A", titulaire=foyers.sam)
    operation(foyers, -3999, "CB VIRGIN MEGASTORE", titulaire=foyers.sam)
    operation(foyers, 20000, "VIR DE COMPTE JOINT SAM ET LEA", titulaire=foyers.sam)
    operation(foyers, -69100, "VIR COMPTE JOINT SAM ET LEA", titulaire=None)


def test_les_mesures_ne_portent_que_sur_le_foyer_de_la_preuve(foyers: Foyers) -> None:
    with comme(foyers.admin, None):
        la_preuve_du_foyer_a(foyers)
        ailleurs = consentement(foyers, foyers.b, "joint", ["Psu-Geo-Location"])
        lecture(foyers, ailleurs, "ok", PREMIER_429, 60000, requetes=40, pages=50)

        assert script.BasePsycopg(foyers.admin).mesures(foyers.a) == {
            "consentements_joints": 1,
            "consentements_perso": 1,
            "lectures_ok": 4,
            "lectures_partial": 1,
            "lectures_unreachable": 0,
            "lectures_rate_limited": 2,
            "lectures_lost_access": 0,
            "lectures_failed": 1,
            "lecture_p50_ms": 2000,
            "lecture_p95_ms": 7800,
            "en_tetes_psu_exiges": ["Psu-Ip-Address", "Psu-User-Agent"],
            "types_de_solde": ["CLBD"],
            "pages_max": 5,
            "operations_gardees": 6,
            "operations_sans_date": 1,
            "en_attente_max_par_lecture": 2,
            "joint_lu": True,
            "requetes_sans_psu_max_par_lecture": 6,
            "requetes_24h_jusqu_au_premier_429": 3 + 2 + 4 + 1,
        }


def test_un_foyer_sans_consentement_n_a_aucune_mesure_et_un_perso_seul_n_est_pas_le_joint(
    foyers: Foyers,
) -> None:
    with comme(foyers.admin, None):
        base = script.BasePsycopg(foyers.admin)
        assert base.mesures(foyers.b) is None

        perso = consentement(foyers, foyers.b, "personal", [])
        lecture(foyers, perso, "ok", PREMIER_429)
        mesures: dict[str, Any] | None = base.mesures(foyers.b)

        assert mesures is not None
        assert mesures["joint_lu"] is False and mesures["requetes_24h_jusqu_au_premier_429"] is None
        assert mesures["en_tetes_psu_exiges"] == [] and mesures["types_de_solde"] == []


def test_n15_compte_les_virements_sortants_perso_et_ceux_qui_nomment_le_joint(foyers: Foyers) -> None:
    with comme(foyers.admin, None):
        la_preuve_du_foyer_a(foyers)
        base = script.BasePsycopg(foyers.admin)

        assert base.n15(foyers.a, "COMPTE JOINT SAM ET LÉA") == (2, 1)
        assert base.n15(foyers.a, "LIVRET") == (2, 1)
        assert base.n15(foyers.b, "LIVRET") == (0, 0)


def test_la_preuve_ne_peut_rien_ecrire() -> None:
    with script.ouvre_la_preuve(DSN_ADMIN) as base:
        assert isinstance(base, script.BasePsycopg)
        assert base.mesures(uuid4()) is None
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            base._cx.execute("create temporary table t (i int)")
