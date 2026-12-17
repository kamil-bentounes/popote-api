"""Aides des tests du point du mois : un budget commencé en novembre, des courses, une banque, des opérations.

Sam 2 600 €, Léa 1 400 € ; le vecteur (1 062,40 €, dont la copropriété trimestrielle : 80 € par mois) et
« Courses » (400 €) : 1 462,40 € par mois, parts 951 € et 512 € (0,60 € d'arrondi au coussin à la clôture).
Posé le 15 octobre, accepté le 20 : novembre est le premier mois, décembre est préparé le 29 novembre.
"""

from typing import Any
from uuid import UUID, uuid4

from _budget_etat import LE_1ER_NOVEMBRE, LE_29_OCTOBRE, OCTOBRE_15, OCTOBRE_20, recoit
from _budget_foyers import Foyers, appelle_a, charges_du_vecteur, pose, revenus, version_du_plan
from _budget_mois import ACCEPTE, CHOISIT, LE_29_A_ZERO_HEURE, VALIDE, admin_a, ouvre, prepare

NOVEMBRE, DECEMBRE, JANVIER = "2026-11-01", "2026-12-01", "2027-01-01"
LE_30_NOVEMBRE_A_21_H = "2026-11-30 21:00:00+01"
LE_1ER_DECEMBRE_A_0_H = "2026-12-01 00:00:00+01"
LE_1ER_DECEMBRE_A_7_H = "2026-12-01 07:00:00+01"
LE_1ER_DECEMBRE_A_12_H = "2026-12-01 12:00:00+01"
LIT = "select public.budget_lit_le_point(%s)"
# Les sept charges mensuelles du vecteur : 982,40 € ; la copropriété (240 € au trimestre) compte 80 €.
MENSUELLES = {"charge-0": 60000, "charge-1": 12000, "charge-2": 6000, "charge-3": 3000,
              "charge-4": 2640, "charge-5": 2500, "charge-6": 12100}  # fmt: skip


def commence_avec_les_courses(duo: Foyers) -> UUID:
    """Le budget posé et accepté, novembre ouvert, décembre préparé ; rend la charge « Courses »."""
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    courses = pose(duo, label="Courses", code="groceries", amount_cents=40000, natural_key="courses",
                   nature="post", theme=4)  # fmt: skip
    assert appelle_a(duo.sam, OCTOBRE_15, CHOISIT, version_du_plan(duo), "income", None)["status"] == "ok"
    pose_ = appelle_a(duo.sam, OCTOBRE_15, VALIDE, version_du_plan(duo))
    assert pose_["status"] == "ok"
    assert appelle_a(duo.lea, OCTOBRE_20, ACCEPTE, pose_["plan_version"])["status"] == "ok"
    prepare(duo, NOVEMBRE, LE_29_OCTOBRE)
    ouvre(duo, NOVEMBRE, LE_1ER_NOVEMBRE)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    return courses


def novembre_a_48_euros_de_plus(duo: Foyers) -> UUID:
    """Les virements arrivés, les charges fixes passées et 448 € de courses sur 400 : un manque de 48 € ; rend
    « Courses »."""
    courses = commence_avec_les_courses(duo)
    les_virements_arrivent(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -30000, "2026-11-07", genre="post", charge_id=courses)
    operation(duo, -14800, "2026-11-21", genre="post", charge_id=courses)
    return courses


def les_virements_arrivent(duo: Foyers, mois: str = NOVEMBRE) -> None:
    """Les deux virements du mois arrivent le 2 : son point n'attend rien."""
    for place in (1, 2):
        recoit(duo, place, mois[:8] + "02", mois=mois)


def charge(duo: Foyers, cle: str) -> UUID:
    ligne = duo.admin.execute(
        "select id from public.budget_charge where household_id = %s and natural_key = %s", (duo.a, cle)
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def operation(
    duo: Foyers,
    centimes: int,
    le: str,
    *,
    genre: str | None = None,
    charge_id: UUID | None = None,
    etat: str = "validated",
    titulaire: UUID | None = None,
    libelle: str = "CB",
) -> UUID:
    """Une opération du joint (du compte perso de `titulaire`), rangée et comptée dans le mois de sa date."""
    identifiant = uuid4()
    duo.admin.execute(
        "insert into public.budget_operation (id, household_id, scope, owner_person_id, op_date,"
        " amount_cents, label, dedupe_key, state, label_kind, charge_id, counted_month)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " case when %s = 'validated' then date_trunc('month', %s::date) end)",
        (identifiant, duo.a, "personal" if titulaire else "household", titulaire, le, centimes, libelle,
         uuid4().bytes * 2, etat, genre, charge_id, etat, le),
    )  # fmt: skip
    return identifiant


def passe_les_charges_fixes(duo: Foyers, le: str = "2026-11-05") -> None:
    """Chaque charge mensuelle est débitée de son montant exact."""
    for cle, centimes in MENSUELLES.items():
        operation(duo, -centimes, le, genre="fixed", charge_id=charge(duo, cle))


def banque(duo: Foyers, etat: str = "connected") -> UUID:
    """Le compte joint branché par Sam."""
    identifiant = uuid4()
    duo.admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state, valid_until)"
        " values (%s, %s, %s, 'joint', 'Banque d''exemple', 'FR', %s, now() + interval '90 days')",
        (identifiant, duo.a, duo.sam, etat),
    )
    return identifiant


def lecture(
    duo: Foyers, connexion: UUID, finie_le: str, *, genre: str = "morning", issue: str = "ok"
) -> None:
    duo.admin.execute(
        "insert into public.budget_bank_read (id, connection_id, kind, with_psu, outcome, started_at,"
        " finished_at) values (%s, %s, %s, false, %s, %s::timestamptz - interval '5 minutes', %s)",
        (uuid4(), connexion, genre, issue, finie_le, finie_le),
    )


def coussin(duo: Foyers, centimes: int, mois: str = NOVEMBRE) -> None:
    """Le coussin du foyer reçoit `centimes` (un reste qu'on y a laissé)."""
    with admin_a(duo, LE_1ER_DECEMBRE_A_0_H) as curseur:
        curseur.execute(
            "insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)"
            " values (%s, %s, 'leftover', %s, gen_random_uuid())",
            (duo.a, mois, centimes),
        )


def valide(duo: Foyers, mois: str = NOVEMBRE, *, par: UUID | None = None) -> None:
    """Le point du mois validé par la place de Sam (C9b l'écrit : ici, directement)."""
    with admin_a(duo, LE_1ER_DECEMBRE_A_12_H) as curseur:
        curseur.execute(
            "insert into public.budget_review (household_id, month, opened_at, validated_at,"
            " validated_by_seat_id) values (%s, %s, now(), now(), %s)"
            " on conflict (household_id, month) do update set validated_at = excluded.validated_at,"
            " validated_by_seat_id = excluded.validated_by_seat_id",
            (duo.a, mois, par or duo.place_sam),
        )


def lit(duo: Foyers, mois: str, instant: str, personne: UUID | None = None) -> dict[str, Any]:
    return appelle_a(personne or duo.sam, instant, LIT, mois)


def euros(centimes: int) -> dict[str, Any]:
    return {"amount_cents": centimes, "currency": "EUR"}


def un_mois_avec_un_reste(duo: Foyers, reste: int, mois: str = NOVEMBRE) -> None:
    """Les virements arrivés, les charges fixes passées et des courses qui laissent `reste` centimes sur les
    400 € prévus."""
    courses = duo.admin.execute(
        "select id from public.budget_charge where household_id = %s and natural_key = 'courses'", (duo.a,)
    ).fetchone()
    assert courses is not None
    les_virements_arrivent(duo, mois)
    passe_les_charges_fixes(duo, mois[:8] + "05")
    operation(duo, reste - 40000, mois[:8] + "12", genre="post", charge_id=courses[0])
