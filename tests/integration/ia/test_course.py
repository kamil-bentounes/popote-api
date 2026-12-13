"""Les courses sur un fil (`ia/fil.py`) : deux reprises simultanées n'ouvrent qu'un tour, un même jeton ne
ferme qu'une fois. Deux connexions du pool, contre la base réelle ; la fabrique retire les foyers.
"""

import asyncio
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique, Personne
from _tour_d_essai import open_turn, run

from popote_api.errors import Probleme
from popote_api.ia import fil
from popote_api.ia.memoire import Memory
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

TEXT = "Des pâtes ce soir ?"


@pytest.fixture
def person(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
async def memory(base: Base) -> Memory:
    return Memory.of(base)


@pytest.fixture
async def thread(base: Base, person: Personne) -> UUID:
    return await fil.create_thread(base, household=person.foyer_id, person=person.id)


def outcomes(results: list[fil.Turn | BaseException]) -> list[str]:
    return sorted(
        "ouvert"
        if isinstance(result, fil.Turn)
        else result.code
        if isinstance(result, Probleme)
        else repr(result)
        for result in results
    )


async def test_deux_messages_simultanes_n_ouvrent_qu_un_tour(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    results = await asyncio.gather(
        *(open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), TEXT) for _ in range(2)),
        return_exceptions=True,
    )

    assert outcomes(results) == ["fil_occupe", "ouvert"]
    count = fabrique.admin.execute(
        "select count(*) from public.ia_tour where fil_id = %s", (thread,)
    ).fetchone()
    assert count == (1,)


async def test_deux_reprises_simultanees_du_meme_tour_n_ouvrent_qu_une_generation(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    turn = uuid4()
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, turn, TEXT)
    fabrique.admin.execute(
        "update public.ia_fil set bail_jusqu_a = public.maintenant() - interval '1 second' where id = %s",
        (thread,),
    )

    results = await asyncio.gather(
        *(open_turn(base, memory, person.foyer_id, person.id, thread, turn, TEXT) for _ in range(2)),
        return_exceptions=True,
    )

    assert outcomes(results) == ["fil_occupe", "ouvert"]
    generation = fabrique.admin.execute(
        "select generation from public.ia_fil where id = %s", (thread,)
    ).fetchone()
    assert generation == (opened.generation.number + 1,)


async def test_un_meme_jeton_ne_ferme_le_tour_qu_une_fois(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), TEXT)
    await run(memory, opened, TEXT)

    results = await asyncio.gather(
        *(
            fil.finish_turn(base, memory, opened, issue="repondu", response={"texte": str(n)})
            for n in range(2)
        ),
        return_exceptions=True,
    )

    assert results.count(None) == 1
    assert [type(result) for result in results if result is not None] == [fil.LeaseLostError]
    stored = fabrique.admin.execute(
        "select etat, reponse ->> 'texte' from public.ia_tour where fil_id = %s", (thread,)
    ).fetchone()
    assert stored is not None
    assert stored[0] == "fini"
    assert stored[1] in {"0", "1"}
