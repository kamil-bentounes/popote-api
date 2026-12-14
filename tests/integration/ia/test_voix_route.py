"""La voix de Popote (plan socle 0.6, J2) : `POST /api/v1/assistant/voix`.

Contre la base réelle et l'application complète, la tâche `parler` servie par le vrai routeur et un modèle
simulé, sur un maillon à soi, inconnu du catalogue livré. Le modèle simulé rend son texte en guise de son.
Sam, Léa, Eve d'un autre foyer et une personne sans foyer. Données inventées.
"""

import base64
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import yaml
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _dictee import ADMITTED
from _fabrique import Fabrique
from fastapi import FastAPI
from test_sse_base import events, named

from popote_api.ia.adaptateurs.base import Call, SimulatedModel, Step, Text, TransientError, reply
from popote_api.ia.assistant import Assistant
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import CONFIG_PATH, LlmConfig
from popote_api.ia.manuel import load_manual
from popote_api.ia.outils.ecrans import load_catalogue
from popote_api.ia.outils.registre import load_registry
from popote_api.ia.parlable import SHOWN_INSTEAD
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

VOICE = "/api/v1/assistant/voix"
CATALOGUE = load_catalogue()
REGISTRY = load_registry(CATALOGUE)
MANUAL = load_manual(CATALOGUE)
ANSWER = "Ce soir, des pâtes au pesto. Il reste 12,50 € pour la semaine. Bon appétit !"
SPOKEN = ["Ce soir, des pâtes au pesto.", "Bon appétit !"]
ALL_SAID = {"device_from": None, "reason": None}
DEVICE_READS = {"device_from": 0, "reason": "indisponible"}


def voice_config(link: str, *, admitted: bool) -> LlmConfig:
    """Le catalogue livré, la voix servie par le seul maillon du test."""
    data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    data["models"][link.split("/", 1)[1]] = {"capabilities": ["voice"], "status": "ga"}
    data["links"][link] = {"prices": {"input": 0, "cached_input": 0, "output": 0}}
    entry = {"link": link, "voice": "Sulafat"}
    data["chains"]["parler"] = [{**entry, "admission": ADMITTED} if admitted else entry]
    return LlmConfig.model_validate(data)


@dataclass
class World:
    app: FastAPI
    sam: Acteur
    lea: Acteur
    eve: Acteur
    orpheline: Acteur
    household: UUID
    fabrique: Fabrique
    link: str

    def serve(self, *steps: Step, admitted: bool = True) -> SimulatedModel:
        model = SimulatedModel({self.link: list(steps)})
        self.app.state.assistant = Assistant(
            voice_config(self.link, admitted=admitted),
            {ProviderTier.GROQ: model},
            CATALOGUE,
            REGISTRY,
            MANUAL,
        )
        return model

    def finished_turn(self, text: str = ANSWER, *, person: UUID | None = None) -> tuple[UUID, UUID]:
        """Un fil de `person` (Sam par défaut) et un tour fini qui a répondu `text`."""
        admin, thread, turn = self.fabrique.admin, uuid4(), uuid4()
        owner = person or self.sam.id
        admin.execute(
            "insert into public.ia_fil (id, person_id, household_id, cree_le, derniere_activite, expire_a)"
            " values (%s, %s, %s, now(), now(), now() + interval '1 day')",
            (thread, owner, self.household),
        )
        admin.execute(
            "insert into public.ia_tour (fil_id, id, person_id, empreinte, etat, issue, reponse, cree_le,"
            " fini_le) values (%s, %s, %s, %s, 'fini', 'repondu', %s::jsonb, now(), now())",
            (thread, turn, owner, "0" * 64, _response(turn, text)),
        )
        return thread, turn

    def running_turn(self) -> tuple[UUID, UUID]:
        thread, turn = self.finished_turn()
        self.fabrique.admin.execute(
            "update public.ia_tour set etat = 'en_cours', issue = null, reponse = null, fini_le = null"
            " where id = %s",
            (turn,),
        )
        return thread, turn


def _response(turn: UUID, text: str) -> str:
    return json.dumps({"turn_id": str(turn), "segments": [{"t": "txt", "v": text}], "action": None})


@pytest.fixture
def world(
    base: Base,
    monkeypatch: pytest.MonkeyPatch,
    fabrique: Fabrique,
    dictation_link: str,
    settings: object,
) -> Iterator[World]:
    del settings  # l'assistant allumé, aucun palier coupé
    app = application_de_test(base, monkeypatch)
    client = client_de(app)
    household = fabrique.foyer()
    sam, lea = fabrique.personne(household), fabrique.personne(household)
    eve = fabrique.personne(fabrique.foyer())
    for person, name in ((sam, "Sam"), (lea, "Léa")):
        fabrique.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (name, person.id)
        )

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    # Le maillon à soi de la dictée, et le nettoyage de ses états, servent aussi la voix.
    yield World(
        app,
        actor(sam.id),
        actor(lea.id),
        actor(eve.id),
        actor(fabrique.compte()),
        household,
        fabrique,
        dictation_link,
    )


async def speak(actor: Acteur, thread: UUID, turn: UUID) -> httpx.Response:
    return await actor.client.post(
        VOICE, json={"thread_id": str(thread), "turn_id": str(turn)}, headers=actor.entetes()
    )


def spoken(model: SimulatedModel) -> list[tuple[str, str | None]]:
    """Ce que la synthèse a reçu : le texte de chaque phrase, et la voix."""
    sent = []
    for call in model.sent:
        assert isinstance(call, Call)
        [message] = call.messages
        [part] = message.blocks
        assert isinstance(part, Text)
        sent.append((part.text, call.voice))
    return sent


def end(stream: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    [fin] = named(stream, "fin")
    assert stream[-1] == ("fin", fin)
    return fin


# --- la voix ------------------------------------------------------------------------------------------------


async def test_sam_entend_sa_reponse_sans_aucun_montant(world: World) -> None:
    model = world.serve(reply("son-0"), reply("son-1"), reply("son-2"))
    thread, turn = world.finished_turn()

    response = await speak(world.sam, thread, turn)

    stream = events(response)
    assert response.headers["cache-control"] == "no-store, no-transform"
    assert named(stream, "phrases") == [{"sentences": [SPOKEN[0], SHOWN_INSTEAD, SPOKEN[1]]}]
    assert spoken(model) == [(SPOKEN[0], "Sulafat"), (SHOWN_INSTEAD, "Sulafat"), (SPOKEN[1], "Sulafat")]
    heard: dict[int, bytes] = {}
    for data in named(stream, "son"):
        heard[data["sentence"]] = heard.get(data["sentence"], b"") + base64.b64decode(data["pcm"])
    assert heard == {0: b"son-0", 1: b"son-1", 2: b"son-2"}
    assert end(stream) == ALL_SAID
    assert all("12" not in text for text, _ in spoken(model))


async def test_lea_entend_les_siennes(world: World) -> None:
    world.serve(reply("son"), reply("son"), reply("son"))
    thread, turn = world.finished_turn(person=world.lea.id)

    assert end(events(await speak(world.lea, thread, turn))) == ALL_SAID


async def test_un_prenom_reste_a_l_appareil(world: World) -> None:
    model = world.serve(reply("son"))
    thread, turn = world.finished_turn("Ce soir, des pâtes. Léa a fini le pesto.")

    stream = events(await speak(world.sam, thread, turn))

    assert end(stream) == {"device_from": 1, "reason": "donnee_personnelle"}
    assert spoken(model) == [("Ce soir, des pâtes.", "Sulafat")]


async def test_la_neuvieme_reponse_du_jour_est_lue_par_l_appareil(world: World) -> None:
    model = world.serve(*(reply("son") for _ in range(8)))
    thread, turn = world.finished_turn("Bon appétit !")

    for _ in range(8):
        assert end(events(await speak(world.sam, thread, turn))) == ALL_SAID
    ninth = events(await speak(world.lea, *world.finished_turn("Bon appétit !", person=world.lea.id)))

    assert end(ninth) == {"device_from": 0, "reason": "plafond"}
    assert len(spoken(model)) == 8


async def test_une_panne_de_la_synthese_rend_la_main_a_l_appareil(world: World) -> None:
    world.serve(TransientError(), TransientError(), TransientError())
    thread, turn = world.finished_turn()

    response = await speak(world.sam, thread, turn)

    assert response.status_code == 200
    assert end(events(response)) == DEVICE_READS


async def test_sans_voix_admise_l_appareil_lit_sans_compter_au_plafond(world: World) -> None:
    model = world.serve(admitted=False)
    thread, turn = world.finished_turn()

    for _ in range(2):
        assert end(events(await speak(world.sam, thread, turn))) == DEVICE_READS

    assert model.sent == []
    assert world.fabrique.admin.execute(
        "select count(*) from public.ia_voix_du_jour where household_id = %s", (world.household,)
    ).fetchone() == (0,)


async def test_l_assistant_en_pause_laisse_lire_l_appareil(world: World) -> None:
    world.app.state.assistant = None
    thread, turn = world.finished_turn()

    stream = events(await speak(world.sam, thread, turn))

    assert named(stream, "phrases") == [{"sentences": [SPOKEN[0], SHOWN_INSTEAD, SPOKEN[1]]}]
    assert end(stream) == DEVICE_READS


# --- ce qui n'est pas à soi ---------------------------------------------------------------------------------


async def test_le_fil_d_un_autre_est_introuvable(world: World) -> None:
    model = world.serve(reply("son"))
    thread, turn = world.finished_turn()

    for actor in (world.lea, world.eve):
        response = await speak(actor, thread, turn)
        assert (response.status_code, response.json()["code"]) == (404, "fil_introuvable")
    assert model.sent == []


async def test_sans_foyer_pas_de_voix(world: World) -> None:
    thread, turn = world.finished_turn()

    response = await speak(world.orpheline, thread, turn)

    assert (response.status_code, response.json()["code"]) == (403, "aucun_foyer")


async def test_un_tour_inconnu_ou_en_cours_n_a_rien_a_dire(world: World) -> None:
    model = world.serve(reply("son"))
    thread, _ = world.finished_turn()
    running_thread, running = world.running_turn()

    for pair in ((thread, uuid4()), (running_thread, running)):
        response = await speak(world.sam, *pair)
        assert (response.status_code, response.json()["code"]) == (404, "tour_introuvable")
    assert model.sent == []


async def test_un_fil_echu_est_introuvable(world: World) -> None:
    thread, turn = world.finished_turn()
    world.fabrique.admin.execute(
        "update public.ia_fil set expire_a = now() - interval '1 second' where id = %s", (thread,)
    )

    response = await speak(world.sam, thread, turn)

    assert (response.status_code, response.json()["code"]) == (404, "fil_introuvable")


async def test_la_neuvieme_voix_de_la_minute_est_refusee(world: World) -> None:
    world.serve(*(reply("son") for _ in range(8)))
    thread, turn = world.finished_turn("Bon appétit !")

    for _ in range(8):
        assert (await speak(world.sam, thread, turn)).status_code == 200
    refused = await speak(world.sam, thread, turn)

    assert (refused.status_code, refused.json()["code"]) == (429, "trop_de_requetes")
    assert refused.headers["ratelimit-policy"] == '"voices";q=8;w=60'
