"""Ce que l'assistant lit du Budget (plan socle 0.5 IA, I5b ; 0581) : `public.ia_lit_le_budget()`.

Une projection des lectures du Budget pour Popote (0226) : le mois, le reste, ma part, les postes et toutes
les charges du foyer, « à moi » comprises (B-C4), chacune dite commune, à moi ou à l'autre, jamais par son
prénom.
Aucune opération : celles du perso ne se lisent que par `budget_lit_perso`, jamais dans un agrégat (D40).

Le budget de Sam et Léa commence en novembre ; on joue le vendredi 13 novembre. Données inventées.
"""

import json
import re
from typing import Any
from uuid import UUID

import pytest
from _budget_etat import VENDREDI_13
from _budget_foyers import Foyers, appelle, appelle_a, pose
from _budget_point import charge, commence_avec_les_courses, operation
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

LIT = "select public.ia_lit_le_budget()"
UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Ce qui ne sort jamais d'ici : les libellés des opérations (le joint comme le perso de Léa), les prénoms, et
# le revenu de Léa (1 400 €).
TEMOINS = ("TEMOINJOINT", "temoinjoint", "TEMOINPERSO", "temoinperso", "Sam Durand", "Léa Martin", "140000")


def lit(personne: UUID) -> dict[str, Any]:
    return appelle_a(personne, VENDREDI_13, LIT)


@pytest.fixture
def budget(duo: Foyers) -> Foyers:
    """Le budget de novembre ; une charge à Sam, une à Léa, une opération du joint et une du perso de Léa."""
    commence_avec_les_courses(duo)
    duo.admin.execute(
        "update public.user_profile set display_name = case id when %s then 'Sam Durand'"
        " else 'Léa Martin' end where id in (%s, %s)",
        (duo.sam, duo.sam, duo.lea),
    )
    pose(
        duo,
        scope="seat",
        owner_seat_id=duo.place_sam,
        label="Cinema",
        natural_key="cinema",
        amount_cents=4321,
    )
    pose(
        duo, scope="seat", owner_seat_id=duo.place_lea, label="Danse", natural_key="danse", amount_cents=3500
    )
    operation(
        duo, -3000, "2026-11-09", genre="post", charge_id=charge(duo, "courses"), libelle="CB TEMOINJOINT"
    )
    operation(duo, -6789, "2026-11-10", etat="to_tell", titulaire=duo.lea, libelle="CB TEMOINPERSO")
    return duo


def cents(montant: dict[str, Any] | None) -> int | None:
    return None if montant is None else int(montant["amount_cents"])


def test_le_mois_le_reste_ma_part_et_les_postes_sont_ceux_de_b1(budget: Foyers) -> None:
    for personne in (budget.sam, budget.lea):
        b1 = appelle_a(personne, VENDREDI_13, "select public.budget_etat()")
        lu = lit(personne)
        assert lu["status"] == "ok"
        assert (lu["month"], lu["days_left"], lu["setup"]) == (
            b1["month"],
            b1["days_left"],
            b1["setup"]["state"],
        )
        fin = b1["to_finish"]
        assert lu["to_finish"] == {
            "mode": fin["mode"],
            "state": fin["state"],
            "amount_cents": cents(fin["amount"]),
            "per_day_cents": cents(fin["per_day"]),
        }
        assert lu["my_share"] == {
            "state": b1["my_share"]["state"],
            "amount_cents": cents(b1["my_share"]["amount"]),
        }
        assert lu["posts"] == [
            {
                "label": p["label"],
                "planned_cents": cents(p["planned"]),
                "spent_cents": cents(p["spent"]),
                "over_by_cents": cents(p["over_by"]),
            }
            for p in b1["posts"]
        ]
        assert lu["posts_total"] == len(b1["posts"])
    assert lit(budget.sam)["my_share"] != lit(budget.lea)["my_share"]
    assert lit(budget.sam)["posts"] == [
        {"label": "Courses", "planned_cents": 40000, "spent_cents": 3000, "over_by_cents": None}
    ]


def test_toutes_les_charges_du_foyer_se_lisent_a_moi_a_l_autre_ou_communes(budget: Foyers) -> None:
    en_base = budget.admin.execute(
        "select count(*) from public.budget_charge where household_id = %s", (budget.a,)
    ).fetchone()
    assert en_base is not None
    for personne, a_sam in ((budget.sam, "me"), (budget.lea, "other")):
        lu = lit(personne)
        assert lu["charges_total"] == en_base[0] == len(lu["charges"])
        a_qui = {c["label"]: c["owner"] for c in lu["charges"]}
        assert a_qui["Courses"] == "household"
        assert a_qui["Cinema"] == a_sam
        assert a_qui["Danse"] == ("other" if a_sam == "me" else "me")
        cinema = next(c for c in lu["charges"] if c["label"] == "Cinema")
        assert cinema == {
            "label": "Cinema",
            "owner": a_sam,
            "amount_cents": 4321,
            "period": "month",
            "due_month": None,
            "nature": "fixed",
        }


def test_ni_operation_ni_prenom_ni_revenu_ni_identifiant(budget: Foyers) -> None:
    for personne in (budget.sam, budget.lea):
        lu = json.dumps(lit(personne), ensure_ascii=False)
        assert not [temoin for temoin in TEMOINS if temoin in lu]
        assert not UUID_PATTERN.search(lu)


def test_les_listes_sont_bornees_et_le_total_dit_le_reste(budget: Foyers) -> None:
    for rang in range(60):
        pose(budget, label=f"Abonnement {rang:02d}", natural_key=f"abonnement-{rang}", amount_cents=100)
    lu = lit(budget.sam)
    assert len(lu["charges"]) == 50
    assert lu["charges_total"] == 60 + 11


def test_un_autre_foyer_ne_lit_rien_du_notre(budget: Foyers, fabrique: Fabrique) -> None:
    eve = fabrique.personne(fabrique.foyer()).id
    appelle(eve, "select public.budget_demarre()")
    lu = lit(eve)
    assert lu["status"] == "ok"
    assert lu["posts"] == [] and lu["charges"] == [] and lu["my_share"] is None
    assert "Cinema" not in json.dumps(lu)


def test_sans_foyer_rien(budget: Foyers, fabrique: Fabrique) -> None:
    assert lit(fabrique.compte()) == {"status": "aucun_foyer"}


def test_une_lecture_sans_parametre_ouverte_a_authenticated_seul(duo: Foyers) -> None:
    ligne = duo.admin.execute(
        "select p.pronargs, p.prosecdef, p.proconfig, p.provolatile,"
        " has_function_privilege('authenticated', p.oid, 'execute'),"
        " has_function_privilege('anon', p.oid, 'execute'),"
        " has_function_privilege('service_role', p.oid, 'execute'),"
        " has_function_privilege('popote_api', p.oid, 'execute')"
        " from pg_proc p where p.oid = to_regprocedure('public.ia_lit_le_budget()')"
    ).fetchone()
    assert ligne == (0, False, ['search_path=""'], "s", True, False, False, False)
