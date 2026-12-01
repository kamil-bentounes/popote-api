"""Aides des tests du mois gelé : un budget posé et accepté par les deux, à des heures de Paris choisies."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any
from uuid import UUID

import psycopg
from _budget_foyers import Foyers, appelle_a, charges_du_vecteur, comme, revenus, version_du_plan

VALIDE = "select public.budget_valide_le_budget(%s)"
ACCEPTE = "select public.budget_accepte(%s)"
CHOISIT = "select public.budget_choisit_le_partage(%s, %s, %s)"
PREPARE = "select private.budget_prepare_les_virements(%s, %s, %s)"
OUVRE = "select private.budget_ouvre_le_mois(%s, %s, %s)"
NOVEMBRE_15 = "2026-11-15 10:00:00+01"
NOVEMBRE_20 = "2026-11-20 10:00:00+01"
LE_29_A_ZERO_HEURE = "2026-11-29 00:00:00+01"


def pose_le_budget(duo: Foyers, valide_le: str = NOVEMBRE_15, regle: str = "income") -> int:
    """Sam 2 600 €, Léa 1 400 €, huit charges à deux (1 062,40 €) : Sam pose, Léa n'a pas dit « D'accord »."""
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    assert appelle_a(duo.sam, valide_le, CHOISIT, version_du_plan(duo), regle, None)["status"] == "ok"
    resultat = appelle_a(duo.sam, valide_le, VALIDE, version_du_plan(duo))
    assert resultat["status"] == "ok"
    return int(resultat["plan_version"])


def pose_et_accepte(
    duo: Foyers, valide_le: str = NOVEMBRE_15, accepte_le: str = NOVEMBRE_20, regle: str = "income"
) -> int:
    version = pose_le_budget(duo, valide_le, regle)
    assert appelle_a(duo.lea, accepte_le, ACCEPTE, version)["status"] == "ok"
    return version


@contextmanager
def admin_a(duo: Foyers, instant: str, *, garde: bool = True) -> Iterator[psycopg.Cursor[tuple[Any, ...]]]:
    """Une transaction d'administrateur à une heure jouée ; validée par défaut."""
    with comme(duo.admin, None, garde=garde) as curseur:
        curseur.execute("select set_config('popote.maintenant', %s, true)", (instant,))
        yield curseur


def prepare(duo: Foyers, mois: str, instant: str) -> UUID | None:
    with admin_a(duo, instant) as curseur:
        ligne = curseur.execute(PREPARE, (duo.a, mois, instant)).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


def ouvre(duo: Foyers, mois: str, instant: str) -> UUID | None:
    with admin_a(duo, instant) as curseur:
        ligne = curseur.execute(OUVRE, (duo.a, mois, instant)).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


def transferts(duo: Foyers, mois: str) -> list[tuple[Any, ...]]:
    """Par place : part, manque, ajustement, avances, report reçu, montant, report donné, reçu le."""
    return duo.admin.execute(
        "select s.slot, t.share_cents, t.topup_cents, t.adjustment_cents, t.advances_cents, t.carry_in_cents,"
        " t.amount_cents, t.carry_out_cents, t.received_on from public.budget_transfer t"
        " join public.budget_seat s on s.id = t.seat_id where t.household_id = %s and t.month = %s"
        " order by s.slot",
        (duo.a, mois),
    ).fetchall()


def jour(texte: str) -> date:
    return date.fromisoformat(texte)
