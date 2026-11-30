"""Les tables de la mise en place du Budget (migration 0157) : lecture du foyer, écriture fermée, droits."""

from uuid import uuid4

import pytest
from _budget_foyers import Foyers, comme, pose
from _connexions import DSN_API, connecte
from psycopg import errors, sql

pytestmark = pytest.mark.integration

# ── la lecture et l'écriture ──────────────────────────────────────────────────────────────────────


def test_chaque_membre_lit_tout_son_foyer_et_rien_d_un_autre(foyers: Foyers) -> None:
    pose(foyers, label="Internet d'Eve", natural_key="internet-eve", household_id=foyers.b)
    pose(foyers, label="Internet à deux")
    pose(foyers, scope="seat", owner_seat_id=foyers.place_lea, label="Forfait de Léa", natural_key="forfait")
    for lecteur in (foyers.sam, foyers.lea):
        with comme(foyers.admin, lecteur, role="authenticated") as curseur:
            assert curseur.execute("select count(*) from public.budget_seat").fetchone() == (2,)
            assert curseur.execute("select count(*) from public.budget_plan").fetchone() == (1,)
            libelles = {
                ligne[0] for ligne in curseur.execute("select label from public.budget_charge").fetchall()
            }
            assert libelles == {"Internet à deux", "Forfait de Léa"}
    with comme(foyers.admin, foyers.eve, role="authenticated") as curseur:
        libelles = {
            ligne[0] for ligne in curseur.execute("select label from public.budget_charge").fetchall()
        }
        assert libelles == {"Internet d'Eve"}
        assert curseur.execute("select count(*) from public.budget_seat").fetchone() == (1,)


@pytest.mark.parametrize("table", ["budget_plan", "budget_seat", "budget_charge"])
def test_personne_ne_lit_sans_foyer_ni_sans_etre_connecte(foyers: Foyers, table: str) -> None:
    with comme(foyers.admin, uuid4(), role="authenticated") as curseur:
        assert curseur.execute(
            sql.SQL("select count(*) from public.{}").format(sql.Identifier(table))
        ).fetchone() == (0,)
    with pytest.raises(errors.InsufficientPrivilege), comme(foyers.admin, None, role="anon") as curseur:
        curseur.execute(sql.SQL("select 1 from public.{}").format(sql.Identifier(table)))


@pytest.mark.parametrize(
    "ecriture",
    [
        "insert into public.budget_plan (household_id) values (gen_random_uuid())",
        "update public.budget_plan set draft_step = 'charges'",
        "delete from public.budget_plan",
        "insert into public.budget_seat (household_id, slot) values (gen_random_uuid(), 1)",
        "update public.budget_seat set income_cents = 1",
        "delete from public.budget_seat",
        "update public.budget_charge set label = 'x'",
        "delete from public.budget_charge",
    ],
)
def test_aucune_ecriture_directe_pour_un_membre_ni_pour_le_service(foyers: Foyers, ecriture: str) -> None:
    pose(foyers)
    for role in ("authenticated", "service_role"):
        with (
            pytest.raises(errors.InsufficientPrivilege),
            comme(foyers.admin, foyers.sam, role=role) as curseur,
        ):
            curseur.execute(ecriture)


def test_seul_select_est_accorde_et_aucune_politique_n_ecrit(foyers: Foyers) -> None:
    lignes = foyers.admin.execute(
        """select t.relname, r.rolname, p.privilege,
                  has_table_privilege(r.oid, t.oid, p.privilege)
             from pg_class t join pg_namespace n on n.oid = t.relnamespace
             cross join pg_roles r
             cross join (values ('select'), ('insert'), ('update'), ('delete'), ('truncate'),
                                ('references'), ('trigger')) as p (privilege)
            where n.nspname = 'public' and t.relname in ('budget_plan', 'budget_seat', 'budget_charge')
              and r.rolname in ('authenticated', 'service_role', 'popote_api', 'popote_internal', 'anon')"""
    ).fetchall()
    accordes = {(table, role, droit) for table, role, droit, accorde in lignes if accorde}
    assert accordes == {
        (table, "authenticated", "select") for table in ("budget_plan", "budget_seat", "budget_charge")
    }
    politiques = foyers.admin.execute(
        "select count(*) from pg_policies where tablename in ('budget_plan', 'budget_seat', 'budget_charge')"
        " and cmd <> 'SELECT'"
    ).fetchone()
    assert politiques == (0,)


def test_le_role_de_l_api_ne_lit_ni_n_ecrit_sans_prendre_la_personne() -> None:
    with connecte(DSN_API) as cx:
        for requete in ("select 1 from public.budget_plan", "delete from public.budget_charge"):
            with pytest.raises(errors.InsufficientPrivilege):
                cx.execute(requete)
            cx.rollback()


def test_les_fonctions_de_garde_ne_sont_executables_par_aucun_role(foyers: Foyers) -> None:
    lignes = foyers.admin.execute(
        """select p.proname, r.rolname, has_function_privilege(r.oid, p.oid, 'execute')
             from pg_proc p join pg_namespace n on n.oid = p.pronamespace
             cross join pg_roles r
            where n.nspname = 'private' and p.proname like 'budget\\_%%'
              and r.rolname in ('authenticated', 'service_role', 'popote_api', 'popote_internal', 'anon')"""
    ).fetchall()
    assert {nom for nom, _, _ in lignes} >= {
        "budget_garde_le_plan",
        "budget_garde_la_place",
        "budget_garde_la_charge",
        "budget_avance_la_version",
    }
    assert not [ligne for ligne in lignes if ligne[2]]


def test_l_export_de_la_personne_rend_le_budget_de_son_foyer_et_rien_d_un_autre(foyers: Foyers) -> None:
    pose(foyers, label="Internet à deux")
    pose(foyers, household_id=foyers.b, label="Internet d'Eve", natural_key="eve")
    with comme(foyers.admin, foyers.lea, role="authenticated") as curseur:
        ligne = curseur.execute("select public.export_my_data()").fetchone()
    assert ligne is not None
    export = ligne[0]
    assert [seat["income_cents"] for seat in export["budget_seats"]] == [260000, 260000]
    assert [plan["household_id"] for plan in export["budget_plans"]] == [str(foyers.a)]
    assert [charge["label"] for charge in export["budget_charges"]] == ["Internet à deux"]
