"""Le routeur contre la base (I17b) : ses compteurs, ses plafonds et sa trace tiennent sous la concurrence, et
aucune transaction n'est ouverte pendant l'appel au modèle. Son cache de résultats (I17c) sert une lecture
déjà faite pour le foyer, et pour lui seul.

Chaque test route vers un maillon à lui, inconnu du catalogue livré : ses compteurs ne touchent ceux d'aucun
autre banc. Les règles de sélection et chaque erreur du § 6 sont dans `tests/unit/ia/test_routeur.py`.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
import yaml
from _connexions import DSN_API, DSN_INTERNAL
from _fabrique import Fabrique, Personne
from _ia import Settings
from psycopg import sql
from psycopg.conninfo import make_conninfo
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
from popote_api.ia.cache import CacheInput
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import CONFIG_PATH, LlmConfig
from popote_api.ia.prix import worst_case_microusd
from popote_api.ia.routeur import DatabaseStore, Request, Router, Served, Unavailable, UnavailableReason
from popote_api.infra.db import TAILLE_MAX_CONNEXION, TAILLE_MAX_GRAPHE, Base, cree_pool

pytestmark = pytest.mark.integration

TASK = "resumer"
READING = "lire_recette_texte"
CALLS = 50
LINK_TABLES = ("ia_maillon_reservation", "ia_maillon_conso", "ia_maillon_limite", "ia_maillon_etat")


def config_routing_to(link: str, price: int, task: str = TASK) -> LlmConfig:
    """Le catalogue livré, la tâche servie par le seul maillon d'essai de son palier, au prix donné par
    jeton ; les maillons des autres paliers restent pour les préréglages, sans client ils ne servent pas."""
    data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    model = link.split("/", 1)[1]
    data["models"][model] = {"capabilities": ["tools", "json"], "status": "ga"}
    data["links"][link] = {"prices": {"input": price, "cached_input": price, "output": price}}
    admission = {"report": "0" * 64, "level": "equivalent", "date": "2026-11-20"}
    data["chains"] = {
        task: [{**entry, "admission": admission} for entry in chain] for task, chain in data["chains"].items()
    }
    for entry in data["chains"]["parler"]:
        entry["voice"] = "Kore"  # admis, un maillon qui parle exige sa voix écrite
    tier = link.split("/", 1)[0]
    others = [entry for entry in data["chains"][task] if not entry["link"].startswith(f"{tier}/")]
    data["chains"][task] = [{"link": link, "admission": admission}, *others]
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


def request_from(person: Personne, graph: str, task: str = TASK) -> Request:
    return Request(
        graph=graph,
        node=task,
        task=task,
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


@pytest.fixture
async def named_base() -> AsyncIterator[tuple[Base, str]]:
    """Une `Base` dont chaque connexion porte un `application_name` à elle : les autres processus de
    pytest-xdist ont leurs propres transactions `popote_api`, qu'on ne doit pas lui imputer."""
    name = f"routeur-{uuid4().hex}"
    pools = [
        cree_pool(make_conninfo(dsn, application_name=name), size)
        for dsn, size in (
            (DSN_API, 5),
            (DSN_INTERNAL, 2),
            (DSN_API, TAILLE_MAX_GRAPHE),
            (DSN_API, TAILLE_MAX_CONNEXION),
        )
    ]
    for pool in pools:
        await pool.open(wait=False)
    api, internal, graph, connection = pools
    try:
        yield Base(api, internal, graphe=graph, connexion=connection), name
    finally:
        for pool in pools:
            await pool.close()


@pytest.mark.parametrize("link", ["groq"], indirect=True)
async def test_aucune_transaction_n_est_ouverte_pendant_l_appel_au_modele(
    named_base: tuple[Base, str], fabrique: Fabrique, settings: Settings, link: str, graph: str
) -> None:
    base, application_name = named_base
    model = Holding()
    router = Router(config_routing_to(link, 0), {ProviderTier.GROQ: model}, DatabaseStore(base))
    person = fabrique.personne(fabrique.foyer())

    call = asyncio.create_task(router.complete(request_from(person, graph)))
    await asyncio.wait_for(model.started.wait(), timeout=5)
    open_transactions = fabrique.admin.execute(
        "select count(*) from pg_catalog.pg_stat_activity"
        " where application_name = %s and state like 'idle in transaction%%'",
        (application_name,),
    ).fetchone()
    model.release.set()
    outcome = await call

    assert open_transactions == (0,)
    assert isinstance(outcome, Served)
    assert trace_rows(fabrique, graph) == [(link, "ok", "normal")]


class Dish(BaseModel):
    name: str
    servings: int


@pytest.mark.parametrize("link", ["groq"], indirect=True)
async def test_la_meme_lecture_est_servie_par_le_cache_du_foyer_et_de_lui_seul(
    base: Base, fabrique: Fabrique, settings: Settings, link: str, graph: str
) -> None:
    page = "https://exemple.fr/soupe\n" + "0" * 64
    model = SimulatedModel({link: [Reply((Text('{"name": "soupe", "servings": 4}'),))] * 2})
    router = Router(config_routing_to(link, 0, READING), {ProviderTier.GROQ: model}, DatabaseStore(base))
    household = fabrique.foyer()
    sam, lea = fabrique.personne(household), fabrique.personne(household)
    stranger = fabrique.personne(fabrique.foyer())
    reading = CacheInput(prompt_version="v1", table_version="t1", normalized_input=page)

    first = await router.structure(request_from(sam, graph, READING), Dish, reading)
    second = await router.structure(request_from(lea, graph, READING), Dish, reading)
    elsewhere = await router.structure(request_from(stranger, graph, READING), Dish, reading)

    assert isinstance(first, Served) and isinstance(second, Served) and isinstance(elsewhere, Served)
    assert (first.cached, second.cached, elsewhere.cached) == (False, True, False)
    assert second.value.value == Dish(name="soupe", servings=4)
    assert len(model.sent) == 2
    assert fabrique.admin.execute(
        "select maillon_servi, cache, tentatives, cout_microusd from public.ia_appel"
        " where graphe = %s order by cache, person_id = %s desc",
        (graph, sam.id),
    ).fetchall() == [(link, False, 1, 0), (link, False, 1, 0), (link, True, 0, 0)]
    assert first.cache_token is not None
    assert await router.validate_cached(household, lea.id, first.cache_token)
    kept = fabrique.admin.execute(
        "select person_id, resultat, expire_le - valide_le from public.ia_cache_resultat"
        " where household_id = %s",
        (household,),
    ).fetchall()
    # Ni la page ni son texte : la clé et la lecture rendue.
    assert kept == [(lea.id, {"name": "soupe", "servings": 4}, timedelta(days=30))]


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
