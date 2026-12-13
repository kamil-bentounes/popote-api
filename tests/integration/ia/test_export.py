"""L'assistant dans l'export de la personne (plan socle 0.5 IA, I11b) : `assistant_fils`, `assistant_faits` et
`assistant_usage` de `GET /api/v1/me/export/{section}`.

Contre la base réelle, avec un graphe d'essai dont l'état porte des messages au format du contrat, un résumé,
et à côté ce qu'un fournisseur aurait pu écrire : rien de cela ne doit sortir. Données inventées.
"""

import json
import operator
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne, SessionDeTest
from _tour_d_essai import Session, open_turn
from langgraph.graph import END, START, StateGraph
from test_export_http import ROUTE, section_entiere
from test_quitter_le_foyer_sql import quitte
from test_threads_crud import PROVIDER_TEXT, create_block, message

from popote_api.ia import fil
from popote_api.ia.export import thread_item
from popote_api.ia.memoire import Generation, Memory
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

SECTIONS = ("assistant_fils", "assistant_faits", "assistant_usage")
DATES = {"created_at": None, "last_activity_at": None, "expires_at": None}
THREAD_FIELDS = {"id", *DATES, "turns", "blocks", "summary", "messages"}
TURN_FIELDS = {"state", "outcome", "text", "resumed", "created_at", "finished_at"}
BLOCK_FIELDS = {"id", "version", "kind", "state", "day", "content", "created_at", "updated_at", "expires_at"}
FACT_FIELDS = {"id", "category", "food", "value", "created_at", "updated_at", "review_at"}


class State(TypedDict, total=False):
    messages: Annotated[list[dict[str, Any]], operator.add]
    earlier: list[dict[str, Any]]
    summary: str
    provider: str


@dataclass
class Household:
    sam: Personne
    lea: Personne
    fabrique: Fabrique

    def session(self, person: Personne) -> SessionDeTest:
        return self.fabrique.session(person.id)

    def thread(self, person: Personne) -> UUID:
        row = self.fabrique.admin.execute(
            "select private.ia_cree_le_fil(%s, %s)", (person.foyer_id, person.id)
        ).fetchone()
        assert row is not None
        return UUID(str(row[0]))

    def food(self, name: str) -> UUID:
        row = self.fabrique.admin.execute(
            "insert into public.food (source, source_code, name) values ('off', %s, %s) returning id",
            (f"essai-export-{uuid4()}", name),
        ).fetchone()
        assert row is not None
        return UUID(str(row[0]))

    def fact(
        self, person: Personne, category: str, *, food: UUID | None = None, value: str | None = None
    ) -> None:
        mine = category != "materiel"
        self.fabrique.admin.execute(
            "insert into public.ia_fait (household_id, person_id, portee, categorie, food_id, valeur,"
            " revoir_le, cree_le, modifie_le)"
            " values (%s, %s, %s, %s, %s, %s, now() + interval '180 days', now(), now())",
            (person.foyer_id, person.id if mine else None, "moi" if mine else "foyer", category, food, value),
        )

    def call(self, person: Personne, task: str, at: datetime) -> None:
        self.fabrique.admin.execute(
            "insert into public.ia_appel (cree_le, person_id, graphe, noeud, tache, maillon_demande,"
            " maillon_servi, fournisseur, mode, cache, tentatives, jetons_entree, jetons_cache,"
            " jetons_sortie, jetons_reflexion, reserve_microusd, cout_microusd, cout_vise_microusd, duree_ms,"
            " issue)"
            " values (%s, %s, 'parent', 'repondre', %s, 'mistral/mistral-small', 'mistral/mistral-small',"
            " 'mistral', 'normal', false, 1, 1200, 0, 300, 0, 900, 700, 700, 850, 'ok')",
            (at, person.id, task),
        )


@pytest.fixture
def household(fabrique: Fabrique) -> Iterator[Household]:
    foyer = fabrique.foyer()
    yield Household(fabrique.personne(foyer), fabrique.personne(foyer), fabrique)


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
async def memory(base: Base) -> Memory:
    return Memory.of(base)


async def play(
    base: Base, memory: Memory, person: Personne, thread: UUID, text: str, *, block: bool = False
) -> None:
    """Un tour fini : l'assistant répond, et range un ancien message et un résumé dans l'état."""
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), text)
    reference = (create_block(person, thread, opened.token), 1) if block else None

    async def reply(_state: State) -> State:
        return {
            "messages": [message("assistant", f"réponse à {text}", reference)],
            "earlier": [message("person", f"plus tôt, {text}")],
            "summary": f"résumé de {text}",
            "provider": PROVIDER_TEXT,
        }

    graph = StateGraph(State, context_schema=Session)
    graph.add_node("reply", reply)
    graph.add_edge(START, "reply")
    graph.add_edge("reply", END)
    compiled = graph.compile(checkpointer=memory.saver)
    stream = memory.stream(
        compiled,
        {"messages": [message("person", text)]},
        opened.generation,
        context=Session(person.id, person.foyer_id),
    )
    async for _ in stream:
        pass
    await fil.finish_turn(base, memory, opened, issue="repondu", response={"segments": []})


def contract(role: str, text: str, block: dict[str, Any] | None = None) -> dict[str, Any]:
    """Un message de l'état tel que l'export le rend : le format du contrat, sans ce qu'il ne nomme pas."""
    return {
        "role": role,
        "at": "2030-03-04T12:00:00Z",
        "segments": [{"t": "txt", "v": text}, {"t": "gras", "v": "!"}],
        "block_ref": block,
    }


async def export(client: httpx.AsyncClient, session: SessionDeTest, limit: int = 500) -> dict[str, list[Any]]:
    return {section: await section_entiere(client, session, section, limit) for section in SECTIONS}


async def test_l_export_de_lea_porte_ses_fils_ses_faits_et_son_usage_et_rien_de_sam(
    base: Base, memory: Memory, client: httpx.AsyncClient, household: Household
) -> None:
    lea, sam = household.lea, household.sam
    talked = household.thread(lea)
    await play(base, memory, lea, talked, "un dîner léger", block=True)
    silent = household.thread(lea)
    household.fact(lea, "aime", food=household.food("Fenouil de Léa"))
    household.fact(lea, "materiel", value="four")
    household.call(lea, "repondre", datetime(2030, 3, 4, 12, 0, tzinfo=UTC))
    sams = household.thread(sam)
    await play(base, memory, sam, sams, "le secret de Sam")
    household.fact(sam, "n_aime_pas", food=household.food("Navet de Sam"))
    household.call(sam, "resumer", datetime(2030, 3, 4, 12, 0, tzinfo=UTC))

    sections = await export(client, household.session(lea))

    threads = {UUID(item["id"]): item for item in sections["assistant_fils"]}
    assert set(threads) == {talked, silent}
    for item in threads.values():
        assert set(item) == THREAD_FIELDS
    assert threads[silent] | DATES == {
        "id": str(silent),
        **DATES,
        "turns": [],
        "blocks": [],
        "summary": None,
        "messages": [],
    }
    exported = threads[talked]
    [turn] = exported["turns"]
    assert set(turn) == TURN_FIELDS
    assert (turn["state"], turn["outcome"], turn["text"], turn["resumed"]) == (
        "fini",
        "repondu",
        "un dîner léger",
        False,
    )
    [block] = exported["blocks"]
    assert set(block) == BLOCK_FIELDS
    assert (block["version"], block["kind"], block["state"], block["content"]) == (
        1,
        "recapitulatif",
        "attente",
        {"lignes": []},
    )
    assert exported["summary"] == "résumé de un dîner léger"
    assert exported["messages"] == [
        contract("person", "plus tôt, un dîner léger"),
        contract("person", "un dîner léger"),
        contract("assistant", "réponse à un dîner léger", {"id": block["id"], "version": 1}),
    ]

    [fact] = sections["assistant_faits"]
    assert set(fact) == FACT_FIELDS
    assert (fact["category"], fact["food"], fact["value"]) == ("aime", "Fenouil de Léa", None)

    [usage] = sections["assistant_usage"]
    assert datetime.fromisoformat(usage.pop("at")) == datetime(2030, 3, 4, 12, 0, tzinfo=UTC)
    assert usage == {
        "graph": "parent",
        "node": "repondre",
        "task": "repondre",
        "model": "mistral/mistral-small",
        "mode": "normal",
        "from_cache": False,
        "input_tokens": 1200,
        "cached_tokens": 0,
        "output_tokens": 300,
        "reasoning_tokens": 0,
        "cost_microusd": 700,
        "duration_ms": 850,
        "outcome": "ok",
    }

    text = json.dumps(sections)
    internal = household.fabrique.admin.execute(
        "select f.dernier_point_complet::text, t.empreinte from public.ia_fil f"
        " join public.ia_tour t on t.fil_id = f.id where f.id = %s",
        (talked,),
    ).fetchone()
    assert internal is not None
    for absent in [
        str(sams),
        str(sam.id),
        str(lea.id),
        str(lea.foyer_id),
        "secret de Sam",
        "Navet de Sam",
        "four",
        "resumer",
        PROVIDER_TEXT,
        *internal,
    ]:
        assert absent not in text, absent


async def test_l_index_compte_les_sections_de_l_assistant(
    base: Base, memory: Memory, client: httpx.AsyncClient, household: Household
) -> None:
    lea = household.lea
    await play(base, memory, lea, household.thread(lea), "une soupe")
    household.thread(household.sam)
    household.fact(lea, "rythme", value="cuisine_le_week_end")
    for minutes in range(3):
        household.call(lea, "repondre", datetime(2030, 3, 4, 12, minutes, tzinfo=UTC))

    response = await client.get(ROUTE, headers=cookie(household.session(lea)))

    assert response.status_code == 200, response.text
    counts = {entry["name"]: entry["count"] for entry in response.json()["sections"]}
    assert {section: counts[section] for section in SECTIONS} == {
        "assistant_fils": 1,
        "assistant_faits": 1,
        "assistant_usage": 3,
    }


async def test_chaque_section_se_lit_par_pages_dans_l_ordre(
    base: Base, memory: Memory, client: httpx.AsyncClient, household: Household
) -> None:
    lea = household.lea
    threads = [household.thread(lea) for _ in range(3)]
    for thread in threads:
        await play(base, memory, lea, thread, f"demande {thread}")
    foods = [household.food(f"Aliment {index}") for index in range(3)]
    for food in foods:
        household.fact(lea, "aime", food=food)
    calls = [datetime(2030, 3, 4, 12, minutes, tzinfo=UTC) for minutes in range(3)]
    for at in calls:
        household.call(lea, "repondre", at)
    session = household.session(lea)

    whole = await export(client, session)
    paged = await export(client, session, limit=1)

    assert paged == whole
    assert sorted(UUID(item["id"]) for item in paged["assistant_fils"]) == sorted(threads)
    assert all(item["messages"] for item in paged["assistant_fils"])
    assert [item["food"] for item in paged["assistant_faits"]] == ["Aliment 0", "Aliment 1", "Aliment 2"]
    assert [datetime.fromisoformat(item["at"]) for item in paged["assistant_usage"]] == calls


async def test_sans_foyer_les_sections_de_l_assistant_sont_vides(
    base: Base, memory: Memory, client: httpx.AsyncClient, household: Household
) -> None:
    lea = household.lea
    await play(base, memory, lea, household.thread(lea), "un gratin")
    household.fact(lea, "aime", food=household.food("Courge"))
    household.call(lea, "repondre", datetime(2030, 3, 4, 12, 0, tzinfo=UTC))
    quitte(household.fabrique.admin, lea.id)
    session = household.session(lea)

    index = await client.get(ROUTE, headers=cookie(session))
    sections = await export(client, session)

    assert index.status_code == 200, index.text
    counts = {entry["name"]: entry["count"] for entry in index.json()["sections"]}
    assert {section: counts[section] for section in SECTIONS} == dict.fromkeys(SECTIONS, 0)
    assert sections == {section: [] for section in SECTIONS}


async def test_un_point_elague_pendant_la_lecture_se_relit_au_nouveau_point(
    base: Base, memory: Memory, household: Household
) -> None:
    lea = household.lea
    thread = household.thread(lea)
    await play(base, memory, lea, thread, "un premier tour")
    async with base.personne(lea.id) as cursor:
        await cursor.execute(
            "select cree_le, id, point, generation, item from public.mon_export_assistant_fils(null, null, 1)"
        )
        [row] = await cursor.fetchall()
    # L'ouverture d'un tour ne garde que le dernier point : le troisième efface celui du premier.
    await play(base, memory, lea, thread, "un deuxième tour")
    await play(base, memory, lea, thread, "un troisième tour")
    with pytest.raises(LookupError):
        await memory.values_at(Generation(thread, row["generation"]), row["point"])

    async with base.personne(lea.id) as cursor:
        item = await thread_item(memory, cursor, row)

    assert item is not None
    assert [message["segments"][0]["v"] for message in item["messages"]][-2:] == [
        "un troisième tour",
        "réponse à un troisième tour",
    ]


async def test_un_fil_efface_pendant_la_lecture_ne_sort_pas(
    base: Base, memory: Memory, household: Household
) -> None:
    lea = household.lea
    thread = household.thread(lea)
    await play(base, memory, lea, thread, "un tour")
    async with base.personne(lea.id) as cursor:
        await cursor.execute(
            "select cree_le, id, point, generation, item from public.mon_export_assistant_fils(null, null, 1)"
        )
        [row] = await cursor.fetchall()
    await fil.delete_thread(base, household=lea.foyer_id, person=lea.id, thread=thread)

    async with base.personne(lea.id) as cursor:
        assert await thread_item(memory, cursor, row) is None
