"""La reprise d'un fil (`ia/memoire.py`, `ia/fil.py`) : l'état survit au processus, une mort en plein tour
ouvre la génération suivante depuis le dernier point complet, et seul un tour complet fait élaguer.

Les tours « dans un processus neuf » lancent `_tour_d_essai.py` : rien n'est gardé en mémoire d'un tour à
l'autre. Contre la base réelle ; la fabrique retire les foyers. Données inventées.
"""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_API
from _fabrique import Fabrique, Personne
from _tour_d_essai import INTERRUPTED, messages, open_turn, play_turn, run

from popote_api.ia import fil
from popote_api.ia.memoire import Generation, Memory
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

SCRIPT = Path(__file__).with_name("_tour_d_essai.py")


@pytest.fixture
def person(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
async def memory(base: Base) -> Memory:
    return Memory.of(base)


@pytest.fixture
async def thread(base: Base, person: Personne) -> UUID:
    return await fil.create_thread(base, household=person.foyer_id, person=person.id)


def in_a_new_process(
    phase: str, person: Personne, thread: UUID, text: str
) -> subprocess.CompletedProcess[str]:
    identifiers = (person.foyer_id, person.id, thread, uuid4())
    return subprocess.run(  # noqa: S603  # arguments écrits ici
        [sys.executable, str(SCRIPT), phase, *map(str, identifiers), text],
        env={**os.environ, "DSN_DU_TOUR": DSN_API},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def turn_in_a_new_process(person: Personne, thread: UUID, text: str) -> dict[str, Any]:
    finished = in_a_new_process("tour", person, thread, text)
    assert finished.returncode == 0, finished.stderr
    result: dict[str, Any] = json.loads(finished.stdout)
    return result


def checkpoint_ids(fabrique: Fabrique, generation: Generation) -> list[UUID]:
    rows = fabrique.admin.execute(
        "select checkpoint_id from public.checkpoints where thread_id = %s and checkpoint_ns = ''"
        " order by checkpoint_id",
        (generation.thread_id,),
    ).fetchall()
    return [UUID(str(row[0])) for row in rows]


def last_complete_point(fabrique: Fabrique, thread: UUID) -> tuple[UUID, int]:
    row = fabrique.admin.execute(
        "select dernier_point_complet, dernier_point_generation from public.ia_fil where id = %s", (thread,)
    ).fetchone()
    assert row is not None
    return row  # type: ignore[return-value]


def expire_the_lease(fabrique: Fabrique, thread: UUID) -> None:
    fabrique.admin.execute(
        "update public.ia_fil set bail_jusqu_a = public.maintenant() - interval '1 second' where id = %s",
        (thread,),
    )


def test_un_tour_retrouve_l_historique_dans_un_processus_neuf(person: Personne, thread: UUID) -> None:
    first = turn_in_a_new_process(person, thread, "Des pâtes ce soir ?")
    second = turn_in_a_new_process(person, thread, "Et un dessert ?")

    assert first == {"generation": 0, "messages": ["Des pâtes ce soir ?", "noté", "réponse 2"]}
    assert second == {
        "generation": 0,
        "messages": [*first["messages"], "Et un dessert ?", "noté", "réponse 5"],
    }


async def test_une_mort_en_plein_noeud_repart_du_dernier_point_complet_avec_le_message(
    memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    first = turn_in_a_new_process(person, thread, "Des pâtes ce soir ?")
    killed = in_a_new_process("meurt", person, thread, "Et un dessert ?")
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    # `durability="sync"` : le pas du premier nœud est en base avant que le second ne commence.
    assert (await messages(memory, Generation(thread, 0)))[-2:] == ["Et un dessert ?", "noté"]
    expire_the_lease(fabrique, thread)

    after = turn_in_a_new_process(person, thread, "Merci")

    assert after == {
        "generation": 1,
        "messages": [*first["messages"], INTERRUPTED + "Et un dessert ?", "Merci", "noté", "réponse 6"],
    }


async def test_aucune_metadonnee_de_point_de_controle_ne_porte_d_identifiant(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    await play_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Des pâtes ce soir ?")

    rows = fabrique.admin.execute(
        "select metadata::text from public.checkpoints where thread_id like %s", (f"{thread}.%",)
    ).fetchall()

    assert rows
    for (metadata,) in rows:
        assert str(person.id) not in str(metadata)
        assert str(person.foyer_id) not in str(metadata)


async def test_le_tour_qui_suit_un_tour_complet_ne_garde_que_son_point_de_fin(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    first = await play_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Des pâtes ce soir ?")
    point, _ = last_complete_point(fabrique, thread)
    assert len(checkpoint_ids(fabrique, first.generation)) > 1

    await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Et un dessert ?")

    assert checkpoint_ids(fabrique, first.generation) == [point]


async def test_aucun_elagage_apres_un_tour_annule(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    await play_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Des pâtes ce soir ?")
    point, _ = last_complete_point(fabrique, thread)
    cancelled = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Et un dessert ?")
    await run(memory, cancelled, "Et un dessert ?")
    await fil.interrupt_turn(base, cancelled, issue="annule")
    before = checkpoint_ids(fabrique, cancelled.generation)

    following = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Merci")

    assert checkpoint_ids(fabrique, cancelled.generation) == before
    assert point in before
    assert following.generation.number == cancelled.generation.number + 1
    assert await messages(memory, following.generation) == ["Des pâtes ce soir ?", "noté", "réponse 2"]


async def test_un_tour_complet_dans_la_generation_suivante_efface_les_anciennes(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    first = await play_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Des pâtes ce soir ?")
    await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Et un dessert ?")
    expire_the_lease(fabrique, thread)
    second = await play_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Merci")
    assert second.generation.number == first.generation.number + 1
    assert checkpoint_ids(fabrique, first.generation)

    await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "À demain")

    assert checkpoint_ids(fabrique, first.generation) == []
    assert checkpoint_ids(fabrique, second.generation) == [last_complete_point(fabrique, thread)[0]]


async def test_une_generation_qui_ne_se_prepare_pas_rend_le_fil_au_lieu_de_le_tenir(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    await play_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Des pâtes ce soir ?")
    cancelled = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Et un dessert ?")
    await fil.interrupt_turn(base, cancelled, issue="annule")
    fabrique.admin.execute("delete from public.checkpoints where thread_id = %s", (f"{thread}.0",))
    turn = uuid4()

    with pytest.raises(LookupError):
        await open_turn(base, memory, person.foyer_id, person.id, thread, turn, "Merci")

    state = fabrique.admin.execute(
        "select etat, jeton from public.ia_fil where id = %s", (thread,)
    ).fetchone()
    assert state == ("libre", None)
    stored = fabrique.admin.execute(
        "select etat, issue from public.ia_tour where fil_id = %s and id = %s", (thread, turn)
    ).fetchone()
    assert stored == ("interrompu", "panne")


async def test_apres_une_preparation_ratee_la_generation_suivante_repart_du_dernier_point_complet(
    base: Base,
    memory: Memory,
    fabrique: Fabrique,
    person: Personne,
    thread: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = await play_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Des pâtes ce soir ?")
    cancelled = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Et un dessert ?")
    await fil.interrupt_turn(base, cancelled, issue="annule")

    async def seed_fails(*_arguments: object) -> None:
        raise OSError("connexion perdue")

    retried = uuid4()
    with monkeypatch.context() as patched:
        patched.setattr(memory, "seed", seed_fails)
        with pytest.raises(OSError, match="connexion perdue"):
            await open_turn(base, memory, person.foyer_id, person.id, thread, retried, "Merci")
    following = await open_turn(base, memory, person.foyer_id, person.id, thread, retried, "Merci")

    assert following.generation.number == first.generation.number + 2
    assert following.resumed_text is None
    assert await messages(memory, following.generation) == ["Des pâtes ce soir ?", "noté", "réponse 2"]
