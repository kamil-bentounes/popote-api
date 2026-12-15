"""Le flux d'un tour de l'assistant (plan socle 0.5 IA, I9b) : `POST /api/v1/threads/{id}/messages`.

Contre la base réelle et l'application complète, le graphe parent servi par le vrai routeur et un modèle
simulé. Chaque test route ses tâches vers des maillons à lui, inconnus du catalogue livré : leurs compteurs ne
touchent ceux d'aucun autre banc. httpx garde le flux entier avant de le rendre ; la coupure du client se joue
donc par un appel ASGI direct. Données inventées.
"""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
import yaml
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _ia import Settings
from fastapi import FastAPI
from psycopg import sql
from pydantic import BaseModel
from starlette.types import Message

from popote_api.ia import fil, maillons, sse, trace
from popote_api.ia.adaptateurs.base import (
    Call,
    Reply,
    Result,
    SimulatedModel,
    Slow,
    Step,
    Structured,
    Text,
    TextDelta,
    ToolCall,
    TranscriptionCall,
    reply,
)
from popote_api.ia.assistant import Assistant
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import CONFIG_PATH, LimitUnit, LlmConfig
from popote_api.ia.manuel import load_manual
from popote_api.ia.memoire import Memory
from popote_api.ia.outils.ecrans import load_catalogue
from popote_api.ia.outils.registre import load_registry
from popote_api.infra.db import Base
from popote_api.schemas.assistant import TurnReply

pytestmark = pytest.mark.integration

THREADS = "/api/v1/threads"
CATALOGUE = load_catalogue()
REGISTRY = load_registry(CATALOGUE)
MANUAL = load_manual(CATALOGUE)
LINK_TABLES = ("ia_maillon_reservation", "ia_maillon_conso", "ia_maillon_limite", "ia_maillon_etat")
ADMITTED = {"report": "0" * 64, "level": "equivalent", "date": "2026-11-20"}
REDUCED = {**ADMITTED, "level": "reduit"}
AN_HOUR = 3600
TO_ANSWER = '{"route": "repondre", "confidence": 0.95, "difficulty": "directe", "data_needed": []}'
WITH_TOOLS = '{"route": "repondre", "confidence": 0.95, "difficulty": "outils", "data_needed": []}'


@dataclass(frozen=True)
class Links:
    """Les maillons du test, gratuits chez Groq : l'aiguillage et la réponse."""

    routing: str
    answer: str

    def config(
        self, answer_chain: list[dict[str, Any]] | None = None, also_answering: tuple[str, ...] = ()
    ) -> LlmConfig:
        """Le catalogue livré, l'aiguillage et les deux réponses servis d'abord par les maillons du test. Ceux
        livrés chez Groq sortent des chaînes ; les autres restent pour les préréglages, sans client ou sans
        budget ils ne servent pas."""
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
        for link in (self.routing, self.answer):
            data["models"][link.split("/", 1)[1]] = {"capabilities": ["tools", "json"], "status": "ga"}
            data["links"][link] = {"prices": {"input": 0, "cached_input": 0, "output": 0}}
        # Une tâche qui parle n'admet qu'un maillon à voix écrite : ses maillons livrés restent non admis.
        speaking = {task for task, spec in data["tasks"].items() if "voice" in spec["required_capabilities"]}
        data["chains"] = {
            task: chain if task in speaking else [{**entry, "admission": ADMITTED} for entry in chain]
            for task, chain in data["chains"].items()
        }
        answering = answer_chain or [{"link": self.answer, "admission": ADMITTED}]
        for task, ours in (
            ("aiguillage", [{"link": self.routing, "admission": ADMITTED}]),
            ("repondre_directe", answering),
            ("repondre_outils", answering),
            *((task, answering) for task in also_answering),
        ):
            shipped = [entry for entry in data["chains"][task] if not entry["link"].startswith("groq/")]
            data["chains"][task] = [*ours, *shipped]
        return LlmConfig.model_validate(data)


@dataclass
class World:
    app: FastAPI
    sam: Acteur
    lea: Acteur
    household: UUID
    fabrique: Fabrique
    links: Links
    # Le maillon du miroir d'où la base juge Popote disponible.
    popote: str

    def serve(self, scripts: Mapping[str, list[Step]], config: LlmConfig | None = None) -> SimulatedModel:
        """L'assistant de l'application, servi par un modèle simulé pour chaque palier des maillons écrits."""
        model = SimulatedModel({link: list(steps) for link, steps in scripts.items()})
        tiers = {ProviderTier(link.split("/", 1)[0]) for link in scripts}
        self.app.state.assistant = Assistant(
            config or self.links.config(), dict.fromkeys(tiers, model), CATALOGUE, REGISTRY, MANUAL
        )
        return model

    def answers(self, *steps: Step, routing: str = TO_ANSWER) -> SimulatedModel:
        return self.serve({self.links.routing: [reply(routing)], self.links.answer: list(steps)})

    def thread(self) -> UUID:
        row = self.fabrique.admin.execute(
            "select private.ia_cree_le_fil(%s, %s)", (self.household, self.sam.id)
        ).fetchone()
        assert row is not None
        return UUID(str(row[0]))

    def rest_popote(self, state: str, interval: str | None) -> None:
        """Toute la chaîne du miroir au repos (ou retirée) dès maintenant, jusqu'à `interval` après."""
        self.fabrique.admin.execute(
            "insert into public.ia_maillon_etat (maillon, etat, jusqu_a, motif, depuis)"
            " values (%s, %s, public.maintenant() + %s::interval, 'essai', public.maintenant())",
            (self.popote, state, interval),
        )

    def turns(self, thread: UUID) -> list[tuple[str, str | None]]:
        rows = self.fabrique.admin.execute(
            "select etat, issue from public.ia_tour where fil_id = %s order by cree_le", (thread,)
        ).fetchall()
        return [(str(state), None if issue is None else str(issue)) for state, issue in rows]


@pytest.fixture
def links(fabrique: Fabrique) -> Iterator[Links]:
    names = Links(
        routing=f"groq/essai-{uuid4().hex[:12]}",
        answer=f"groq/essai-{uuid4().hex[:12]}",
    )
    yield names
    for table in LINK_TABLES:
        fabrique.admin.execute(
            sql.SQL("delete from {} where maillon = any(%s)").format(sql.Identifier("public", table)),
            ([names.routing, names.answer],),
        )


@pytest.fixture
def world(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, links: Links, popote_available: str
) -> World:
    app = application_de_test(base, monkeypatch)
    client = client_de(app)
    household = fabrique.foyer()
    sam, lea = fabrique.personne(household), fabrique.personne(household)

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return World(app, actor(sam.id), actor(lea.id), household, fabrique, links, popote_available)


def body(text: str, turn: UUID | None = None, **fields: Any) -> dict[str, Any]:
    return {"turn_id": str(turn or uuid4()), "text": text, "screen": "/", **fields}


async def send(actor: Acteur, thread: UUID, payload: dict[str, Any]) -> httpx.Response:
    return await actor.client.post(f"{THREADS}/{thread}/messages", json=payload, headers=actor.entetes())


def events(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    """Les événements du flux, dans l'ordre, sans les battements."""
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    parsed = []
    for chunk in response.text.split("\n\n"):
        if not chunk or chunk.startswith(":"):
            continue
        name, data = chunk.split("\n")
        parsed.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return parsed


def named(stream: list[tuple[str, dict[str, Any]]], name: str) -> list[dict[str, Any]]:
    return [data for event_name, data in stream if event_name == name]


def problem(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


# ── Le flux ───────────────────────────────────────────────────────────────────────────────────────


async def test_un_tour_diffuse_fil_etat_texte_puis_fin_et_garde_sa_reponse(world: World) -> None:
    world.answers(reply("Ce soir, un **gratin**."))
    thread, turn = world.thread(), uuid4()

    response = await send(world.sam, thread, body("Qu'est-ce que je mange ce soir ?", turn))

    stream = events(response)
    assert [name for name, _ in stream] == ["fil", "etat", "texte", "fin"]
    assert stream[0][1] == {"turn_id": str(turn)}
    assert stream[1][1] == {"etat": "pense"}
    segments = [{"t": "txt", "v": "Ce soir, un "}, {"t": "gras", "v": "gratin"}, {"t": "txt", "v": "."}]
    assert stream[2][1] == {"segments": segments}
    assert stream[3][1] == {
        "turn_id": str(turn),
        "segments": segments,
        "action": None,
        "mode": "normal",
        "back_at": None,
        "served_by": None,
        "reduced_reason": None,
        "remaining_today": None,
    }
    TurnReply.model_validate(stream[3][1])  # la fin suit le contrat publié
    assert response.headers["cache-control"] == "no-store, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    assert world.turns(thread) == [("fini", "repondu")]
    read = await world.sam.lit(f"{THREADS}/{thread}")
    assert [message["segments"] for message in read.json()["messages"]] == [
        [{"t": "txt", "v": "Qu'est-ce que je mange ce soir ?"}],
        segments,
    ]


async def test_un_repas_dit_depuis_l_accueil_finit_sur_un_recapitulatif_qui_attend_sa_validation(
    world: World,
) -> None:
    world.fabrique.admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite_g)"
        " values (%s, 'Yaourt de la ferme', 60, 4, 125)",
        (world.household,),
    )
    line = {
        "label": "Yaourt de la ferme",
        "quantity": {"value": 2, "unit": "piece"},
        "kcal": None,
        "protein_g": None,
    }
    said = {"meal": None, "days_ago": None, "for_other": False, "lines": [line], "not_understood": []}
    world.serve(
        {world.links.answer: [reply(json.dumps(said))]}, world.links.config(also_answering=("repas_dit",))
    )
    row = world.fabrique.admin.execute("select public.aujourdhui()").fetchone()
    assert row is not None
    target = {"day": row[0].isoformat(), "meal": "lunch", "portion_id": None}
    thread = world.thread()

    stream = events(await send(world.sam, thread, body("J'ai mangé deux yaourts de la ferme", target=target)))

    assert [name for name, _ in stream] == ["fil", "etat", "texte", "fin"]
    said_back = [
        {"t": "txt", "v": "Voici "},
        {"t": "gras", "v": "ton déjeuner"},
        {"t": "txt", "v": " : vérifie, puis valide."},
    ]
    assert stream[3][1]["segments"] == said_back
    assert world.turns(thread) == [("fini", "repondu")]
    state = world.fabrique.admin.execute("select etat from public.ia_fil where id = %s", (thread,)).fetchone()
    assert state == ("attente_validation",)
    read = (await world.sam.lit(f"{THREADS}/{thread}")).json()
    block = read["pending_block"]
    assert (block["kind"], block["version"], block["can_validate"]) == ("recapitulatif", 1, True)
    assert block["content"]["target"] == target
    assert [(line["label"], line["kcal"]) for line in block["content"]["lines"]] == [
        ("Yaourt de la ferme", 150)
    ]
    assert read["messages"][-1]["block_ref"] == {"id": block["id"], "version": 1}


async def test_un_outil_appele_se_dit_par_son_nom_avant_la_reponse(world: World) -> None:
    model = world.answers(
        Reply((Text("Je regarde ta journée."), ToolCall("lire_ma_journee", {}))),
        reply("Rien de noté aujourd'hui."),
        routing=WITH_TOOLS,
    )

    stream = events(await send(world.sam, world.thread(), body("Qu'est-ce que je mange ce midi ?")))

    assert [name for name, _ in stream] == ["fil", "etat", "etat", "texte", "fin"]
    assert stream[2][1] == {"etat": "outil", "outils": ["lire_ma_journee"]}
    assert [call.link for call in model.sent] == [world.links.routing, world.links.answer, world.links.answer]


async def test_le_flux_bat_tant_que_le_modele_reflechit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sse, "HEARTBEAT_SECONDS", 0.05)
    world.answers(Slow(0.4, reply("Un gratin.")))

    response = await send(world.sam, world.thread(), body("Et ce soir ?"))

    assert response.text.count(sse.HEARTBEAT.decode()) >= 3
    assert [name for name, _ in events(response)] == ["fil", "etat", "texte", "fin"]


async def test_un_texte_du_modele_reste_du_texte_inerte(world: World) -> None:
    forged = "<b>gras</b> [lien](https://exemple.fr) ![image](https://exemple.fr/i.png) <script>x</script>"
    world.answers(reply(f"{forged} **vrai gras**"))

    stream = events(await send(world.sam, world.thread(), body("Une idée ?")))

    [text] = named(stream, "texte")
    assert text["segments"] == [{"t": "txt", "v": f"{forged} "}, {"t": "gras", "v": "vrai gras"}]


async def test_une_reponse_d_un_modele_plus_leger_dit_son_nom_son_reste_et_le_retour_lus_des_compteurs(
    world: World,
) -> None:
    # Le seul maillon de la réponse qui ait un client est admis `reduit`, dix réponses par jour ; celui du
    # miroir, à son niveau, se repose une heure : `ia_limite()` dit `reduced`.
    world.fabrique.admin.execute(
        "insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, pire_cas_microusd,"
        " selectionnable, reduit, pire_cas_unites, lignes_requises, lignes_sante)"
        " values ('repondre_directe', 2, %s, 'reduit', 0, true, true, '{\"requests\": 1}', '{}', '{}')",
        (world.links.answer,),
    )
    world.fabrique.admin.execute(
        "insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond)"
        " values (%s, 'requests', 'day', 10)",
        (world.links.answer,),
    )
    world.rest_popote("repos", "1 hour")
    config = world.links.config([{"link": world.links.answer, "admission": REDUCED}])
    world.serve({world.links.routing: [reply(TO_ANSWER)], world.links.answer: [reply("Un gratin.")]}, config)

    stream = events(await send(world.sam, world.thread(), body("Une idée ?")))

    assert [name for name, _ in stream] == ["fil", "etat", "texte", "fin"]
    [end] = named(stream, "fin")
    limit = (await world.sam.lit("/api/v1/assistant/limite")).json()
    assert limit["mode"] == "reduced"
    label = config.label_of(world.links.answer)
    assert (end["mode"], end["served_by"], end["reduced_reason"], end["remaining_today"]) == (
        "reduced",
        label,
        limit["cause"],
        9,
    )
    assert datetime.fromisoformat(end["back_at"]) == datetime.fromisoformat(limit["back_at"])
    text = "".join(segment["v"] for segment in end["segments"])
    assert text.startswith(
        f"Je suis en mode réduit. Je réponds avec un autre modèle ({label}) ; il me reste 9 réponses d'ici "
    )
    assert text.endswith(" Un gratin.")
    TurnReply.model_validate(end)


async def test_une_limite_atteinte_en_route_met_le_tour_au_repos_et_le_dit(world: World, base: Base) -> None:
    world.fabrique.admin.execute(
        "insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond)"
        " values (%s, 'requests', 'day', 1)",
        (world.links.answer,),
    )
    assert isinstance(
        await maillons.reserve(base, world.links.answer, {LimitUnit.REQUESTS: 1}), maillons.Granted
    )
    world.answers()

    stream = events(await send(world.sam, world.thread(), body("Une idée ?")))

    assert [name for name, _ in stream] == ["fil", "etat", "texte", "limite", "fin"]
    [limit], [end] = named(stream, "limite"), named(stream, "fin")
    assert limit["back_at"] is not None
    assert (end["mode"], end["back_at"]) == ("rest", limit["back_at"])


async def test_la_navigation_rend_son_bouton_dans_la_fin(world: World) -> None:
    world.serve({})

    stream = events(await send(world.sam, world.thread(), body("Frigo")))

    [end] = named(stream, "fin")
    assert end["action"] == {"type": "go", "screen": "/frigo", "title": "Frigo", "params": {}}


# ── Le rejeu et les refus ─────────────────────────────────────────────────────────────────────────


async def test_le_meme_turn_id_rend_la_reponse_gardee_meme_apres_d_autres_tours(world: World) -> None:
    world.serve(
        {
            world.links.routing: [reply(TO_ANSWER), reply(TO_ANSWER)],
            world.links.answer: [reply("Un gratin."), reply("Une soupe.")],
        }
    )
    thread, turn = world.thread(), uuid4()
    first = await send(world.sam, thread, body("Une idée ?", turn))
    [kept] = named(events(first), "fin")
    events(await send(world.sam, thread, body("Une autre ?")))
    model = world.answers()

    replays = [await send(world.sam, thread, body("Une idée ?", turn)) for _ in range(2)]

    for replay in replays:
        assert replay.status_code == 200
        assert replay.headers["content-type"] == "application/json"
        assert replay.json() == kept
    assert model.sent == []
    assert world.turns(thread) == [("fini", "repondu"), ("fini", "repondu")]


async def test_le_meme_turn_id_avec_un_autre_message_est_refuse(world: World) -> None:
    world.answers(reply("Un gratin."))
    thread, turn = world.thread(), uuid4()
    events(await send(world.sam, thread, body("Une idée ?", turn)))

    for changed in (body("Une autre idée ?", turn), body("Une idée ?", turn, screen="/frigo")):
        assert problem(await send(world.sam, thread, changed)) == (422, "cle_idempotence_reutilisee")


async def test_une_cible_sans_person_id_garde_l_empreinte_d_avant_ce_champ(world: World) -> None:
    world.answers(reply("Un gratin."))
    thread, turn = world.thread(), uuid4()
    target = {"day": "2026-11-20", "meal": "lunch", "portion_id": None}
    events(await send(world.sam, thread, body("Une idée ?", turn, target=target)))

    stored = world.fabrique.admin.execute(
        "select empreinte from public.ia_tour where id = %s", (turn,)
    ).fetchone()

    before = {"screen": "/", "target": target, "text": "Une idée ?"}
    canonical = json.dumps(before, sort_keys=True, separators=(",", ":"))
    assert stored == (hashlib.sha256(canonical.encode()).hexdigest(),)


async def test_un_tour_en_cours_rend_le_fil_occupe(world: World, base: Base) -> None:
    thread = world.thread()
    await fil.open_turn(
        base,
        Memory.of(base),
        household=world.household,
        person=world.sam.id,
        thread=thread,
        turn=uuid4(),
        fingerprint="0" * 64,
        text="Une idée ?",
    )
    world.answers()

    assert problem(await send(world.sam, thread, body("Une autre ?"))) == (409, "fil_occupe")


async def test_le_fil_d_un_autre_est_introuvable(world: World) -> None:
    world.answers()
    thread = world.thread()

    assert problem(await send(world.lea, thread, body("Une idée ?"))) == (404, "fil_introuvable")
    assert world.turns(thread) == []


async def test_un_message_de_plus_de_2000_caracteres_est_refuse(world: World) -> None:
    world.answers(reply("Lu."))
    thread = world.thread()

    assert problem(await send(world.sam, thread, body("z" * 2001))) == (422, "message_trop_long")
    assert world.turns(thread) == []
    assert [name for name, _ in events(await send(world.sam, thread, body("z" * 2000)))][-1] == "fin"


async def test_au_dela_de_8_tours_par_minute_la_personne_attend(world: World) -> None:
    world.answers()
    for _ in range(8):
        assert problem(await send(world.sam, uuid4(), body("Une idée ?"))) == (404, "fil_introuvable")

    refused = await send(world.sam, world.thread(), body("Une idée ?"))

    assert problem(refused) == (429, "trop_de_requetes")
    assert refused.headers["ratelimit-policy"] == '"turns";q=8;w=60'
    assert int(refused.headers["retry-after"]) > 0


async def test_l_assistant_en_pause_ne_commence_aucun_tour(world: World, settings: Settings) -> None:
    world.answers()
    thread = world.thread()
    settings.set("assistant_actif", {"enabled": False})

    assert problem(await send(world.sam, thread, body("Une idée ?"))) == (503, "assistant_indisponible")
    assert world.turns(thread) == []


async def test_toute_la_chaine_au_repos_refuse_le_tour_avec_l_heure_de_retour(world: World) -> None:
    world.answers(reply("Jamais servie."))
    thread = world.thread()
    world.rest_popote("repos", "1 hour")
    rest = (await world.sam.lit("/api/v1/assistant/limite")).json()

    response = await send(world.sam, thread, body("Une idée ?"))

    assert problem(response) == (429, "limite_assistant")
    assert rest["back_at"] is not None
    assert (response.json()["cause"], response.json()["back_at"]) == (rest["cause"], rest["back_at"])
    assert AN_HOUR - 60 <= int(response.headers["Retry-After"]) <= AN_HOUR
    assert world.turns(thread) == []


async def test_une_chaine_sans_heure_de_retour_refuse_le_tour_par_un_503(world: World) -> None:
    world.answers(reply("Jamais servie."))
    thread = world.thread()
    world.rest_popote("retire", None)

    response = await send(world.sam, thread, body("Une idée ?"))

    assert problem(response) == (503, "assistant_indisponible")
    assert "Retry-After" not in response.headers
    assert world.turns(thread) == []


async def test_sans_aucune_cle_de_modele_aucun_tour_ne_commence(world: World) -> None:
    world.app.state.assistant = None
    thread = world.thread()

    assert problem(await send(world.sam, thread, body("Une idée ?"))) == (503, "assistant_indisponible")
    assert world.turns(thread) == []


# ── Les fins sans réponse ─────────────────────────────────────────────────────────────────────────


async def test_la_minuterie_du_tour_coupe_le_tour_par_une_erreur(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sse, "TURN_SECONDS", 0.3)
    world.answers(Slow(3, reply("Trop tard.")))
    thread = world.thread()

    stream = events(await send(world.sam, thread, body("Une idée ?")))

    assert stream[-1] == ("erreur", {"issue": "delai"})
    assert not named(stream, "fin")
    assert world.turns(thread) == [("interrompu", "delai")]


async def test_une_panne_d_un_noeud_rend_une_erreur_sans_rien_du_fournisseur(world: World) -> None:
    # Aucune réponse écrite pour le maillon : le modèle simulé lève une erreur qui le nomme.
    world.serve({world.links.routing: [reply(TO_ANSWER)]})
    thread = world.thread()

    response = await send(world.sam, thread, body("Une idée ?"))

    stream = events(response)
    assert stream[-1] == ("erreur", {"issue": "panne"})
    assert [name for name, _ in stream].count("erreur") == 1
    assert world.links.answer not in response.text
    assert world.turns(thread) == [("interrompu", "panne")]


@dataclass
class Answering:
    """Le modèle simulé, qui dit quand la réponse commence à s'écrire."""

    model: SimulatedModel
    started: asyncio.Event

    def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        self.started.set()
        return self.model.stream(call)

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        return await self.model.structure(call, schema)

    async def transcribe(self, call: TranscriptionCall) -> Result:
        return await self.model.transcribe(call)


async def test_un_client_qui_coupe_le_flux_interrompt_le_tour(world: World) -> None:
    links = world.links
    model = SimulatedModel({links.routing: [reply(TO_ANSWER)], links.answer: [Slow(5, reply("Jamais lu."))]})
    answering = Answering(model, asyncio.Event())
    world.app.state.assistant = Assistant(
        links.config(), {ProviderTier.GROQ: answering}, CATALOGUE, REGISTRY, MANUAL
    )
    thread = world.thread()
    payload = json.dumps(body("Une idée ?")).encode()
    received = False

    async def receive() -> Message:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": payload, "more_body": False}
        # Le client part pendant que le modèle écrit la réponse.
        await answering.started.wait()
        return {"type": "http.disconnect"}

    async def send_message(message: Message) -> None:
        pass

    headers = world.sam.entetes() | {"content-type": "application/json"}
    path = f"{THREADS}/{thread}/messages"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "server": ("test", 80),
        "client": ("127.0.0.1", 50000),
        "root_path": "",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()]
        + [(b"host", b"test"), (b"content-length", str(len(payload)).encode())],
    }

    # Le délai ne garde que d'un blocage : l'état du tour prouve la coupure (sans elle, la réponse lente
    # finirait le tour). Sous la charge de la CI, attendre une connexion du pool prend parfois plus de 3 s.
    async with asyncio.timeout(30):
        await world.app(scope, receive, send_message)

    assert world.turns(thread) == [("interrompu", "coupure")]


# ── Le chemin du tour ─────────────────────────────────────────────────────────────────────────────


def path(world: World, turn: UUID) -> list[dict[str, Any]]:
    """Le chemin du tour lu par sa vue (migration 0560), pas par pas."""
    cursor = world.fabrique.admin.execute(
        "select rang, graphe, noeud, duree_ms, premier_mot_ms, chiffres_retires, appels"
        " from public.ia_chemin_du_tour where tour_id = %s order by rang",
        (turn,),
    )
    columns = [column.name for column in cursor.description or ()]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def served_links(step: dict[str, Any]) -> list[str]:
    return [call["maillon_servi"] for call in step["appels"]]


async def test_un_tour_trace_son_chemin_pas_par_pas_avec_les_appels_de_chaque_noeud(world: World) -> None:
    world.answers(reply("Ce soir, un gratin."))
    turn = uuid4()

    events(await send(world.sam, world.thread(), body("Qu'est-ce que je mange ce soir ?", turn)))

    steps = path(world, turn)
    nodes = [(step["graphe"], step["noeud"]) for step in steps]
    assert [step["rang"] for step in steps] == list(range(1, 8))
    # `contexte` et `aiguillage` tournent en même temps : le rang suit l'ordre où ils finissent.
    assert set(nodes[1:3]) == {("fil", "contexte"), ("fil", "aiguillage")}
    assert nodes[:1] + nodes[3:] == [
        ("fil", "ouvrir_tour"),
        ("fil", "brancher"),
        ("repondre", "appeler_modele"),
        ("fil", "repondre"),
        ("fil", "conclure_tour"),
    ]
    by_node = {step["noeud"]: step for step in steps}
    assert served_links(by_node["aiguillage"]) == [world.links.routing]
    assert served_links(by_node["appeler_modele"]) == [world.links.answer]
    assert all(
        step["appels"] == [] for step in steps if step["noeud"] not in {"aiguillage", "appeler_modele"}
    )
    assert [step["noeud"] for step in steps if step["premier_mot_ms"] is not None] == ["repondre"]
    assert by_node["repondre"]["premier_mot_ms"] >= by_node["repondre"]["duree_ms"]


async def test_un_noeud_qui_joue_deux_fois_garde_chacun_son_appel(world: World) -> None:
    world.answers(
        Reply((Text("Je regarde ta journée."), ToolCall("lire_ma_journee", {}))),
        reply("Rien de noté aujourd'hui."),
        routing=WITH_TOOLS,
    )
    turn = uuid4()

    events(await send(world.sam, world.thread(), body("Qu'est-ce que je mange ce midi ?", turn)))

    branch = [step for step in path(world, turn) if step["graphe"] == "repondre"]
    assert [step["noeud"] for step in branch] == ["appeler_modele", "executer_outils", "appeler_modele"]
    assert [served_links(step) for step in branch] == [[world.links.answer], [], [world.links.answer]]


async def test_un_chiffre_sans_source_retire_se_compte_au_pas_qui_l_a_retire(world: World) -> None:
    world.answers(reply("Il te reste 42 portions de gratin."), reply("Il te reste du gratin."))
    turn = uuid4()

    events(await send(world.sam, world.thread(), body("Il me reste quoi ?", turn)))

    calls = [step for step in path(world, turn) if step["noeud"] == "appeler_modele"]
    assert [step["chiffres_retires"] for step in calls] == [1, 0]
    assert [call["motif"] for step in calls for call in step["appels"]] == [None, "chiffre_retire"]


async def test_un_tour_rejoue_n_ecrit_aucun_pas_de_plus(world: World) -> None:
    world.answers(reply("Un gratin."))
    thread, turn = world.thread(), uuid4()
    events(await send(world.sam, thread, body("Une idée ?", turn)))
    written = path(world, turn)

    replay = await send(world.sam, thread, body("Une idée ?", turn))

    assert replay.status_code == 200
    assert path(world, turn) == written


async def test_reessayer_un_tour_coupe_continue_son_chemin(world: World) -> None:
    world.serve({world.links.routing: [reply(TO_ANSWER)]})
    thread, turn = world.thread(), uuid4()
    assert events(await send(world.sam, thread, body("Une idée ?", turn)))[-1] == (
        "erreur",
        {"issue": "panne"},
    )
    cut = path(world, turn)
    world.answers(reply("Un gratin."))

    events(await send(world.sam, thread, body("Une idée ?", turn)))

    steps = path(world, turn)
    assert steps[: len(cut)] == cut
    assert [step["rang"] for step in steps] == list(range(1, len(steps) + 1))
    assert [step["noeud"] for step in steps].count("ouvrir_tour") == 2
    assert steps[-1]["noeud"] == "conclure_tour"


async def test_une_trace_en_panne_ne_coupe_pas_le_tour_et_n_est_plus_tentee(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    attempts: list[trace.Step] = []

    async def broken(base: Base, turn_id: UUID, step: trace.Step) -> None:
        attempts.append(step)
        raise psycopg.OperationalError("la base ne répond plus")

    monkeypatch.setattr(trace, "record_step", broken)
    world.answers(reply("Un gratin."))
    thread, turn = world.thread(), uuid4()

    stream = events(await send(world.sam, thread, body("Une idée ?", turn)))

    assert [name for name, _ in stream] == ["fil", "etat", "texte", "fin"]
    assert world.turns(thread) == [("fini", "repondu")]
    assert len(attempts) == 1
    assert "Le chemin du tour n'est plus tracé : OperationalError" in caplog.text
    assert path(world, turn) == []
