"""Ce que les tests de l'assistant contre la base partagent : les réglages de l'instance qu'ils posent."""

import json
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from _fabrique import Fabrique

DAY_CAP = 1_000_000
SETTINGS = (
    "assistant_actif",
    "ia_plafond_jour_microusd",
    "ia_plafond_foyer_max_eur",
    "ia_solde_prepaye_microusd",
    "llm_global_monthly_cap_eur",
)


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
    saved = admin.execute(
        "select key, value from public.instance_setting where key = any(%s)", (list(SETTINGS),)
    ).fetchall()
    reglages = Settings(admin)
    reglages.set("assistant_actif", {"enabled": True})
    reglages.set("ia_plafond_jour_microusd", {"amount": DAY_CAP})
    reglages.set("ia_plafond_foyer_max_eur", {"amount": 15})
    reglages.set("ia_solde_prepaye_microusd", {"amount": 10**12})
    reglages.set("llm_global_monthly_cap_eur", {"amount": 10**6})
    try:
        yield reglages
    finally:
        admin.execute("delete from public.instance_setting where key = any(%s)", (list(SETTINGS),))
        for key, value in saved:
            admin.execute(
                "insert into public.instance_setting (key, value) values (%s, %s)", (key, json.dumps(value))
            )
