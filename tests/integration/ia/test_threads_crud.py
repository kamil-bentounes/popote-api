"""Les routes des fils de l'assistant (plan socle 0.5 IA, I9a) : créer, lister, lire, effacer un fil, et la
liste des écrans que la palette propose sans modèle.

Contre la base réelle, avec un graphe d'essai dont l'état porte des messages au format du contrat et, à côté,
ce qu'un fournisseur aurait pu écrire : rien de cela ne doit sortir. La fabrique retire les foyers. Données
inventées.
"""

import operator
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final, TypedDict
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique, Personne
from _ia import Settings
from _tour_d_essai import Session, open_turn
from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb

from popote_api.ia import fil
from popote_api.ia.memoire import Generation, Memory
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

THREADS = "/api/v1/threads"
SCREENS = "/api/v1/assistant/ecrans"
PROVIDER_TEXT = "texte brut du fournisseur, jamais montré"
MAXIMUM_THREADS = 50


@dataclass
class World:
    sam: Acteur
    lea: Acteur
    orpheline: Acteur
    household: UUID
    fabrique: Fabrique

    def person(self, actor: Acteur) -> Personne:
        return Personne(actor.id, self.household)

    def seed_thread(self, actor: Acteur) -> UUID:
        """Un fil posé en base, sans passer par la route."""
        row = self.fabrique.admin.execute(
            "select private.ia_cree_le_fil(%s, %s)", (self.household, actor.id)
        ).fetchone()
        assert row is not None
        return UUID(str(row[0]))

    def expire(self, thread: UUID) -> None:
        self.fabrique.admin.execute(
            "update public.ia_fil set expire_a = public.maintenant() - interval '1 second' where id = %s",
            (thread,),
        )

    def count_threads(self, actor: Acteur) -> int:
        row = self.fabrique.admin.execute(
            "select count(*) from public.ia_fil where person_id = %s", (actor.id,)
        ).fetchone()
        assert row is not None
        return int(str(row[0]))


@pytest.fixture
def world(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, settings: Settings) -> World:
    del settings  # l'assistant est allumé ; un test l'éteint
    client = client_de(application_de_test(base, monkeypatch))
    household = fabrique.foyer()
    sam, lea = fabrique.personne(household), fabrique.personne(household)
    fabrique.admin.execute("update public.user_profile set role = 'owner' where id = %s", (sam.id,))

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return World(actor(sam.id), actor(lea.id), actor(fabrique.compte()), household, fabrique)


@pytest.fixture
async def memory(base: Base) -> Memory:
    return Memory.of(base)


def problem(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def create(actor: Acteur, **headers: str) -> UUID:
    response = await actor.ecrit("POST", THREADS, **headers)
    assert response.status_code == 201, response.text
    return UUID(response.json()["id"])


async def read(actor: Acteur, thread: UUID) -> dict[str, Any]:
    response = await actor.lit(f"{THREADS}/{thread}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# ── Un tour joué par un graphe d'essai ────────────────────────────────────────────────────────────


class State(TypedDict, total=False):
    messages: Annotated[list[dict[str, Any]], operator.add]
    resume: str


def message(
    role: str,
    text: str,
    block: tuple[UUID, int] | None = None,
    action: dict[str, Any] | None = None,
    *,
    turn: UUID | None = None,
) -> dict[str, Any]:
    """Un message tel que l'état le garde, avec une clé que le contrat ne connaît pas. Sans bouton ni tour, il
    n'a pas la clé `action` ni `turn_id`, comme un message écrit avant elles."""
    return (
        {
            "role": role,
            "at": datetime(2030, 3, 4, 12, 0, tzinfo=UTC).isoformat(),
            "segments": [{"t": "txt", "v": text}, {"t": "gras", "v": "!"}],
            "block_ref": None if block is None else {"id": str(block[0]), "version": block[1]},
            "brut": PROVIDER_TEXT,
        }
        | ({} if action is None else {"action": action})
        | ({} if turn is None else {"turn_id": str(turn)})
    )


def published(stored: dict[str, Any]) -> dict[str, Any]:
    """Ce que la route rend d'un message de l'état."""
    return {key: stored[key] for key in ("role", "segments", "block_ref")} | {
        "at": "2030-03-04T12:00:00Z",
        "turn_id": stored.get("turn_id"),
        "action": stored.get("action"),
    }


async def play(
    base: Base,
    memory: Memory,
    person: Personne,
    thread: UUID,
    text: str,
    *,
    finish: bool = True,
    with_block: bool = False,
    action: dict[str, Any] | None = None,
    before_turn_ids: bool = False,
) -> tuple[fil.Turn, list[dict[str, Any]]]:
    """Joue un tour : la personne parle, l'assistant répond (avec un bloc ou un bouton, sur demande) ; la
    réponse porte son tour, sauf `before_turn_ids`."""
    opened = await open_turn(base, memory, person.foyer_id, person.id, thread, uuid4(), text)
    block = (create_block(person, thread, opened.token), 1) if with_block else None
    answer_turn = None if before_turn_ids else opened.turn
    answer = message("assistant", f"réponse à {text}", block, action, turn=answer_turn)
    said = [message("person", text), answer]

    async def reply(_state: State) -> State:
        return {"messages": said[1:], "resume": PROVIDER_TEXT}

    graph = StateGraph(State, context_schema=Session)
    graph.add_node("reply", reply)
    graph.add_edge(START, "reply")
    graph.add_edge("reply", END)
    compiled = graph.compile(checkpointer=memory.saver)
    stream = memory.stream(
        compiled, {"messages": said[:1]}, opened.generation, context=Session(person.id, person.foyer_id)
    )
    async for _ in stream:
        pass
    if finish:
        await fil.finish_turn(base, memory, opened, issue="repondu", response={"segments": []})
    return opened, said


# Un récapitulatif que la lecture d'un fil sait rendre : sans repas dit, une ligne.
APPLE_LINE: Final = {
    "id": str(uuid4()),
    "mark": "compris",
    "label": "Pomme",
    "quantity": {"value": 150, "unit": "g"},
    "kcal": 78,
    "protein_g": 0.4,
    "source": "dit",
    "food_id": None,
    "question": None,
    "already_noted": False,
}
RECAP: Final = {
    "target": None,
    "lines": [APPLE_LINE],
    "total": {"kcal": 78, "protein_g": 0.4, "estimated": False},
    "missing": 0,
    "can_validate": True,
    "question": None,
}
# Relu par l'API : une ligne enregistrée sans `packaged` garde l'étiquette proposée.
# Un bloc d'avant 0708 n'a pas de `person_id` : il se lit au nom de la personne qui parle (nul).
READ_RECAP: Final = {**RECAP, "person_id": None, "lines": [{**APPLE_LINE, "packaged": True}]}


def create_block(person: Personne, thread: UUID, token: UUID) -> UUID:
    """Un bloc en attente, posé par le tour qui tient le fil."""
    with connecte(DSN_ADMIN) as admin:
        row = admin.execute(
            "select private.ia_cree_le_bloc(%s, %s, %s, %s, 'recapitulatif', %s, true) ->> 'id'",
            (person.foyer_id, person.id, thread, token, Jsonb(RECAP)),
        ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


# ── Créer ─────────────────────────────────────────────────────────────────────────────────────────


async def test_creer_un_fil_rend_201_et_son_identifiant(world: World) -> None:
    response = await world.sam.ecrit("POST", THREADS)

    assert response.status_code == 201, response.text
    thread = UUID(response.json()["id"])
    assert response.headers["Location"] == f"{THREADS}/{thread}"
    row = world.fabrique.admin.execute(
        "select person_id, household_id, expire_a - cree_le from public.ia_fil where id = %s", (thread,)
    ).fetchone()
    assert row == (world.sam.id, world.household, timedelta(days=30))


async def test_rejouer_la_creation_rend_le_meme_fil(world: World) -> None:
    key = str(uuid4())

    first = await world.sam.ecrit("POST", THREADS, cle=key)
    second = await world.sam.ecrit("POST", THREADS, cle=key)

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json() == second.json()
    assert second.headers["Location"] == first.headers["Location"]
    assert world.count_threads(world.sam) == 1


@pytest.mark.parametrize("value", [{"enabled": False}, None])
async def test_l_assistant_coupe_ne_cree_aucun_fil(
    world: World, settings: Settings, value: dict[str, bool] | None
) -> None:
    if value is None:
        world.fabrique.admin.execute("delete from public.instance_setting where key = 'assistant_actif'")
    else:
        settings.set("assistant_actif", value)

    response = await world.sam.ecrit("POST", THREADS)

    assert problem(response) == (503, "assistant_indisponible")
    assert world.count_threads(world.sam) == 0


async def test_cinquante_fils_au_plus_par_personne_sans_compter_les_echus(world: World) -> None:
    world.expire(world.seed_thread(world.sam))
    for _ in range(MAXIMUM_THREADS - 1):
        world.seed_thread(world.sam)
    world.seed_thread(world.lea)

    await create(world.sam)
    refused = await world.sam.ecrit("POST", THREADS)

    assert problem(refused) == (409, "trop_de_fils")
    assert world.count_threads(world.sam) == MAXIMUM_THREADS + 1
    await create(world.lea)


async def test_deux_creations_simultanees_au_quarante_neuvieme_fil_n_en_font_qu_une(world: World) -> None:
    for _ in range(MAXIMUM_THREADS - 1):
        world.seed_thread(world.sam)
    create_one = "select private.ia_cree_le_fil(%s, %s)"
    parameters = (world.household, world.sam.id)
    results: list[object] = []

    with connecte(DSN_ADMIN) as first, connecte(DSN_ADMIN) as second:
        first_row = first.execute(create_one, parameters).fetchone()

        def create_second() -> None:
            row = second.execute(create_one, parameters).fetchone()
            second.commit()
            results.append(None if row is None else row[0])

        waiting = threading.Thread(target=create_second)
        waiting.start()
        waiting.join(timeout=0.5)
        assert waiting.is_alive(), "la seconde création n'attend pas la première"
        first.commit()
        waiting.join(timeout=10)

    assert first_row is not None and first_row[0] is not None
    assert results == [None]
    assert world.count_threads(world.sam) == MAXIMUM_THREADS


async def test_une_personne_sans_foyer_ne_cree_aucun_fil(world: World) -> None:
    assert problem(await world.orpheline.ecrit("POST", THREADS)) == (403, "aucun_foyer")


# ── Lire ──────────────────────────────────────────────────────────────────────────────────────────


async def test_un_fil_neuf_n_a_ni_message_ni_bloc_ni_tour(world: World) -> None:
    thread = await create(world.sam)

    assert await read(world.sam, thread) == {
        "id": str(thread),
        "messages": [],
        "pending_block": None,
        "last_block": None,
        "last_turn": None,
    }


async def test_lire_un_fil_rend_ses_messages_son_bloc_en_attente_et_son_dernier_tour(
    world: World, base: Base, memory: Memory
) -> None:
    sam = world.person(world.sam)
    thread = await create(world.sam)
    fridge = {"type": "go", "screen": "/frigo", "title": "Frigo", "params": {}}
    _, first = await play(base, memory, sam, thread, "Des pâtes ce soir", action=fridge, before_turn_ids=True)
    turn, second = await play(base, memory, sam, thread, "Avec du parmesan", with_block=True)

    response = await world.sam.lit(f"{THREADS}/{thread}")

    assert response.status_code == 200
    assert PROVIDER_TEXT not in response.text
    body = response.json()
    assert body["messages"] == [published(stored) for stored in (*first, *second)]
    assert [message["action"] for message in body["messages"]] == [None, fridge, None, None]
    # La réponse porte son tour (« Ce n'est pas ça ») ; un message d'avant ce champ se lit sans.
    assert [message["turn_id"] for message in body["messages"]] == [None, None, None, str(turn.turn)]
    block = second[1]["block_ref"]
    pending = body["pending_block"]
    assert {key: pending[key] for key in ("id", "version", "kind", "can_validate", "content")} == {
        "id": block["id"],
        "version": 1,
        "kind": "recapitulatif",
        "can_validate": True,
        "content": READ_RECAP,
    }
    assert (pending["state"], pending["recompose_reason"]) == ("pending", None)
    assert set(pending) == {
        "id",
        "version",
        "kind",
        "day",
        "expires_at",
        "state",
        "can_validate",
        "recompose_reason",
        "content",
    }
    assert body["last_block"] == pending
    assert body["last_turn"] == {"state": "finished", "issue": "repondu"}


async def test_un_tour_coupe_laisse_lire_le_dernier_point_complet(
    world: World, base: Base, memory: Memory
) -> None:
    sam = world.person(world.sam)
    thread = await create(world.sam)
    _, complete = await play(base, memory, sam, thread, "Des pâtes ce soir")
    cut, _ = await play(base, memory, sam, thread, "Et demain ?", finish=False)
    await fil.interrupt_turn(base, cut, issue="panne")

    body = await read(world.sam, thread)

    assert body["messages"] == [published(stored) for stored in complete]
    assert body["last_turn"] == {"state": "interrupted", "issue": "panne"}


async def test_un_tour_en_cours_se_lit_sans_ce_qu_il_a_deja_ecrit(
    world: World, base: Base, memory: Memory
) -> None:
    sam = world.person(world.sam)
    thread = await create(world.sam)
    _, complete = await play(base, memory, sam, thread, "Des pâtes ce soir")
    await play(base, memory, sam, thread, "Et demain ?", finish=False)

    body = await read(world.sam, thread)

    assert body["messages"] == [published(stored) for stored in complete]
    assert body["last_turn"] == {"state": "running", "issue": None}


async def test_un_point_elague_pendant_la_lecture_fait_relire_le_fil(
    world: World, base: Base, memory: Memory, monkeypatch: pytest.MonkeyPatch
) -> None:
    sam = world.person(world.sam)
    thread = await create(world.sam)
    _, first = await play(base, memory, sam, thread, "Des pâtes ce soir")
    later: list[dict[str, Any]] = []
    read_values = Memory.values_at
    raced = False

    async def two_turns_in_between(self: Memory, generation: Generation, point: UUID) -> dict[str, Any]:
        # Deux tours passent entre la lecture du fil et celle de son point : le second élague le point lu.
        nonlocal raced
        if not raced:
            raced = True
            for text in ("Et demain ?", "Et après-demain ?"):
                later.extend((await play(base, memory, sam, thread, text))[1])
        return await read_values(self, generation, point)

    monkeypatch.setattr(Memory, "values_at", two_turns_in_between)

    body = await read(world.sam, thread)

    assert raced
    assert body["messages"] == [published(stored) for stored in (*first, *later)]


async def test_un_fil_inconnu_ou_echu_est_introuvable(world: World) -> None:
    expired = await create(world.sam)
    world.expire(expired)

    for thread in (uuid4(), expired):
        assert problem(await world.sam.lit(f"{THREADS}/{thread}")) == (404, "fil_introuvable")
        assert problem(await world.sam.ecrit("DELETE", f"{THREADS}/{thread}")) == (404, "fil_introuvable")


async def test_un_fil_de_sam_hors_de_son_foyer_n_est_ni_lu_ni_liste(world: World) -> None:
    elsewhere = world.fabrique.foyer()
    stray = uuid4()
    world.fabrique.admin.execute(
        "insert into public.ia_fil (id, person_id, household_id, cree_le, derniere_activite, expire_a)"
        " values (%s, %s, %s, now(), now(), now() + interval '30 days')",
        (stray, world.sam.id, elsewhere),
    )

    assert problem(await world.sam.lit(f"{THREADS}/{stray}")) == (404, "fil_introuvable")
    assert (await world.sam.lit(THREADS)).json()["items"] == []


# ── Lister ────────────────────────────────────────────────────────────────────────────────────────


async def test_la_liste_va_du_plus_recent_au_plus_ancien_page_par_page(
    world: World, base: Base, memory: Memory
) -> None:
    oldest, middle, newest = [await create(world.sam) for _ in range(3)]
    expired = await create(world.sam)
    await create(world.lea)
    await play(base, memory, world.person(world.sam), middle, "Des pâtes", with_block=True)
    world.expire(expired)
    for days, thread in enumerate((newest, middle, oldest)):
        world.fabrique.admin.execute(
            "update public.ia_fil set derniere_activite = now() - %s where id = %s",
            (timedelta(days=days), thread),
        )

    first = await world.sam.lit(f"{THREADS}?limit=2")
    second = await world.sam.lit(f"{THREADS}?limit=2&cursor={first.json()['next_cursor']}")

    listed = [*first.json()["items"], *second.json()["items"]]
    assert [UUID(item["id"]) for item in listed] == [newest, middle, oldest]
    assert [item["has_pending_block"] for item in listed] == [False, True, False]
    assert set(listed[0]) == {"id", "last_activity_at", "expires_at", "has_pending_block"}
    assert second.json()["next_cursor"] is None


async def test_un_bloc_echu_n_est_plus_en_attente(world: World, base: Base, memory: Memory) -> None:
    thread = await create(world.sam)
    await play(base, memory, world.person(world.sam), thread, "Des pâtes", with_block=True)
    world.fabrique.admin.execute(
        "update public.ia_bloc set expire_a = public.maintenant() - interval '1 second' where fil_id = %s",
        (thread,),
    )

    assert (await world.sam.lit(THREADS)).json()["items"][0]["has_pending_block"] is False
    assert (await read(world.sam, thread))["pending_block"] is None


async def test_la_liste_se_relit_par_son_etag_et_refuse_un_curseur_altere(world: World) -> None:
    await create(world.sam)
    listed = await world.sam.lit(THREADS)

    unchanged = await world.sam.client.get(
        THREADS, headers=world.sam.cookies | {"If-None-Match": listed.headers["ETag"]}
    )
    await create(world.sam)
    changed = await world.sam.client.get(
        THREADS, headers=world.sam.cookies | {"If-None-Match": listed.headers["ETag"]}
    )

    assert unchanged.status_code == 304
    assert changed.status_code == 200
    assert problem(await world.sam.lit(f"{THREADS}?cursor=altere")) == (400, "curseur_invalide")


# ── Effacer ───────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def journal(world: World) -> Iterator[Callable[[UUID], bool]]:
    """Le journal des effacements, vidé des fils du test à la fin."""
    erased: list[UUID] = []

    def logged(thread: UUID) -> bool:
        erased.append(thread)
        row = world.fabrique.admin.execute(
            "select count(*) from public.ia_effacement where fil_id = %s", (thread,)
        ).fetchone()
        return row == (1,)

    yield logged
    world.fabrique.admin.execute("delete from public.ia_effacement where fil_id = any(%s)", (erased,))


def remaining(admin: psycopg.Connection[tuple[object, ...]], thread: UUID) -> dict[str, object]:
    counts: dict[str, object] = {}
    for table, column in (("ia_fil", "id"), ("ia_tour", "fil_id"), ("ia_bloc", "fil_id")):
        counts[table] = admin.execute(
            f"select count(*) from public.{table} where {column} = %s",  # noqa: S608
            (thread,),
        ).fetchone()
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        counts[table] = admin.execute(
            f"select count(*) from public.{table} where thread_id like %s",  # noqa: S608
            (f"{thread}.%",),
        ).fetchone()
    return counts


async def test_effacer_un_fil_efface_ses_tours_ses_blocs_et_les_points_de_toutes_ses_generations(
    world: World, base: Base, memory: Memory, journal: Callable[[UUID], bool]
) -> None:
    sam = world.person(world.sam)
    thread = await create(world.sam)
    cut, _ = await play(base, memory, sam, thread, "Des pâtes ce soir", with_block=True)
    await fil.interrupt_turn(base, cut, issue="panne")
    await play(base, memory, sam, thread, "Et demain ?")
    kept = await create(world.sam)

    erased = await world.sam.ecrit("DELETE", f"{THREADS}/{thread}")

    assert erased.status_code == 204
    assert all(count == (0,) for count in remaining(world.fabrique.admin, thread).values())
    assert journal(thread)
    assert problem(await world.sam.lit(f"{THREADS}/{thread}")) == (404, "fil_introuvable")
    assert problem(await world.sam.ecrit("DELETE", f"{THREADS}/{thread}")) == (404, "fil_introuvable")
    assert [UUID(item["id"]) for item in (await world.sam.lit(THREADS)).json()["items"]] == [kept]


async def test_effacer_un_fil_pendant_un_tour_le_tour_ne_ferme_plus_rien(
    world: World, base: Base, memory: Memory, journal: Callable[[UUID], bool]
) -> None:
    sam = world.person(world.sam)
    thread = await create(world.sam)
    running, _ = await play(base, memory, sam, thread, "Des pâtes ce soir", finish=False)

    assert (await world.sam.ecrit("DELETE", f"{THREADS}/{thread}")).status_code == 204
    assert journal(thread)
    with pytest.raises(fil.LeaseLostError):
        await fil.finish_turn(base, memory, running, issue="repondu", response={"segments": []})
    assert remaining(world.fabrique.admin, thread)["ia_fil"] == (0,)


async def test_un_tour_qui_tient_le_fil_sans_aucun_point_n_est_pas_pris_pour_un_fil_efface(
    world: World, base: Base, memory: Memory
) -> None:
    sam = world.person(world.sam)
    thread = await create(world.sam)
    opened = await open_turn(base, memory, sam.foyer_id, sam.id, thread, uuid4(), "Des pâtes ce soir")

    with pytest.raises(LookupError):
        await fil.finish_turn(base, memory, opened, issue="repondu", response={"segments": []})


# ── Les écrans ────────────────────────────────────────────────────────────────────────────────────


async def screens(actor: Acteur, query: str | None = None) -> dict[str, dict[str, Any]]:
    response = await actor.client.get(
        SCREENS, params={"q": query} if query is not None else {}, headers=actor.cookies
    )
    assert response.status_code == 200, response.text
    return {screen["id"]: screen for screen in response.json()["screens"]}


async def test_les_ecrans_ouverts_a_la_personne_avec_leurs_parametres(world: World) -> None:
    for_sam, for_lea = await screens(world.sam), await screens(world.lea)

    assert for_sam["/foyer/retirer/$id"] == {
        "id": "/foyer/retirer/$id",
        "title": "Retirer du foyer",
        "params": {"id": str(world.lea.id)},
    }
    assert "/foyer/retirer/$id" not in for_lea
    assert for_sam["/budget"] == {"id": "/budget", "title": "Budget", "params": {}}
    assert for_sam["/cuisiner/nouvelle"] == {
        "id": "/cuisiner/nouvelle",
        "title": "Nouvelle session",
        "params": {},
    }


async def test_les_ecrans_d_une_personne_sans_foyer(world: World) -> None:
    assert set(await screens(world.orpheline)) == {"/compte", "/compte/supprimer", "/reglages/aide/bug"}


async def test_la_recherche_d_ecrans_filtre_par_nom(world: World) -> None:
    found = await screens(world.sam, "budg")

    assert found and all(screen_id.startswith("/budget") for screen_id in found)


async def test_une_recherche_d_ecrans_trop_longue_est_refusee(world: World) -> None:
    response = await world.sam.client.get(SCREENS, params={"q": "x" * 201}, headers=world.sam.cookies)

    assert response.status_code == 422
