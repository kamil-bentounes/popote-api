"""Les tables du checkpointer de LangGraph sont les nôtres (migration 0317) : leur forme doit rester celle
que `AsyncPostgresSaver` attend. Une montée de `langgraph-checkpoint-postgres` qui ajoute une migration ou
change une table fait échouer ce test tant qu'une migration à nous ne l'a pas portée (`setup()` n'est jamais
appelé : le rôle de l'API ne crée rien).

La référence est jouée dans un schéma jetable, dans une transaction annulée (`CONCURRENTLY` retiré : il ne
passe pas dans une transaction et ne change pas la forme de l'index).
"""

from collections.abc import Iterator

import psycopg
import pytest
from _connexions import DSN_ADMIN
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import sql

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]
TABLES = ("checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes")
REFERENCE = "ddl_de_langgraph"


def forme(admin: psycopg.Connection[Ligne], schema: str) -> dict[str, object]:
    """Colonnes (type, nullité, défaut), contraintes et index des quatre tables, sans le nom du schéma."""
    colonnes = admin.execute(
        "select table_name, column_name, data_type, is_nullable, column_default"
        " from information_schema.columns where table_schema = %s and table_name = any(%s)"
        " order by table_name, ordinal_position",
        (schema, list(TABLES)),
    ).fetchall()
    contraintes = admin.execute(
        "select r.relname, c.conname, c.contype, pg_get_constraintdef(c.oid)"
        " from pg_constraint c join pg_class r on r.oid = c.conrelid"
        " join pg_namespace n on n.oid = r.relnamespace"
        " where n.nspname = %s and r.relname = any(%s) order by 1, 2",
        (schema, list(TABLES)),
    ).fetchall()
    index = admin.execute(
        "select tablename, indexname, replace(indexdef, %s, '')"
        " from pg_indexes where schemaname = %s and tablename = any(%s) order by 1, 2",
        (f"{schema}.", schema, list(TABLES)),
    ).fetchall()
    return {"colonnes": colonnes, "contraintes": contraintes, "index": index}


@pytest.fixture
def admin() -> Iterator[psycopg.Connection[Ligne]]:
    with psycopg.connect(DSN_ADMIN) as connexion:
        yield connexion
        connexion.rollback()


def test_la_migration_porte_toutes_les_versions_du_saver(admin: psycopg.Connection[Ligne]) -> None:
    versions = [ligne[0] for ligne in admin.execute("select v from public.checkpoint_migrations order by v")]
    assert versions == list(range(len(AsyncPostgresSaver.MIGRATIONS)))


def test_les_tables_ont_la_forme_que_le_saver_cree(admin: psycopg.Connection[Ligne]) -> None:
    admin.execute(sql.SQL("create schema {}").format(sql.Identifier(REFERENCE)))
    admin.execute(sql.SQL("set local search_path to {}").format(sql.Identifier(REFERENCE)))
    for migration in AsyncPostgresSaver.MIGRATIONS:
        admin.execute(migration.replace("CONCURRENTLY ", ""))
    admin.execute("reset search_path")
    assert forme(admin, "public") == forme(admin, REFERENCE)
