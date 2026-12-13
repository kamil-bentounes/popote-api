"""Une migration qui ajoute des types au journal lit la liste de la contrainte et la complète,
sans retirer ceux des autres piles (0185 ; voir `test_architecture.py`)."""

import re
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from psycopg import errors, sql

pytestmark = [pytest.mark.integration, pytest.mark.serie("modifie la table security_event elle-même")]

MIGRATIONS = Path(__file__).parents[2] / "supabase" / "migrations"
BLOC_DU_JOURNAL = re.compile(r"do \$migration\$.*?security_event_kind_check.*?end \$migration\$;", re.DOTALL)
LISTE = "select pg_get_constraintdef(oid) from pg_constraint where conname = 'security_event_kind_check'"


def blocs() -> list[tuple[str, str]]:
    return [
        (chemin.name, bloc.group(0))
        for chemin in sorted(MIGRATIONS.glob("*.sql"))
        for bloc in BLOC_DU_JOURNAL.finditer(chemin.read_text())
    ]


def types_lus(connexion: psycopg.Connection[tuple[object, ...]]) -> set[str]:
    (definition,) = connexion.execute(LISTE).fetchone() or ("",)
    return set(re.findall(r"'([^']+)'::text", str(definition)))


def impose_la_liste(connexion: psycopg.Connection[tuple[object, ...]], types: list[str]) -> None:
    connexion.execute(
        sql.SQL(
            "alter table public.security_event drop constraint security_event_kind_check,"
            " add constraint security_event_kind_check check (kind in ({})) not valid"
        ).format(sql.SQL(", ").join(sql.Literal(t) for t in types))
    )


@pytest.fixture
def transaction() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with connecte(DSN_ADMIN) as connexion:
        connexion.execute("set local lock_timeout = '5s'")
        yield connexion
        connexion.rollback()


def test_au_moins_une_migration_complete_la_liste() -> None:
    assert "0185_quitter_le_foyer.sql" in {nom for nom, _ in blocs()}


@pytest.mark.parametrize(("migration", "bloc"), blocs(), ids=[nom for nom, _ in blocs()])
def test_le_bloc_garde_les_types_des_autres_piles_et_ajoute_les_siens_une_fois(
    transaction: psycopg.Connection[tuple[object, ...]], migration: str, bloc: str
) -> None:
    connus = types_lus(transaction)
    impose_la_liste(transaction, ["type_d_une_autre_pile"])

    transaction.execute(sql.SQL(bloc))
    apres = types_lus(transaction)
    ajoutes = apres - {"type_d_une_autre_pile"}
    assert "type_d_une_autre_pile" in apres, migration
    assert ajoutes, migration
    assert ajoutes <= connus, migration
    assert all(f"'{type_}'" in bloc for type_ in ajoutes), migration
    transaction.execute(sql.SQL(bloc))
    assert types_lus(transaction) == apres, migration


@pytest.mark.parametrize(("migration", "bloc"), blocs(), ids=[nom for nom, _ in blocs()])
def test_un_type_que_le_motif_ne_lit_pas_arrete_la_migration(
    transaction: psycopg.Connection[tuple[object, ...]], migration: str, bloc: str
) -> None:
    impose_la_liste(transaction, [*sorted(types_lus(transaction)), "Type-Illisible"])
    with pytest.raises(errors.RaiseException, match="un type n'a pas été lu"):
        transaction.execute(sql.SQL(bloc))
