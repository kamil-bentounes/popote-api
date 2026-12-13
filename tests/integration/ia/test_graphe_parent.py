"""Le graphe parent « fil » contre la base réelle (plan 0.5 IA, I7b) : le contexte du foyer est lu sous la
session de la personne et n'entre dans aucun point de contrôle ; le sous-graphe `naviguer` n'en écrit aucun ;
une personne qui change de foyer ne rouvre pas son ancien fil, et le contexte de son nouveau fil ne porte
rien de l'ancien foyer (M27).

Le routeur est indisponible : l'aiguillage retombe sur `repondre`, une branche d'essai qui garde le contexte
qu'elle a reçu ; « Frigo » va à `naviguer` par les règles. Données inventées.
"""

import functools
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, LiteralString
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique, Personne
from _tour_d_essai import open_turn
from langgraph.runtime import Runtime
from pydantic import BaseModel

from popote_api.errors import Probleme
from popote_api.ia import fil
from popote_api.ia.blocs import DatabaseBlocks
from popote_api.ia.contexte import read_household_context
from popote_api.ia.graphes.etat import Answer, ThreadState, TurnContext
from popote_api.ia.graphes.naviguer import build_navigate_graph
from popote_api.ia.graphes.parent import build_thread_graph, navigation_branch
from popote_api.ia.memoire import Memory
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.routeur import Request, Unavailable, UnavailableReason
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CATALOGUE = load_catalogue()
SAM_EXTRA = "yaourt-de-sam"
HOME_DISH = "curry-du-foyer"
# Ce que le contexte de Sam ne doit jamais porter : la journée de Léa, et le frigo de l'autre foyer.
WITNESSES = ("temoin-lea-extra", "temoin-plat-ailleurs")


class OutOfService:
    """Le routeur pendant une panne : l'aiguillage retombe sur `repondre` sans appeler de modèle."""

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Unavailable:
        return Unavailable(request.task, UnavailableReason.OUTAGE, None)


@dataclass
class Recorder:
    """La branche `repondre` d'essai : elle garde le contexte du foyer qu'elle a reçu."""

    contexts: list[str] = field(default_factory=list)

    async def __call__(self, state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        self.contexts.append(state["household_context"].content)
        return {
            "answer": Answer(
                segments=[{"t": "txt", "v": "c'est noté"}],
                action=None,
                mode="normal",
                back_at=None,
                served_by=None,
                reduced_reason=None,
                remaining_today=None,
            )
        }


@dataclass
class Homes:
    fabrique: Fabrique
    sam: Personne
    lea: Personne
    elsewhere: UUID
    today: date


def _today(fabrique: Fabrique) -> date:
    row = fabrique.admin.execute("select public.aujourdhui()").fetchone()
    assert row is not None
    assert isinstance(row[0], date)
    return row[0]


def _noted_extra(fabrique: Fabrique, person: Personne, today: date, label: str) -> None:
    fabrique.admin.execute(
        "with slot as (insert into public.meal_slot"
        " (household_id, user_profile_id, day, meal, state, eaten_at)"
        " values (%s, %s, %s, 'dejeuner', 'mange', now()) returning id)"
        " insert into public.meal_extra (household_id, meal_slot_id, label, kcal, protein_g)"
        " select %s, id, %s, 120, 4 from slot",
        (person.foyer_id, person.id, today, person.foyer_id, label),
    )


def _expiring_tomorrow(fabrique: Fabrique, household: UUID, label: str) -> None:
    """Une part au frigo à manger avant après-demain : `days_left` vaut 1."""
    fabrique.admin.execute(
        "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
        " location, state, expires_at)"
        " values (%s, %s, 340, 480, 31, 5, 40, 15, 'frigo', 'au_frais',"
        " (public.aujourdhui() + 1)::timestamp at time zone 'Europe/Paris')",
        (household, label),
    )


@pytest.fixture
def homes(fabrique: Fabrique) -> Homes:
    home, elsewhere = fabrique.foyer(), fabrique.foyer()
    sam, lea = fabrique.personne(home), fabrique.personne(home)
    today = _today(fabrique)
    _noted_extra(fabrique, sam, today, SAM_EXTRA)
    _noted_extra(fabrique, lea, today, "temoin-lea-extra")
    _expiring_tomorrow(fabrique, home, HOME_DISH)
    _expiring_tomorrow(fabrique, elsewhere, "temoin-plat-ailleurs")
    return Homes(fabrique, sam, lea, elsewhere, today)


async def _play(
    base: Base, person: Personne, thread: UUID, demand: str, answer: Recorder, *, today: date
) -> fil.Turn:
    """Un tour complet, comme le pilote le jouera : ouvert, joué par le graphe parent, conclu."""
    memory = Memory.of(base)
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), demand)
    router = OutOfService()
    graph = build_thread_graph(
        router=router,
        catalogue=CATALOGUE,
        read_context=functools.partial(read_household_context, base),
        read_effect=DatabaseBlocks(base).result,
        branches={
            "repondre": answer,
            "naviguer": navigation_branch(build_navigate_graph(router, CATALOGUE)),
        },
        checkpointer=memory.saver,
    )
    context = TurnContext(
        thread=thread,
        turn=opened.turn,
        person=person.id,
        household=person.foyer_id,
        viewer=Viewer(household=person.foyer_id, is_owner=False, other_member=None),
        member_names=("Sam", "Léa"),
        other_member_name="Léa",
        today=today,
        started_at=datetime.now(UTC),
        token=opened.token,
        target=None,
    )
    stream = memory.stream(
        graph, {"demand": demand, "resumed": opened.resumed_text}, opened.generation, context=context
    )
    async for _ in stream:
        pass
    await fil.finish_turn(base, memory, opened, issue="repondu", response={"texte": "c'est noté"})
    return opened


def _stored_containing(fabrique: Fabrique, thread: UUID, text: str) -> list[str]:
    """Les tables du saver dont une ligne de ce fil porte `text`, en clair ou dans un blob."""
    pattern, needle, threads = f"%{text}%", text.encode(), f"{thread}.%"
    queries: dict[str, tuple[LiteralString, tuple[Any, ...]]] = {
        "checkpoints": (
            "select 1 from public.checkpoints where thread_id like %s"
            " and (checkpoint::text like %s or metadata::text like %s)",
            (threads, pattern, pattern),
        ),
        "checkpoint_blobs": (
            "select 1 from public.checkpoint_blobs where thread_id like %s and position(%s in blob) > 0",
            (threads, needle),
        ),
        "checkpoint_writes": (
            "select 1 from public.checkpoint_writes where thread_id like %s and position(%s in blob) > 0",
            (threads, needle),
        ),
    }
    return [
        table
        for table, (query, parameters) in queries.items()
        if fabrique.admin.execute(query, parameters).fetchone() is not None
    ]


async def test_le_contexte_lu_sous_la_session_de_sam_n_entre_dans_aucun_point_de_controle(
    base: Base, homes: Homes
) -> None:
    sam = homes.sam
    thread = await fil.create_thread(base, household=sam.foyer_id, person=sam.id)
    answer = Recorder()

    await _play(base, sam, thread, "Qu'est-ce que je mange ce soir ?", answer, today=homes.today)

    [context] = answer.contexts
    assert SAM_EXTRA in context
    assert HOME_DISH in context
    assert '"days_left":1' in context.replace(" ", "")
    assert not [witness for witness in WITNESSES if witness in context]
    assert not UUID_PATTERN.search(context)
    for text in (SAM_EXTRA, HOME_DISH, *WITNESSES):
        assert _stored_containing(homes.fabrique, thread, text) == [], text
    metadata = homes.fabrique.admin.execute(
        "select string_agg(metadata::text, ' ') from public.checkpoints where thread_id like %s",
        (f"{thread}.%",),
    ).fetchone()
    assert metadata is not None
    assert metadata[0]
    assert str(sam.id) not in metadata[0]
    assert str(sam.foyer_id) not in metadata[0]


async def test_le_sous_graphe_naviguer_n_ecrit_aucun_point_de_controle(base: Base, homes: Homes) -> None:
    sam = homes.sam
    thread = await fil.create_thread(base, household=sam.foyer_id, person=sam.id)
    answer = Recorder()

    await _play(base, sam, thread, "Frigo", answer, today=homes.today)

    assert answer.contexts == []
    threads = f"{thread}.%"
    namespaces = homes.fabrique.admin.execute(
        "select checkpoint_ns from public.checkpoints where thread_id like %s"
        " union select checkpoint_ns from public.checkpoint_blobs where thread_id like %s"
        " union select checkpoint_ns from public.checkpoint_writes where thread_id like %s",
        (threads, threads, threads),
    ).fetchall()
    assert namespaces == [("",)]


async def test_un_changement_de_foyer_ferme_l_ancien_fil_et_le_nouveau_contexte_ignore_l_ancien_foyer(
    base: Base, homes: Homes
) -> None:
    sam = homes.sam
    old_thread = await fil.create_thread(base, household=sam.foyer_id, person=sam.id)
    await _play(base, sam, old_thread, "Qu'est-ce que je mange ce soir ?", Recorder(), today=homes.today)
    homes.fabrique.admin.execute(
        "update public.user_profile set household_id = %s where id = %s", (homes.elsewhere, sam.id)
    )
    moved = Personne(sam.id, homes.elsewhere)

    with pytest.raises(Probleme) as refused:
        await _play(base, moved, old_thread, "Et demain ?", Recorder(), today=homes.today)
    assert refused.value.status == 404

    new_thread = await fil.create_thread(base, household=moved.foyer_id, person=moved.id)
    answer = Recorder()
    await _play(base, moved, new_thread, "Et demain ?", answer, today=homes.today)
    [context] = answer.contexts
    assert HOME_DISH not in context
    assert "temoin-plat-ailleurs" in context
