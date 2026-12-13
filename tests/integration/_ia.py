"""Ce que les tests de l'assistant contre la base partagent : les réglages de l'instance qu'ils posent, et le
miroir des chaînes, d'où se lit la disponibilité de Popote."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from _fabrique import Fabrique
from psycopg import sql
from psycopg.types.json import Jsonb

DAY_CAP = 1_000_000
SETTINGS = (
    "assistant_actif",
    "ia_plafond_jour_microusd",
    "ia_plafond_foyer_max_eur",
    "ia_solde_prepaye_microusd",
    "llm_global_monthly_cap_eur",
    "ia_paliers_coupes",
)
MIRROR_TABLES = ("ia_config_miroir", "ia_chaine_maillon", "ia_maillon_limite")
# Réglages et miroir sont communs à toute la base : les tests qui les posent passent un à un, les autres
# processus attendent ce verrou. Une seule clé, réentrante dans la session d'un test, pour que poser l'un puis
# l'autre (`popote_available`) ne s'interbloque pas avec un test qui ne pose que l'un des deux.
LOCK = "select pg_advisory_lock(hashtext('popote-tests-reglages-et-miroir'))"
UNLOCK = "select pg_advisory_unlock(hashtext('popote-tests-reglages-et-miroir'))"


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
    admin.execute(LOCK)
    try:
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
            admin.execute("delete from public.instance_setting where key = any(%s)", (list(SETTINGS),))
            restore = "insert into public.instance_setting (key, value) values (%s, %s)"
            for key, value in saved:
                admin.execute(restore, (key, json.dumps(value)))
    finally:
        admin.execute(UNLOCK)


@pytest.fixture
def mirror(fabrique: Fabrique) -> Iterator[psycopg.Connection[tuple[Any, ...]]]:
    """Le miroir vidé pour le test, puis remis tel qu'il était : la pile locale sert à d'autres bancs.

    Popote s'y juge disponible."""
    admin = fabrique.admin
    tables = {table: sql.Identifier("public", table) for table in MIRROR_TABLES}
    admin.execute(LOCK)
    try:
        saved = {
            table: admin.execute(sql.SQL("select to_jsonb(t) from {} t").format(name)).fetchall()
            for table, name in tables.items()
        }
        for name in tables.values():
            admin.execute(sql.SQL("delete from {}").format(name))
        try:
            yield admin
        finally:
            for table, name in tables.items():
                admin.execute(sql.SQL("delete from {}").format(name))
                for (row,) in saved[table]:
                    admin.execute(
                        sql.SQL(
                            "insert into {name} select * from jsonb_populate_record(null::{name}, %s)"
                        ).format(name=name),
                        (Jsonb(row),),
                    )
    finally:
        admin.execute(UNLOCK)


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
