"""Les compteurs de maillon vus de `maillons.py` (0312) : le miroir, réserver, régler, recaler, marquer.

Les fenêtres, la concurrence, l'expiration, les droits et l'indépendance d'avec la réservation de dépense sont
dans `tests/db/ia-maillons.test.ts`.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString
from uuid import uuid4

import psycopg
import pytest
from _fabrique import Fabrique
from psycopg import sql

from popote_api.ia import maillons
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import (
    ChainEntry,
    DataClass,
    LimitUnit,
    LimitWindow,
    LlmConfig,
    load_llm_config,
    tier_of,
)
from popote_api.ia.maillons import (
    Granted,
    LinkState,
    PublishOutcome,
    RecalibrationSource,
    RefusalCause,
    Refused,
)
from popote_api.ia.prix import worst_case_microusd, worst_case_units
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

MIRROR_TABLES = ("ia_config_miroir", "ia_chaine_maillon", "ia_maillon_limite")


def select(admin: psycopg.Connection[tuple[Any, ...]], query: LiteralString) -> list[tuple[Any, ...]]:
    return admin.execute(query).fetchall()


@pytest.fixture
def mirror(fabrique: Fabrique) -> Iterator[psycopg.Connection[tuple[Any, ...]]]:
    """Le miroir vidé pour le test, puis remis tel qu'il était : la pile locale sert à d'autres bancs."""
    admin = fabrique.admin
    tables = {table: sql.Identifier("public", table) for table in MIRROR_TABLES}
    saved = {
        table: admin.execute(sql.SQL("select * from {}").format(name)).fetchall()
        for table, name in tables.items()
    }
    for name in tables.values():
        admin.execute(sql.SQL("delete from {}").format(name))
    try:
        yield admin
    finally:
        for table, name in tables.items():
            admin.execute(sql.SQL("delete from {}").format(name))
            for row in saved[table]:
                placeholders = sql.SQL(", ").join([sql.Placeholder()] * len(row))
                admin.execute(sql.SQL("insert into {} values ({})").format(name, placeholders), row)


@pytest.fixture
def link(fabrique: Fabrique) -> Iterator[str]:
    """Un maillon à soi, borné à 2 requêtes par minute ; ses lignes partent avec le test."""
    name = f"groq/essai-{uuid4().hex[:12]}"
    admin = fabrique.admin
    admin.execute(
        "insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond)"
        " values (%s, 'requests', 'minute', 2)",
        (name,),
    )
    yield name
    for table in ("ia_maillon_reservation", "ia_maillon_conso", "ia_maillon_limite", "ia_maillon_etat"):
        admin.execute(
            sql.SQL("delete from {} where maillon = %s").format(sql.Identifier("public", table)), (name,)
        )


def expected_chains(config: LlmConfig) -> list[tuple[Any, ...]]:
    """Écrit d'après le YAML, sans passer par `maillons.py` : c'est ce que le miroir doit dire."""

    def lines(task: str, entry: ChainEntry) -> tuple[list[str], list[str] | None]:
        provider = config.providers[ProviderTier(tier_of(entry.link))]
        data_class = config.tasks[task].data_class
        required = [] if provider.active or provider.activated_by is None else [str(provider.activated_by)]
        if data_class not in provider.data_classes:
            required.append(str(provider.dated_classes[data_class]))
        if DataClass.D5 in provider.data_classes:
            return required, []
        health = provider.dated_classes.get(DataClass.D5)
        return required, None if health is None else [str(health)]

    return sorted(
        (
            task,
            rank,
            entry.link,
            None if entry.admission is None else str(entry.admission.level),
            entry.variant,
            worst_case_microusd(config, task, entry),
            entry in config.selectable_chain(task),
            config.is_reduced(task, entry),
            {str(unit): quantity for unit, quantity in worst_case_units(config, task, entry).items()},
            *lines(task, entry),
        )
        for task, chain in config.chains.items()
        for rank, entry in enumerate(chain, start=1)
    )


def expected_limits(config: LlmConfig) -> list[tuple[Any, ...]]:
    bounded = [*config.links.items(), *config.providers.items()]
    return sorted(
        (str(name), str(limit.unit), str(limit.window), limit.maximum)
        for name, holder in bounded
        for limit in holder.limits
    )


async def test_le_miroir_publie_egale_les_chaines_et_les_limites_du_yaml(
    base: Base, mirror: psycopg.Connection[tuple[Any, ...]]
) -> None:
    config = load_llm_config()

    assert await maillons.publish(base, config) == PublishOutcome.PUBLISHED

    assert select(mirror, "select config_version, empreinte from public.ia_config_miroir") == [
        (config.config_version, maillons.fingerprint(config))
    ]
    assert select(
        mirror,
        "select tache, rang, maillon, niveau, variante, pire_cas_microusd, selectionnable, reduit,"
        " pire_cas_unites, lignes_requises, lignes_sante from public.ia_chaine_maillon order by tache, rang",
    ) == expected_chains(config)
    assert select(
        mirror,
        "select maillon, unite, fenetre, plafond from public.ia_maillon_limite order by 1, 2, 3",
    ) == expected_limits(config)


async def test_la_meme_configuration_publiee_deux_fois_ne_reecrit_rien(
    base: Base, mirror: psycopg.Connection[tuple[Any, ...]]
) -> None:
    config = load_llm_config()
    await maillons.publish(base, config)

    assert await maillons.publish(base, config) == PublishOutcome.UNCHANGED


async def test_une_configuration_plus_ancienne_remplace_le_miroir_au_retour_arriere(
    base: Base, mirror: psycopg.Connection[tuple[Any, ...]]
) -> None:
    config = load_llm_config()
    await maillons.publish(base, config)
    older = config.model_copy(update={"config_version": "0.0.0"})

    assert await maillons.publish(base, older) == PublishOutcome.PUBLISHED
    assert select(mirror, "select config_version, empreinte from public.ia_config_miroir") == [
        ("0.0.0", maillons.fingerprint(older))
    ]


async def test_reserver_puis_regler_compte_le_reel(base: Base, fabrique: Fabrique, link: str) -> None:
    granted = await maillons.reserve(base, link, {LimitUnit.REQUESTS: 1, LimitUnit.TOKENS: 5_600})
    assert isinstance(granted, Granted)
    assert granted.reservation_id is not None

    actual = {LimitUnit.REQUESTS: 1, LimitUnit.TOKENS: 4_210}
    assert await maillons.settle(base, link, granted.reservation_id, actual)
    assert not await maillons.settle(base, link, granted.reservation_id, actual)

    assert fabrique.admin.execute(
        "select reserve, consomme from public.ia_maillon_conso where maillon = %s", (link,)
    ).fetchall() == [(0, 1)]


async def test_un_maillon_plein_est_refuse_avec_la_fin_de_sa_fenetre(base: Base, link: str) -> None:
    for _ in range(2):
        assert isinstance(await maillons.reserve(base, link, {LimitUnit.REQUESTS: 1}), Granted)

    refused = await maillons.reserve(base, link, {LimitUnit.REQUESTS: 1})

    assert isinstance(refused, Refused)
    assert refused.cause == RefusalCause.FULL
    assert refused.back_at is not None
    assert refused.back_at.second == 0
    assert timedelta(0) < refused.back_at - datetime.now(UTC) <= timedelta(minutes=1)


async def test_un_429_recale_le_compteur_sur_plein(base: Base, link: str) -> None:
    assert await maillons.recalibrate(
        base, link, LimitUnit.REQUESTS, LimitWindow.MINUTE, 0, None, RecalibrationSource.TOO_MANY_REQUESTS
    )

    refused = await maillons.reserve(base, link, {LimitUnit.REQUESTS: 1})
    assert isinstance(refused, Refused)
    assert refused.cause == RefusalCause.FULL


async def test_un_maillon_retire_est_refuse_sans_heure_de_retour(base: Base, link: str) -> None:
    assert await maillons.mark(base, link, LinkState.RETIRED, None, "modele_retire")

    assert await maillons.reserve(base, link, {LimitUnit.REQUESTS: 1}) == Refused(RefusalCause.RETIRED, None)


async def test_un_repos_rend_son_heure_de_retour(base: Base, link: str) -> None:
    until = datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=5)
    await maillons.mark(base, link, LinkState.REST, until, "disjoncteur")

    assert await maillons.reserve(base, link, {LimitUnit.REQUESTS: 1}) == Refused(RefusalCause.REST, until)
