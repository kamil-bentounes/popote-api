"""Le quota de dépense de l'assistant vu de `quota.py` (migration 0310) : réserver, régler, refuser.

Les cas de concurrence, de droits, de fenêtre et de taux sont dans `tests/db/ia-quota.test.ts`.
"""

import json
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _fabrique import Fabrique, Personne

from popote_api.ia import quota
from popote_api.ia.llm_config import load_llm_config
from popote_api.ia.quota import Granted, RefusalCause, Refused
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

DAY_CAP = 1_000_000
PERSON_CAP = 600_000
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


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def windows(fabrique: Fabrique) -> tuple[datetime, datetime, datetime, datetime]:
    """Le début et la fin du jour, puis du mois, en cours."""
    row = fabrique.admin.execute(
        "select debut_jour, fin_jour, debut_mois, fin_mois from private.ia_fenetres(public.maintenant())"
    ).fetchone()
    assert row is not None
    return row  # type: ignore[return-value]


def household_day(fabrique: Fabrique, household_id: UUID) -> tuple[int, int] | None:
    """Ce que le foyer a dépensé et tient en réserve aujourd'hui."""
    row = fabrique.admin.execute(
        "select consomme_microusd, reserve_microusd from public.ia_quota"
        " where portee = 'foyer_jour' and household_id = %s and debut = %s",
        (household_id, windows(fabrique)[0]),
    ).fetchone()
    return None if row is None else (int(row[0]), int(row[1]))  # type: ignore[call-overload]


def spent_earlier(fabrique: Fabrique, scope: str, person: Personne, microusd: int) -> None:
    """Une dépense du jour déjà réglée, posée sur une ligne d'agrégat."""
    fabrique.admin.execute(
        "insert into public.ia_quota (portee, household_id, person_id, debut, consomme_microusd)"
        " values (%s, %s, %s, %s, %s)",
        (
            scope,
            person.foyer_id,
            person.id if scope == "personne_jour" else None,
            windows(fabrique)[0],
            microusd,
        ),
    )


def in_flight(fabrique: Fabrique) -> int:
    """Ce que les réservations non réglées tiennent sur le solde, tous foyers et tous mois confondus."""
    row = fabrique.admin.execute(
        "select coalesce(sum(montant_microusd), 0) from public.ia_reservation where regle_le is null"
    ).fetchone()
    assert row is not None
    return int(row[0])  # type: ignore[call-overload]


def expire_reservations(fabrique: Fabrique) -> int:
    """Le passage de pg_cron, toutes les 5 minutes."""
    row = fabrique.admin.execute("select private.ia_reserve_expirees()").fetchone()
    assert row is not None
    return int(row[0])  # type: ignore[call-overload]


async def granted(base: Base, person: Personne, microusd: int) -> UUID:
    verdict = await quota.reserve(base, person.foyer_id, person.id, microusd)
    assert isinstance(verdict, Granted)
    assert verdict.reservation_id is not None
    return verdict.reservation_id


async def test_un_reglement_sous_la_reserve_libere_la_difference(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    reservation = await granted(base, sam, 12_250)
    assert household_day(fabrique, sam.foyer_id) == (0, 12_250)

    assert await quota.settle(base, reservation, 4_000) is True

    assert household_day(fabrique, sam.foyer_id) == (4_000, 0)


async def test_une_reservation_ne_se_regle_qu_une_fois(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    reservation = await granted(base, sam, 5_000)
    await quota.settle(base, reservation, 3_000)

    assert await quota.settle(base, reservation, 3_000) is False
    assert household_day(fabrique, sam.foyer_id) == (3_000, 0)


async def test_le_plafond_du_jour_se_remplit_jusqu_au_dernier_micro_dollar(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    spent_earlier(fabrique, "foyer_jour", sam, DAY_CAP - 10_000)

    await granted(base, sam, 10_000)

    assert await quota.reserve(base, sam.foyer_id, sam.id, 1) == Refused(
        RefusalCause.DAY, windows(fabrique)[1]
    )


async def test_le_plafond_par_personne_refuse_meme_le_gratuit(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    lea = fabrique.personne(sam.foyer_id)
    spent_earlier(fabrique, "personne_jour", sam, PERSON_CAP - 1_000)

    await granted(base, sam, 1_000)
    paid = await quota.reserve(base, sam.foyer_id, sam.id, 1)
    free = await quota.reserve(base, sam.foyer_id, sam.id, 0)

    assert paid == free == Refused(RefusalCause.PERSON, windows(fabrique)[1])
    assert await quota.reserve(base, lea.foyer_id, lea.id, 0) == Granted(None)


async def test_un_appel_gratuit_ne_reserve_rien_et_passe_le_plafond_du_foyer(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    spent_earlier(fabrique, "foyer_jour", sam, DAY_CAP)

    assert await quota.reserve(base, sam.foyer_id, sam.id, 0) == Granted(None)
    assert household_day(fabrique, sam.foyer_id) == (DAY_CAP, 0)
    reservations = fabrique.admin.execute(
        "select count(*) from public.ia_reservation where household_id = %s", (sam.foyer_id,)
    ).fetchone()
    assert reservations == (0,)


@pytest.mark.parametrize("microusd", [0, 1_000])
async def test_le_kill_switch_coupe_le_gratuit_comme_le_payant(
    base: Base, settings: Settings, sam: Personne, microusd: int
) -> None:
    settings.set("assistant_actif", {"enabled": False})

    assert await quota.reserve(base, sam.foyer_id, sam.id, microusd) == Refused(RefusalCause.OFF, None)


async def test_un_kill_switch_absent_vaut_coupe(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    fabrique.admin.execute("delete from public.instance_setting where key = 'assistant_actif'")

    assert await quota.reserve(base, sam.foyer_id, sam.id, 0) == Refused(RefusalCause.OFF, None)


async def test_le_plafond_du_mois_est_celui_du_foyer(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    fabrique.admin.execute(
        "update public.household set llm_monthly_cap_eur = 0.02 where id = %s", (sam.foyer_id,)
    )

    await granted(base, sam, 20_000)

    assert await quota.reserve(base, sam.foyer_id, sam.id, 1) == Refused(
        RefusalCause.MONTH, windows(fabrique)[3]
    )


async def test_un_membre_ne_releve_pas_son_plafond_au_dela_du_maximum(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    settings.set("ia_plafond_foyer_max_eur", {"amount": 0.03})
    fabrique.admin.execute(
        "update public.household set llm_monthly_cap_eur = 1000 where id = %s", (sam.foyer_id,)
    )

    await granted(base, sam, 30_000)

    assert await quota.reserve(base, sam.foyer_id, sam.id, 1) == Refused(
        RefusalCause.MONTH, windows(fabrique)[3]
    )


async def test_sans_plafond_global_le_payant_est_refuse(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    fabrique.admin.execute("delete from public.instance_setting where key = 'llm_global_monthly_cap_eur'")

    assert await quota.reserve(base, sam.foyer_id, sam.id, 1) == Refused(
        RefusalCause.GLOBAL, windows(fabrique)[3]
    )
    assert await quota.reserve(base, sam.foyer_id, sam.id, 0) == Granted(None)


async def test_le_solde_prepaye_est_decompte_au_reglement_et_refuse_a_zero(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    # Le solde que d'autres appels en vol tiennent déjà n'est pas l'affaire de ce test.
    settings.set("ia_solde_prepaye_microusd", {"amount": in_flight(fabrique) + 10_000})
    reservation = await granted(base, sam, 10_000)
    before = settings.amount("ia_solde_prepaye_microusd")

    assert await quota.reserve(base, sam.foyer_id, sam.id, 1) == Refused(RefusalCause.BALANCE, None)
    await quota.settle(base, reservation, 4_000)

    assert settings.amount("ia_solde_prepaye_microusd") == before - 4_000
    await granted(base, sam, 6_000)
    settings.set("ia_solde_prepaye_microusd", {"amount": 0})
    assert await quota.reserve(base, sam.foyer_id, sam.id, 1) == Refused(RefusalCause.BALANCE, None)
    assert await quota.reserve(base, sam.foyer_id, sam.id, 0) == Granted(None)


async def test_une_reservation_oubliee_est_imputee_en_entier(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    reservation = await granted(base, sam, 7_000)
    fabrique.admin.execute(
        "update public.ia_reservation set expire_a = now() - interval '1 second' where id = %s",
        (reservation,),
    )

    assert expire_reservations(fabrique) >= 1

    assert household_day(fabrique, sam.foyer_id) == (7_000, 0)
    assert await quota.settle(base, reservation, 1_000) is False


async def test_une_reservation_en_cours_n_expire_pas(
    base: Base, fabrique: Fabrique, settings: Settings, sam: Personne
) -> None:
    await granted(base, sam, 7_000)

    expire_reservations(fabrique)

    assert household_day(fabrique, sam.foyer_id) == (0, 7_000)


async def test_un_montant_negatif_n_atteint_pas_la_base(base: Base, sam: Personne) -> None:
    with pytest.raises(ValueError, match="négatif"):
        await quota.reserve(base, sam.foyer_id, sam.id, -1)
    with pytest.raises(ValueError, match="négatif"):
        await quota.settle(base, uuid4(), -1)


def test_les_plafonds_poses_par_la_migration_sont_ceux_du_catalogue(fabrique: Fabrique) -> None:
    caps = load_llm_config().caps
    seeded = dict(
        fabrique.admin.execute(
            "select key, (value ->> 'amount')::numeric from public.instance_setting"
            " where key in ('ia_plafond_jour_microusd', 'ia_plafond_foyer_max_eur')"
        ).fetchall()
    )
    rate = fabrique.admin.execute(
        "select usd_par_eur from public.ia_taux_change where version = 1"
    ).fetchone()
    assert rate is not None

    assert seeded["ia_plafond_jour_microusd"] == caps.household_day_microusd
    assert seeded["ia_plafond_foyer_max_eur"] * rate[0] * 1_000_000 == caps.household_month_microusd
