"""Ce que les tests de l'assistant contre la base partagent : les réglages de l'instance qu'ils posent, le
miroir des chaînes, d'où se lit la disponibilité de Popote, et une tâche qu'aucun maillon admis ne sert."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from _fabrique import Fabrique
from psycopg import sql
from psycopg.types.json import Jsonb

from popote_api.ia.llm_config import LlmConfig

DAY_CAP = 1_000_000
SETTINGS = (
    "assistant_actif",
    "ia_plafond_jour_microusd",
    "ia_plafond_foyer_max_eur",
    "ia_solde_prepaye_microusd",
    "llm_global_monthly_cap_eur",
    "ia_paliers_coupes",
    "ia_seuil_jaune_pct",
)
MIRROR_TABLES = ("ia_config_miroir", "ia_chaine_maillon", "ia_maillon_limite")


def closed(config: LlmConfig, task: str) -> LlmConfig:
    """`config` sans aucun maillon admis pour `task` : une tâche que Popote ne sait pas encore faire."""
    chain = tuple(entry.model_copy(update={"admission": None}) for entry in config.chains[task])
    return config.model_copy(update={"chains": {**config.chains, task: chain}})


@contextmanager
def instance_locked(admin: psycopg.Connection[tuple[Any, ...]]) -> Iterator[None]:
    """Les réglages de l'instance et le miroir sont communs à toute la base : les tests qui les posent ou les
    lisent passent un à un, les autres processus attendent. Un seul verrou pour les deux, pris sur la
    connexion d'administration du test, où il se reprend sans attendre : deux verrous pris dans des ordres
    différents s'interbloqueraient."""
    admin.execute("select pg_advisory_lock(hashtext('popote-tests-instance'))")
    try:
        yield
    finally:
        admin.execute("select pg_advisory_unlock(hashtext('popote-tests-instance'))")


class Settings:
    """Les réglages de l'instance qu'un test pose ; la fixture les remet comme avant."""

    def __init__(self, admin: psycopg.Connection[tuple[object, ...]]) -> None:
        self._admin = admin

    def set(self, key: str, value: dict[str, Any]) -> None:
        self._admin.execute(
            "insert into public.instance_setting (key, value) values (%s, %s)"
            " on conflict (key) do update set value = excluded.value",
            (key, json.dumps(value)),
        )

    def amount(self, key: str) -> int:
        row = self._admin.execute(
            "select (value ->> 'amount')::bigint from public.instance_setting where key = %s", (key,)
        ).fetchone()
        assert row is not None
        return int(row[0])  # type: ignore[call-overload]


@pytest.fixture
def settings(fabrique: Fabrique) -> Iterator[Settings]:
    admin = fabrique.admin
    with instance_locked(admin):
        saved = admin.execute(
            "select key, value from public.instance_setting where key = any(%s)", (list(SETTINGS),)
        ).fetchall()
        reglages = Settings(admin)
        reglages.set("assistant_actif", {"enabled": True})
        reglages.set("ia_plafond_jour_microusd", {"amount": DAY_CAP})
        reglages.set("ia_plafond_foyer_max_eur", {"amount": 15})
        reglages.set("ia_solde_prepaye_microusd", {"amount": 10**12})
        reglages.set("llm_global_monthly_cap_eur", {"amount": 10**6})
        reglages.set("ia_paliers_coupes", {"tiers": []})
        try:
            yield reglages
        finally:
            # D'un bloc : un test qui lit sans le verrou ne voit jamais l'instance sans ses réglages.
            with admin.transaction():
                admin.execute("delete from public.instance_setting where key = any(%s)", (list(SETTINGS),))
                for key, value in saved:
                    admin.execute(
                        "insert into public.instance_setting (key, value) values (%s, %s)",
                        (key, json.dumps(value)),
                    )


@pytest.fixture
def mirror(fabrique: Fabrique) -> Iterator[psycopg.Connection[tuple[Any, ...]]]:
    """Le miroir vidé pour le test, puis remis tel qu'il était : la pile locale sert à d'autres bancs.

    Popote s'y juge disponible : il passe sous le verrou de l'instance."""
    admin = fabrique.admin
    tables = {table: sql.Identifier("public", table) for table in MIRROR_TABLES}
    with instance_locked(admin):
        saved = {
            table: admin.execute(sql.SQL("select to_jsonb(t) from {} t").format(name)).fetchall()
            for table, name in tables.items()
        }
        for name in tables.values():
            admin.execute(sql.SQL("delete from {}").format(name))
        try:
            yield admin
        finally:
            with admin.transaction():
                for table, name in tables.items():
                    admin.execute(sql.SQL("delete from {}").format(name))
                    for (row,) in saved[table]:
                        admin.execute(
                            sql.SQL(
                                "insert into {name} select * from jsonb_populate_record(null::{name}, %s)"
                            ).format(name=name),
                            (Jsonb(row),),
                        )


@pytest.fixture
def popote_available(mirror: psycopg.Connection[tuple[Any, ...]], settings: Settings) -> Iterator[str]:
    """Popote disponible : un maillon gratuit à soi, sans limite, seul dans la chaîne de `repondre_directe`.
    Rend son nom ; ses états partent avec le test."""
    del settings  # l'assistant allumé, aucun palier coupé
    link = f"groq/essai-{uuid4().hex[:12]}"
    mirror.execute(
        "insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, pire_cas_microusd,"
        " selectionnable, reduit, pire_cas_unites, lignes_requises, lignes_sante)"
        " values ('repondre_directe', 1, %s, 'equivalent', 0, true, false, '{\"requests\": 1}', '{}', '{}')",
        (link,),
    )
    yield link
    mirror.execute("delete from public.ia_maillon_etat where maillon = %s", (link,))
