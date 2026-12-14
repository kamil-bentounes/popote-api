"""La trace des appels de l'assistant vue de `trace.py` (migration 0311) : une ligne par appel, rien d'autre.

Les droits, la liste fermée des colonnes, le départ, la purge et les vues sont dans
`tests/db/ia-appel.test.ts`.
"""

from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from _fabrique import Fabrique, Personne

from popote_api.ia import trace
from popote_api.ia.adaptateurs.base import Usage
from popote_api.ia.trace import CallTrace, Mode
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration


@pytest.fixture
def graph(fabrique: Fabrique) -> Iterator[str]:
    """Un graphe à soi : chaque test ne lit que ses lignes, et les efface."""
    name = f"essai_{uuid4().hex[:16]}"
    yield name
    fabrique.admin.execute("delete from public.ia_appel where graphe = %s", (name,))


def served(graph: str, person: Personne | None = None) -> CallTrace:
    return CallTrace(
        person_id=None if person is None else person.id,
        turn_id=uuid4(),
        graph=graph,
        node="repondre",
        task="repondre_directe",
        requested_link="groq/qwen/qwen3.8-27b",
        served_link="gemini_payant/gemini-3.5-flash-lite",
        provider="gemini",
        mode=Mode.NORMAL,
        cached=False,
        attempts=2,
        fallback_reason="transitoire",
        usage=Usage(input_tokens=1_200, cached_input_tokens=800, output_tokens=150, thinking_tokens=40),
        reserved_microusd=900,
        cost_microusd=420,
        target_cost_microusd=500,
        duration_ms=1_830,
        outcome="ok",
    )


def rows(fabrique: Fabrique, graph: str) -> list[dict[str, Any]]:
    cursor = fabrique.admin.execute("select * from public.ia_appel where graphe = %s", (graph,))
    columns = [column.name for column in cursor.description or ()]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


async def test_un_appel_ecrit_une_ligne_qui_dit_ce_que_le_routeur_a_vu(
    base: Base, fabrique: Fabrique, graph: str
) -> None:
    sam = fabrique.personne(fabrique.foyer())
    call = served(graph, sam)

    await trace.record(base, call)

    [row] = rows(fabrique, graph)
    assert {key: value for key, value in row.items() if key not in {"id", "cree_le"}} == {
        "person_id": sam.id,
        "tour_id": call.turn_id,
        "graphe": graph,
        "noeud": "repondre",
        "tache": "repondre_directe",
        "maillon_demande": "groq/qwen/qwen3.8-27b",
        "maillon_servi": "gemini_payant/gemini-3.5-flash-lite",
        "palier": "gemini_payant",
        "fournisseur": "gemini",
        "mode": "normal",
        "cache": False,
        "tentatives": 2,
        "motif": "transitoire",
        "jetons_entree": 1_200,
        "jetons_cache": 800,
        "jetons_sortie": 150,
        "jetons_reflexion": 40,
        "reserve_microusd": 900,
        "cout_microusd": 420,
        "cout_vise_microusd": 500,
        "duree_ms": 1_830,
        "issue": "ok",
    }


async def test_un_appel_reste_sans_reponse_se_trace_sans_maillon_servi(
    base: Base, fabrique: Fabrique, graph: str
) -> None:
    unanswered = replace(
        served(graph),
        served_link=None,
        provider=None,
        mode=Mode.REST,
        attempts=0,
        fallback_reason="epuise",
        usage=Usage(),
        reserved_microusd=0,
        cost_microusd=0,
        outcome="indisponible",
    )

    await trace.record(base, unanswered)

    [row] = rows(fabrique, graph)
    assert (row["person_id"], row["maillon_servi"], row["palier"], row["mode"]) == (None, None, None, "rest")


async def test_un_texte_libre_n_entre_pas_dans_la_trace(base: Base, fabrique: Fabrique, graph: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        await trace.record(
            base, replace(served(graph), fallback_reason="le modèle a dit : Sam est allergique")
        )

    assert rows(fabrique, graph) == []
