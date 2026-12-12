"""Le routeur contre la base (I17b) : ses compteurs, ses plafonds et sa trace tiennent sous la concurrence, et
aucune transaction n'est ouverte pendant l'appel au modèle.

Chaque test route vers un maillon à lui, inconnu du catalogue livré : ses compteurs ne touchent ceux d'aucun
autre banc. Les règles de sélection et chaque erreur du § 6 sont dans `tests/unit/ia/test_routeur.py`.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import pytest
import yaml
from _fabrique import Fabrique, Personne
from _ia import Settings
from psycopg import sql
from pydantic import BaseModel

from popote_api.ia.adaptateurs.base import (
    Call,
    Message,
    Reply,
    Result,
    Role,
    SimulatedModel,
    Structured,
    Text,
    TextDelta,
    TranscriptionCall,
    Usage,
)
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import CONFIG_PATH, LlmConfig
from popote_api.ia.prix import worst_case_microusd
from popote_api.ia.routeur import DatabaseStore, Request, Router, Served, Unavailable, UnavailableReason
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

TASK = "resumer"
CALLS = 50
LINK_TABLES = ("ia_maillon_reservation", "ia_maillon_conso", "ia_maillon_limite", "ia_maillon_etat")


def config_routing_to(link: str, price: int) -> LlmConfig:
    """Le catalogue livré, la tâche servie par le seul maillon d'essai, au prix donné par jeton."""
    data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    model = link.split("/", 1)[1]
    data["models"][model] = {"capabilities": ["tools", "json"], "status": "ga"}
    data["links"][link] = {"prices": {"input": price, "cached_input": price, "output": price}}
    admission = {"report": "0" * 64, "level": "equivalent", "date": "2026-11-20"}
    data["chains"] = {
        task: [{**entry, "admission": admission} for entry in chain] for task, chain in data["chains"].items()
    }
    data["chains"][TASK] = [{"link": link, "admission": admission}]
    return LlmConfig.model_validate(data)


@pytest.fixture
def link(fabrique: Fabrique, request: pytest.FixtureRequest) -> Iterator[str]:
    tier = request.param
    name = f"{tier}/essai-{uuid4().hex[:12]}"
    yield name
    for table in LINK_TABLES:
        fabrique.admin.execute(
            sql.SQL("delete from {} where maillon = %s").format(sql.Identifier("public", table)), (name,)
        )


@pytest.fixture
def graph(fabrique: Fabrique) -> Iterator[str]:
    name = f"essai_{uuid4().hex[:16]}"
    yield name
    fabrique.admin.execute("delete from public.ia_appel where graphe = %s", (name,))


def request_from(person: Personne, graph: str) -> Request:
    return Request(
        graph=graph,
        node=TASK,
        task=TASK,
        household_id=person.foyer_id,
        person_id=person.id,
        turn_id=uuid4(),
        system="Résume.",
        messages=(Message(Role.USER, (Text("Trois poireaux, deux pommes de terre."),)),),
        member_names=("Sam",),
    )


def trace_rows(fabrique: Fabrique, graph: str) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select maillon_servi, issue, mode from public.ia_appel where graphe = %s", (graph,)
    ).fetchall()


@pytest.mark.parametrize("link", ["groq"], indirect=True)
async def test_le_plafond_d_un_maillon_tient_sous_50_appels_simultanes(
    base: Base, fabrique: Fabrique, settings: Settings, link: str, graph: str
) -> None:
    fabrique.admin.execute(
        "insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond)"
        " values (%s, 'requests', 'day', 5)",
        (link,),
    )
    model = SimulatedModel({link: [Reply((Text("Une soupe."),))] * CALLS})
    router = Router(config_routing_to(link, 0), {ProviderTier.GROQ: model}, DatabaseStore(base))
    person = fabrique.personne(fabrique.foyer())

    outcomes = await asyncio.gather(*(router.complete(request_from(person, graph)) for _ in range(CALLS)))

    served = [outcome for outcome in outcomes if isinstance(outcome, Served)]
    refused = [outcome for outcome in outcomes if isinstance(outcome, Unavailable)]
    assert (len(served), len(refused)) == (5, CALLS - 5)
    assert {outcome.reason for outcome in refused} == {UnavailableReason.LIMIT}
    assert all(outcome.back_at is not None for outcome in refused)
    assert len(model.sent) == 5
    assert fabrique.admin.execute(
        "select consomme, reserve from public.ia_maillon_conso where maillon = %s and unite = 'requests'",
        (link,),
    ).fetchall() == [(5, 0)]
    rows = trace_rows(fabrique, graph)
    assert sorted(row[1] for row in rows) == ["indisponible"] * (CALLS - 5) + ["ok"] * 5
    assert {row[0] for row in rows if row[1] == "ok"} == {link}


@pytest.mark.parametrize("link", ["gemini_payant"], indirect=True)
async def test_le_plafond_du_foyer_tient_sous_50_appels_simultanes_payants(
    base: Base, fabrique: Fabrique, settings: Settings, link: str, graph: str
) -> None:
    config = config_routing_to(link, 1_000_000)
    worst = worst_case_microusd(config, TASK, config.chains[TASK][0])
    task = config.tasks[TASK]
    settings.set("ia_plafond_jour_microusd", {"amount": 10 * worst})
    # Servi au pire cas : le réglé égale le réservé, le plafond se remplit sans rien laisser.
    usage = Usage(input_tokens=task.max_input_tokens, output_tokens=task.max_output_tokens)
    model = SimulatedModel({link: [Reply((Text("Une soupe."),), usage)] * CALLS})
    router = Router(config, {ProviderTier.GEMINI_PAID: model}, DatabaseStore(base))
    household = fabrique.foyer()
    people = [fabrique.personne(household) for _ in range(5)]

    outcomes = await asyncio.gather(
        *(router.complete(request_from(people[call % 5], graph)) for call in range(CALLS))
    )

    served = [outcome for outcome in outcomes if isinstance(outcome, Served)]
    assert len(served) == 10
    assert {outcome.reason for outcome in outcomes if isinstance(outcome, Unavailable)} == {
        UnavailableReason.LIMIT
    }
    assert fabrique.admin.execute(
        "select consomme_microusd, reserve_microusd from public.ia_quota"
        " where portee = 'foyer_jour' and household_id = %s",
        (household,),
    ).fetchall() == [(10 * worst, 0)]
    assert len(trace_rows(fabrique, graph)) == CALLS


@pytest.mark.parametrize("link", ["groq"], indirect=True)
async def test_aucune_transaction_n_est_ouverte_pendant_l_appel_au_modele(
    base: Base, fabrique: Fabrique, settings: Settings, link: str, graph: str
) -> None:
    model = Holding()
    router = Router(config_routing_to(link, 0), {ProviderTier.GROQ: model}, DatabaseStore(base))
    person = fabrique.personne(fabrique.foyer())

    call = asyncio.create_task(router.complete(request_from(person, graph)))
    await asyncio.wait_for(model.started.wait(), timeout=5)
    open_transactions = fabrique.admin.execute(
        "select count(*) from pg_catalog.pg_stat_activity"
        " where usename = 'popote_api' and state like 'idle in transaction%'"
    ).fetchone()
    model.release.set()
    outcome = await call

    assert open_transactions == (0,)
    assert isinstance(outcome, Served)
    assert trace_rows(fabrique, graph) == [(link, "ok", "normal")]


@dataclass
class Holding:
    """Un modèle qui tient l'appel jusqu'à ce que le test le libère."""

    started: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        self.started.set()
        await self.release.wait()
        yield Result(call.link, (Text("Une soupe."),), Usage())

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        raise AssertionError

    async def transcribe(self, call: TranscriptionCall) -> Result:
        raise AssertionError
