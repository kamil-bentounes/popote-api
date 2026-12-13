"""Tests des garde-fous de ops/preuve_supavisor_checkpointer.py, sans réseau ni base."""

import hashlib
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import preuve_supavisor_checkpointer as preuve

REF = "abcdefghijklmnopqrst"
PASSWORD = "mot-de-passe-de-test-0123456789"
ESSAI = {"ESSAI_REF": REF, "ESSAI_PW_API": PASSWORD, "ESSAI_DB_PASSWORD": PASSWORD}


@pytest.fixture
def essai_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preuve, "EMPREINTE_DE_LA_REFERENCE_D_ESSAI", hashlib.sha256(REF.encode()).hexdigest())


class FakeCursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row


class FakeAdminConnection:
    def __init__(self, mark: str | None) -> None:
        self.mark = mark
        self.executed: list[str] = []

    def __enter__(self) -> "FakeAdminConnection":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> FakeCursor:
        self.executed.append(sql)
        return FakeCursor(None if self.mark is None else (self.mark,))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield


class FakeAsyncCursor:
    def __init__(self, row: tuple[Any, ...]) -> None:
        self.row = row

    async def fetchone(self) -> tuple[Any, ...]:
        return self.row


class FakePool:
    def __init__(self, schema: str) -> None:
        self.schema = schema
        self.executed: list[str] = []

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    @asynccontextmanager
    async def connection(self) -> AsyncIterator["FakePool"]:
        yield self

    async def execute(self, sql: str, params: Any = ()) -> FakeAsyncCursor:
        self.executed.append(sql)
        return FakeAsyncCursor((self.schema,))


def run(argv: list[str], environ: dict[str, str]) -> tuple[int, str]:
    lines: list[str] = []
    code = preuve.main(argv, environ, lines.append)
    return code, "\n".join(lines)


def test_refuse_un_projet_qui_n_est_pas_l_essai(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_connection(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("aucune connexion ne doit partir")

    monkeypatch.setattr(preuve, "api_pool", no_connection)
    monkeypatch.setattr(psycopg, "connect", no_connection)

    for argv in (["etape", "init", "fil"], ["prepare"], ["nettoie"]):
        code, output = run(argv, {**ESSAI, "LANGGRAPH_STRICT_MSGPACK": "true"})
        assert code == 2
        assert "ne désigne pas le projet d'essai" in output


def test_une_etape_ne_touche_aucune_table_hors_du_schema_jetable(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool(schema="public")
    monkeypatch.setattr(preuve, "api_pool", lambda conninfo, size: pool)

    code, output = run(
        ["etape", "init", "fil"],
        {"PREUVE_DSN": "postgresql://localhost/jetable", "LANGGRAPH_STRICT_MSGPACK": "true"},
    )

    assert code == 2
    assert "aucune table n'est touchée" in output
    assert pool.executed == ["select current_schema()"]


@pytest.mark.usefixtures("essai_reference")
def test_nettoie_ne_supprime_pas_un_schema_sans_la_marque_de_la_preuve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = FakeAdminConnection(mark="un schéma de quelqu'un d'autre")
    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: connection)

    code, output = run(["nettoie"], ESSAI)

    assert code == 2
    assert "ne porte pas la marque" in output
    assert not [sql for sql in connection.executed if "drop" in sql]


@pytest.mark.usefixtures("essai_reference")
def test_prepare_ne_reprend_pas_un_schema_existant(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = FakeAdminConnection(mark=preuve.SCHEMA_MARK)
    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: connection)

    code, output = run(["prepare"], ESSAI)

    assert code == 2
    assert "existe déjà" in output
    assert not [sql for sql in connection.executed if "create" in sql or "grant" in sql]


@pytest.mark.usefixtures("essai_reference")
def test_une_erreur_de_la_base_n_affiche_ni_la_reference_ni_le_mot_de_passe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused(**kwargs: Any) -> None:
        raise psycopg.OperationalError(
            f'password authentication failed for user "{kwargs["user"]}" (password {kwargs["password"]})'
        )

    monkeypatch.setattr(psycopg, "connect", refused)

    code, output = run(["prepare"], ESSAI)

    assert code == 2
    assert "OperationalError" in output
    assert REF not in output
    assert PASSWORD not in output
