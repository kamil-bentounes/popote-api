"""Le fil de l'assistant (`ia/fil.py`) : un tour s'ouvre par compare-and-swap sous la personne et le foyer de
la session, se rejoue par son `turn_id`, tient le fil par un bail à jeton et se ferme par ce seul jeton.

Contre la base réelle ; la fabrique retire les foyers. Données inventées.
"""

import asyncio
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique, Personne
from _tour_d_essai import fingerprint, open_turn, play_turn, run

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


def thread_row(fabrique: Fabrique, thread: UUID) -> tuple[str, UUID | None, datetime | None, int]:
    row = fabrique.admin.execute(
        "select etat, jeton, bail_jusqu_a, generation from public.ia_fil where id = %s", (thread,)
    ).fetchone()
    assert row is not None
    return row  # type: ignore[return-value]


def expire_the_lease(fabrique: Fabrique, thread: UUID) -> None:
    fabrique.admin.execute(
        "update public.ia_fil set bail_jusqu_a = public.maintenant() - interval '1 second' where id = %s",
        (thread,),
    )


async def refusal(base: Base, memory: Memory, person: Personne, thread: UUID, text: str = TEXT) -> Probleme:
    with pytest.raises(Probleme) as refused:
        await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), text)
    return refused.value


async def test_un_tour_s_ouvre_sur_la_generation_du_fil_et_garde_le_message(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    turn = uuid4()
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, turn, TEXT)

    assert opened.generation.thread_id == f"{thread}.0"
    assert thread_row(fabrique, thread)[:2] == ("en_cours", opened.token)
    stored = fabrique.admin.execute(
        "select texte, etat from public.ia_tour where fil_id = %s and id = %s", (thread, turn)
    ).fetchone()
    assert stored == (TEXT, "en_cours")


async def test_le_fil_d_une_autre_personne_du_foyer_est_introuvable(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    other = fabrique.personne(person.foyer_id)

    refused = await refusal(base, memory, other, thread)

    assert (refused.status, refused.code) == (404, "fil_introuvable")
    assert thread_row(fabrique, thread)[0] == "libre"


async def test_le_fil_d_un_autre_foyer_est_introuvable(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    fabrique.admin.execute(
        "update public.ia_fil set household_id = %s where id = %s", (fabrique.foyer(), thread)
    )

    refused = await refusal(base, memory, person, thread)

    assert (refused.status, refused.code) == (404, "fil_introuvable")


async def test_un_fil_echu_est_introuvable(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    fabrique.admin.execute(
        "update public.ia_fil set expire_a = public.maintenant() - interval '1 second' where id = %s",
        (thread,),
    )

    refused = await refusal(base, memory, person, thread)

    assert (refused.status, refused.code) == (404, "fil_introuvable")


async def test_un_second_tour_pendant_le_premier_rend_fil_occupe(
    base: Base, memory: Memory, person: Personne, thread: UUID
) -> None:
    await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), TEXT)

    refused = await refusal(base, memory, person, thread)

    assert (refused.status, refused.code) == (409, "fil_occupe")


async def test_le_meme_turn_id_avec_un_autre_message_est_refuse(
    base: Base, memory: Memory, person: Personne, thread: UUID
) -> None:
    turn = uuid4()
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, turn, TEXT)
    await fil.interrupt_turn(base, opened, issue="annule")

    with pytest.raises(Probleme) as refused:
        await open_turn(base, memory, person.foyer_id, person.id, thread, turn, "Autre chose")

    assert (refused.value.status, refused.value.code) == (422, "cle_idempotence_reutilisee")


async def test_le_rejeu_d_un_tour_fini_rend_la_reponse_gardee_sans_rouvrir_le_fil(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    turn = uuid4()
    await play_turn(base, memory, person.foyer_id, person.id, thread, turn, TEXT)

    replayed = await fil.open_turn(
        base,
        memory,
        household=person.foyer_id,
        person=person.id,
        thread=thread,
        turn=turn,
        fingerprint=fingerprint(TEXT),
        text=TEXT,
    )

    assert replayed == fil.Replay({"texte": f"réponse à {TEXT}"})
    assert thread_row(fabrique, thread)[0] == "libre"


async def test_un_jeton_perime_ne_ferme_rien(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    """Un processus suspendu plus de 90 s reprend après qu'un autre a ouvert la génération suivante."""
    suspended = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), TEXT)
    expire_the_lease(fabrique, thread)
    current = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Et un dessert ?")

    await run(memory, suspended, TEXT)
    with pytest.raises(fil.LeaseLostError):
        await fil.finish_turn(base, memory, suspended, issue="repondu", response={"texte": "trop tard"})

    assert thread_row(fabrique, thread)[:2] == ("en_cours", current.token)
    assert current.generation.number == suspended.generation.number + 1
    stored = fabrique.admin.execute(
        "select etat, reponse from public.ia_tour where fil_id = %s and id = %s", (thread, suspended.turn)
    ).fetchone()
    assert stored == ("interrompu", None)
    assert not await fil.renew_lease(base, suspended)


async def test_le_bail_se_renouvelle_pendant_le_tour(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), TEXT)
    fabrique.admin.execute(
        "update public.ia_fil set bail_jusqu_a = public.maintenant() + interval '5 seconds' where id = %s",
        (thread,),
    )

    async with fil.holding_the_lease(base, opened, period=0.05):
        await asyncio.sleep(0.3)

    lease = thread_row(fabrique, thread)[2]
    remaining = fabrique.admin.execute("select %s - public.maintenant()", (lease,)).fetchone()
    assert remaining is not None
    assert remaining[0].total_seconds() > 60  # type: ignore[attr-defined]


async def test_un_bail_perdu_coupe_le_tour(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), TEXT)
    fabrique.admin.execute("update public.ia_fil set jeton = gen_random_uuid() where id = %s", (thread,))

    loop = asyncio.get_running_loop()
    started = loop.time()

    async with asyncio.timeout(2):
        with pytest.raises(fil.LeaseLostError):
            async with fil.holding_the_lease(base, opened, period=0.05):
                await asyncio.sleep(10)

    assert loop.time() - started < 1


async def test_un_tour_interrompu_rend_son_message_une_fois_a_la_generation_suivante(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    interrupted = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), TEXT)
    await fil.interrupt_turn(base, interrupted, issue="annule")
    assert thread_row(fabrique, thread)[:2] == ("libre", None)

    following = await play_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Et un dessert ?")
    after = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Merci")

    assert following.generation.number == interrupted.generation.number + 1
    assert following.resumed_text == TEXT
    assert after.resumed_text is None


async def test_interrompre_un_tour_perdu_ne_touche_pas_au_tour_courant(
    base: Base, memory: Memory, fabrique: Fabrique, person: Personne, thread: UUID
) -> None:
    lost = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), TEXT)
    expire_the_lease(fabrique, thread)
    current = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), "Et un dessert ?")

    await fil.interrupt_turn(base, lost, issue="annule")

    assert thread_row(fabrique, thread)[:2] == ("en_cours", current.token)
