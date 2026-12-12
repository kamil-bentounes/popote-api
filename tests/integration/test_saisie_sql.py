"""La surface de droits des données de la personne : la saisie (0230) et les habitudes (0241).

`authenticated` lit, les autres n'ont rien, aucun rôle n'écrit. Les écritures passent par des fonctions
`security definer` : un droit d'écriture sur ces tables laisserait un client Supabase encore ouvert noter un
repas ou enregistrer une habitude sans les verrous ni les contrôles de ces fonctions.
"""

import psycopg
import pytest
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]
TABLES = ["public.meal_entry", "public.meal_entry_line", "public.habit", "public.habit_item"]
ROLES = ["anon", "authenticated", "service_role", "popote_api", "popote_internal"]
PRIVILEGES = ["select", "insert", "update", "delete", "truncate", "references", "trigger"]


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("role", ROLES)
def test_seul_authenticated_lit_et_aucun_role_n_ecrit(table: str, role: str, fabrique: Fabrique) -> None:
    accordes = [
        privilege
        for privilege in PRIVILEGES
        if fabrique.admin.execute(
            "select has_table_privilege(%s, %s::regclass, %s)", (role, table, privilege)
        ).fetchone()
        == (True,)
    ]
    assert accordes == (["select"] if role == "authenticated" else [])


@pytest.mark.parametrize("table", TABLES)
def test_la_rls_est_forcee_et_ne_porte_qu_une_lecture(table: str, fabrique: Fabrique) -> None:
    admin: psycopg.Connection[Ligne] = fabrique.admin
    assert admin.execute(
        "select relrowsecurity, relforcerowsecurity from pg_class where oid = %s::regclass", (table,)
    ).fetchone() == (True, True)
    politiques = admin.execute(
        "select polcmd, polroles::regrole[]::text from pg_policy where polrelid = %s::regclass", (table,)
    ).fetchall()
    assert politiques == [("r", "{authenticated}")]
