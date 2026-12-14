"""La dictée (plan socle 0.6, J1) : `POST /api/v1/assistant/transcriptions`.

Contre la base réelle et l'application complète, la tâche `transcrire` servie par le vrai routeur et un modèle
simulé, sur un maillon à soi, inconnu du catalogue livré. Données inventées.
"""

import logging
import os
import sys
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _dictee import (
    CATALOGUE,
    MANUAL,
    REGISTRY,
    dictate,
    dictation_assistant,
    dictation_config,
    transcriptions,
)
from _fabrique import Fabrique, Personne
from _ia import closed
from _wav import wav, wav_of
from fastapi import FastAPI

from popote_api.ia.adaptateurs.base import SimulatedModel, Step, TransientError, reply
from popote_api.ia.assistant import Assistant
from popote_api.ia.config import ProviderTier
from popote_api.ia.vocabulaire import MAX_WORDS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

# Un son qu'aucune trace ne doit porter : ni fichier, ni journal, ni corps d'erreur.
MARKER = b"SON-SECRET-" + uuid4().hex.encode()

_written: list[str] | None = None


def _watch_writes(event: str, args: tuple[Any, ...]) -> None:
    if _written is None or event != "open":
        return
    path, mode, flags = args
    writes = (isinstance(mode, str) and any(letter in mode for letter in "wax+")) or (
        isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)
    )
    if writes and "__pycache__" not in str(path):
        _written.append(str(path))


sys.addaudithook(_watch_writes)


@dataclass
class World:
    app: FastAPI
    sam: Acteur
    lea: Acteur
    household: UUID
    fabrique: Fabrique
    link: str
    popote: str

    def serve(self, *steps: Step) -> SimulatedModel:
        self.app.state.assistant, model = dictation_assistant(self.link, *steps)
        return model

    def close(self) -> SimulatedModel:
        """Aucun maillon de la transcription n'est admis : Popote ne sait pas encore écouter."""
        model = SimulatedModel({})
        config = closed(dictation_config(self.link), "transcrire")
        self.app.state.assistant = Assistant(config, {ProviderTier.GROQ: model}, CATALOGUE, REGISTRY, MANUAL)
        return model

    def link_state(self, link: str, state: str, interval: str) -> None:
        self.fabrique.admin.execute(
            "insert into public.ia_maillon_etat (maillon, etat, jusqu_a, motif, depuis)"
            " values (%s, %s, public.maintenant() + %s::interval, 'essai', public.maintenant())",
            (link, state, interval),
        )

    def aliment(self, label: str, notes: int = 0, *, eater: Personne | None = None) -> None:
        """Un aliment du foyer de `eater` (Sam par défaut), noté `notes` fois à un même dîner."""
        admin = self.fabrique.admin
        household, person = (eater.foyer_id, eater.id) if eater else (self.household, self.sam.id)
        row = admin.execute(
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, %s, 95, 12, 'pot', 125) returning id",
            (household, label),
        ).fetchone()
        assert row is not None
        admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
            " values (%s, %s, '2026-11-16', 'diner', 'prevu') on conflict do nothing",
            (household, person),
        )
        admin.execute(
            "insert into public.meal_extra (household_id, meal_slot_id, aliment_id, label, grams, kcal,"
            " protein_g, fiber_g, carb_g, fat_g)"
            " select %s, s.id, %s, %s, 125, 119, 15, 0, 5, 0 from public.meal_slot s, generate_series(1, %s)"
            " where s.user_profile_id = %s and s.day = '2026-11-16' and s.meal = 'diner'",
            (household, row[0], label, notes, person),
        )


@pytest.fixture
def world(
    base: Base,
    monkeypatch: pytest.MonkeyPatch,
    fabrique: Fabrique,
    dictation_link: str,
    popote_available: str,
) -> World:
    app = application_de_test(base, monkeypatch)
    client = client_de(app)
    household = fabrique.foyer()
    sam, lea = fabrique.personne(household), fabrique.personne(household)
    for person, name in ((sam, "Sam"), (lea, "Léa")):
        fabrique.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (name, person.id)
        )

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return World(app, actor(sam.id), actor(lea.id), household, fabrique, dictation_link, popote_available)


# --- le texte -----------------------------------------------------------------------------------------------


async def test_la_dictee_rend_le_texte_et_la_duree(world: World) -> None:
    model = world.serve(reply("  deux skyrs et un café  "))

    response = await dictate(world.sam, wav(2.5))

    assert response.status_code == 200
    assert response.json() == {"text": "deux skyrs et un café", "usage": {"audio_seconds": 2.5}}
    [call] = transcriptions(model)
    assert (call.link, call.mime_type, call.audio) == (world.link, "audio/wav", wav(2.5))


async def test_le_vocabulaire_est_celui_du_foyer_le_plus_note_d_abord_sans_prenom(world: World) -> None:
    world.aliment("Tempeh", notes=1)
    world.aliment("Skyr", notes=3)
    world.aliment("Gâteau de Léa", notes=5)
    world.aliment("Avoine")
    world.aliment("Seitan", notes=9, eater=world.fabrique.personne(world.fabrique.foyer()))
    model = world.serve(reply("du skyr"))

    assert (await dictate(world.sam, wav(1))).status_code == 200

    [call] = transcriptions(model)
    assert call.vocabulary == ("Skyr", "Tempeh", "Avoine")


async def test_le_vocabulaire_tient_en_cent_mots(world: World) -> None:
    for number in range(MAX_WORDS + 5):
        world.aliment(f"aliment {number:03}")
    model = world.serve(reply("du skyr"))

    assert (await dictate(world.sam, wav(1))).status_code == 200

    [call] = transcriptions(model)
    assert len(call.vocabulary) == MAX_WORDS


async def test_le_rejeu_de_la_meme_cle_ne_rappelle_pas_le_modele(world: World) -> None:
    model = world.serve(reply("du skyr"))
    key = str(uuid4())

    first = await dictate(world.sam, wav(1), key=key)
    again = await dictate(world.sam, wav(1), key=key)

    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json() == first.json()
    assert len(transcriptions(model)) == 1


# --- les refus du son ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "code"),
    [
        pytest.param(wav(61, rate=8_000), "audio_trop_long", id="61-s"),
        pytest.param(b"RIFF" + b"\0" * (1024 * 1024), "corps_trop_gros", id="plus-de-1-mio"),
    ],
)
async def test_un_son_trop_long_ou_trop_gros_est_refuse_sans_appel(
    world: World, body: bytes, code: str
) -> None:
    model = world.serve()

    response = await dictate(world.sam, body)

    assert (response.status_code, response.json()["code"]) == (413, code)
    assert model.sent == []


async def test_un_son_illisible_est_refuse_sans_appel(world: World) -> None:
    model = world.serve()

    response = await dictate(world.sam, b"RIFF\0\0\0\0WAVEpas un format" + MARKER)

    assert (response.status_code, response.json()["code"]) == (422, "audio_illisible")
    assert MARKER.decode() not in response.text
    assert model.sent == []


async def test_un_corps_json_est_refuse(world: World) -> None:
    model = world.serve()

    response = await dictate(world.sam, b'{"text": "du skyr"}', content_type="application/json")

    assert (response.status_code, response.json()["code"]) == (415, "type_non_supporte")
    assert model.sent == []


async def test_la_neuvieme_dictee_de_la_minute_est_refusee(world: World) -> None:
    world.serve(*(reply("du skyr") for _ in range(9)))

    for _ in range(8):
        assert (await dictate(world.sam, wav(1))).status_code == 200
    refused = await dictate(world.sam, wav(1))

    assert (refused.status_code, refused.json()["code"]) == (429, "trop_de_requetes")
    assert refused.headers["ratelimit-policy"] == '"dictations";q=8;w=60'
    assert (await dictate(world.lea, wav(1))).status_code == 200


# --- Popote et les modèles indisponibles --------------------------------------------------------------------


async def test_popote_au_repos_n_ecoute_pas(world: World) -> None:
    model = world.serve()
    world.link_state(world.popote, "repos", "1 hour")

    response = await dictate(world.sam, wav(1))

    assert (response.status_code, response.json()["code"]) == (409, "popote_au_repos")
    assert response.json()["back_at"] is not None
    assert model.sent == []


async def test_l_assistant_sans_modele_est_indisponible(world: World) -> None:
    world.app.state.assistant = None

    response = await dictate(world.sam, wav(1))

    assert (response.status_code, response.json()["code"]) == (503, "assistant_indisponible")


async def test_le_modele_de_transcription_a_sa_limite_dit_quand_revenir(world: World) -> None:
    model = world.serve()
    world.link_state(world.link, "epuise", "10 minutes")

    response = await dictate(world.sam, wav(1))

    assert (response.status_code, response.json()["code"]) == (429, "limite_assistant")
    assert 1 <= int(response.headers["retry-after"]) <= 600
    assert response.json()["back_at"] is not None
    assert model.sent == []


async def test_aucun_modele_ne_repond_la_dictee_est_indisponible(world: World) -> None:
    world.serve(TransientError(), TransientError())

    response = await dictate(world.sam, wav(1))

    assert (response.status_code, response.json()["code"]) == (503, "dictee_indisponible")
    assert response.json()["detail"] == "Écris-moi, je ne t'entends pas pour le moment."


async def test_sans_maillon_admis_la_dictee_n_est_pas_encore_possible(world: World) -> None:
    model = world.close()

    response = await dictate(world.sam, wav(1))

    assert (response.status_code, response.json()["code"]) == (503, "pas_encore_possible")
    assert response.json()["detail"] == "Popote ne sait pas encore faire ça."
    assert model.sent == []


# --- aucune trace du son ------------------------------------------------------------------------------------


async def test_le_son_n_est_ecrit_nulle_part(world: World, caplog: pytest.LogCaptureFixture) -> None:
    global _written
    caplog.set_level(logging.DEBUG)
    sound = wav_of(MARKER * 64)
    world.serve(reply("du skyr"), TransientError(), TransientError())

    _written = []
    try:
        responses = [await dictate(world.sam, sound), await dictate(world.sam, sound)]
    finally:
        written, _written = _written, None

    assert [response.status_code for response in responses] == [200, 503]
    assert written == []
    assert MARKER.decode() not in caplog.text
    assert all(MARKER.decode() not in response.text for response in responses)
    assert not world.fabrique.admin.execute(
        "select 1 from public.idempotency_key where position(%s in body) > 0", (MARKER,)
    ).fetchall()
