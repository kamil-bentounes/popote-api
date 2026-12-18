"""Aides des tests de l'état du Budget (B1) : un budget commencé en novembre, des crochets faussés."""

import json
from typing import Any
from uuid import UUID, uuid4

from _budget_foyers import Foyers, appelle, comme
from _budget_mois import admin_a, ouvre, pose_et_accepte, prepare
from _fabrique import Fabrique
from psycopg import sql

OCTOBRE_15 = "2026-10-15 10:00:00+02"
OCTOBRE_20 = "2026-10-20 10:00:00+02"
LE_29_OCTOBRE = "2026-10-29 00:00:00+01"
LE_1ER_NOVEMBRE = "2026-11-01 08:00:00+01"
VENDREDI_13 = "2026-11-13 21:00:00+01"
ETAT = "select public.budget_etat()"

CROCHETS = {
    "banque": "private.budget_etat_banque(p_foyer uuid, p_personne uuid, p_now timestamptz)",
    "operations": "private.budget_etat_operations(p_foyer uuid, p_personne uuid, p_mois date)",
    "avances": "private.budget_etat_avances(p_foyer uuid, p_personne uuid, p_mois date)",
    "point": "private.budget_etat_du_point(p_foyer uuid, p_mois date, p_now timestamptz)",
    "reste": "private.budget_etat_du_reste(p_foyer uuid, p_personne uuid, p_now timestamptz)",
    "perso": "private.budget_etat_du_perso(p_foyer uuid, p_personne uuid)",
}


def commence_en_novembre(duo: Foyers) -> None:
    """Sam 2 600 €, Léa 1 400 €, huit charges : posé le 15 octobre, accepté le 20, novembre ouvert."""
    pose_et_accepte(duo, OCTOBRE_15, OCTOBRE_20)
    prepare(duo, "2026-11-01", LE_29_OCTOBRE)
    ouvre(duo, "2026-11-01", LE_1ER_NOVEMBRE)


def voit(duo: Foyers, *libelles: str, etat_operation: str = "validated", le: str = "2026-11-05") -> None:
    """Les prélèvements de ces charges sur le joint, rangés par le classement (`proposed`) ou validés."""
    with admin_a(duo, VENDREDI_13) as curseur:
        curseur.execute(
            "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key,"
            " state, label_kind, charge_id, counted_month, estimated)"
            " select c.household_id, %(le)s::date, -c.amount_cents, 'PRLV ' || c.label,"
            " sha256(convert_to(c.id::text || %(le)s::date, 'UTF8')), %(etat)s, 'fixed', c.id,"
            " date_trunc('month', %(le)s::date), false"
            " from public.budget_charge c where c.household_id = %(foyer)s and c.label = any (%(libelles)s)",
            {"foyer": duo.a, "le": le, "etat": etat_operation, "libelles": list(libelles)},
        )


def voit_les_charges_mensuelles(duo: Foyers, *, sauf: tuple[str, ...] = ()) -> None:
    """Les charges fixes de chaque mois, sauf `sauf`, sont passées en novembre : leur réserve vaut 0."""
    libelles = duo.admin.execute(
        "select array_agg(label) from public.budget_charge"
        " where household_id = %s and nature = 'fixed' and period = 'month' and not label = any (%s)",
        (duo.a, list(sauf)),
    ).fetchone()
    assert libelles is not None
    voit(duo, *libelles[0])


def etat(duo: Foyers, personne: UUID, instant: str, **crochets: dict[str, Any]) -> dict[str, Any]:
    """B1 comme la personne à l'heure jouée ; `crochets` remplace ce que les tâches suivantes fourniront."""
    with comme(duo.admin, personne) as curseur:
        for nom, valeur in crochets.items():
            curseur.execute(
                sql.SQL(
                    "create or replace function {} returns jsonb language sql stable"
                    " as $f$ select {}::jsonb $f$"
                ).format(sql.SQL(CROCHETS[nom]), sql.Literal(json.dumps(valeur)))
            )
        curseur.execute("select set_config('popote.maintenant', %s, true)", (instant,))
        curseur.execute("set local role authenticated")
        ligne = curseur.execute(ETAT).fetchone()
    assert ligne is not None
    resultat: dict[str, Any] = ligne[0]
    return resultat


def sans_banque_pour_finir(duo: Foyers, instant: str) -> tuple[int, int]:
    """Sans banque, lu par Léa : le solde estimé du joint et « Pour finir le mois »."""
    bloc = etat(duo, duo.lea, instant)["to_finish"]
    assert (bloc["mode"], bloc["balance_kind"]) == ("finish", "estimated")
    return int(bloc["balance"]["amount_cents"]), int(bloc["amount"]["amount_cents"])


def banque(
    solde: int, *, en_attente: int = 0, lecture: str = "fresh", etat_banque: str = "connected"
) -> dict[str, Any]:
    """Le crochet de la banque : un compte joint lu, avec son solde comptable."""
    lu = {"connected": True, "read_state": lecture, "read_at": "2026-11-13T20:00:07+00:00"}
    solde_lu = {"balance_cents": solde, "balance_kind": "ITBD", "pending_debit_cents": en_attente}
    return {
        "bank": {
            "state": etat_banque, "bank_name": "Banque d'exemple", "granted_by": None, "valid_until": None,
            "access_days_left": 180, "can_take_over": False, "unreachable_since": None, "consents": [],
        },
        "reading": lu | solde_lu | {"pending_charge_ids": [], "partial": False},
    }  # fmt: skip


def recoit(duo: Foyers, slot: int, le: str, *, cents: int | None = None, mois: str = "2026-11-01") -> None:
    """Le virement du mois de la place est reçu à la date dite (pour `cents` si c'est en partie)."""
    with admin_a(duo, VENDREDI_13) as curseur:
        curseur.execute("select private.budget_autorise('reception', true)")
        curseur.execute(
            "update public.budget_transfer t set received_cents = coalesce(%s, t.amount_cents),"
            " received_on = case when %s::bigint is null then %s::date end"
            " from public.budget_seat s where s.id = t.seat_id and s.slot = %s and t.household_id = %s"
            " and t.month = %s",
            (cents, cents, le, slot, duo.a, mois),
        )


def annonce(duo: Foyers, slot: int) -> None:
    with admin_a(duo, VENDREDI_13) as curseur:
        curseur.execute("select private.budget_autorise('annonce', true)")
        curseur.execute(
            "update public.budget_transfer t"
            " set announced_at = '2026-11-02 08:10:00+01', announced_source = 'declared'"
            " from public.budget_seat s"
            " where s.id = t.seat_id and s.slot = %s and t.household_id = %s and t.month = '2026-11-01'",
            (slot, duo.a),
        )


def sans_virement_en_retard(duo: Foyers) -> None:
    """Les deux virements de novembre sont reçus le 2 : ni retard, ni attente."""
    recoit(duo, 1, "2026-11-02")
    recoit(duo, 2, "2026-11-03")


def sam_et_la_place_de_lea(fabrique: Fabrique) -> Foyers:
    """Sam seul dans son foyer ; la place de Léa existe, sans personne : elle n'a pas encore rejoint."""
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, "select public.budget_demarre()")
    appelle(sam, "select public.budget_pose_une_place(%s, 'Léa')", uuid4())
    places = fabrique.admin.execute(
        "select id from public.budget_seat where household_id = %s order by slot", (foyer,)
    ).fetchall()
    return Foyers(fabrique.admin, foyer, sam, uuid4(), foyer, sam, places[0][0], places[1][0], places[0][0])
