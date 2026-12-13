"""La voix de Popote (plan socle 0.6, J2) : une réponse écrite, dite phrase par phrase, en flux SSE.

Le flux joue contre une voix simulée et un plafond en mémoire ; les reprises et les coupures du routeur ont
leurs tests à elles (`test_routeur.py`), la route et la base les leurs (`test_voix_route.py`).
"""

import asyncio
import base64
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from starlette.requests import ClientDisconnect
from starlette.types import Message

from popote_api.ia import voix
from popote_api.ia.adaptateurs.base import AudioChunk, Result, SpeechCutError, TransientError, Usage
from popote_api.ia.parlable import SHOWN_INSTEAD
from popote_api.ia.routeur import Outcome, Served, Unavailable, UnavailableReason
from popote_api.ia.segments import Segment
from popote_api.ia.trace import Mode

NOMS = ("Léa", "Sam")
ENTENDU = Result("voix", (), Usage())


def segments(*textes: str) -> list[Segment]:
    return [{"t": "txt", "v": texte} for texte in textes]


@dataclass
class Voix:
    """Dit chaque phrase en deux morceaux ; `pannes` rend, phrase par phrase, ce qui arrive à la place."""

    pannes: dict[int, Exception | Outcome[Result]] = field(default_factory=dict)
    dites: list[str] = field(default_factory=list)
    echeances: list[float] = field(default_factory=list)
    lent: float = 0.0

    async def __call__(
        self, sentence: str, seconds: float, on_audio: Callable[[AudioChunk], None]
    ) -> Outcome[Result]:
        rang = len(self.dites)
        self.dites.append(sentence)
        self.echeances.append(seconds)
        await asyncio.sleep(self.lent)
        panne = self.pannes.get(rang)
        if isinstance(panne, Exception):
            raise panne
        if panne is not None:
            return panne
        moitie = len(sentence) // 2
        on_audio(AudioChunk(sentence[:moitie].encode()))
        on_audio(AudioChunk(sentence[moitie:].encode()))
        return Served(ENTENDU, "voix", Mode.NORMAL, 1)


@dataclass
class Plafond:
    restantes: int = 8
    demandes: int = 0

    async def __call__(self) -> bool:
        self.demandes += 1
        if self.restantes == 0:
            return False
        self.restantes -= 1
        return True


def parole(
    *phrases: str, voix_de_popote: voix.SentenceVoice | None, plafond: Plafond | None = None
) -> voix.Speech:
    return voix.Speech(
        sentences=phrases,
        member_names=NOMS,
        voice=voix_de_popote,
        sentence_seconds=1.0,
        count_spoken_answer=plafond or Plafond(),
    )


def evenements(corps: bytes) -> list[tuple[str, dict[str, Any]]]:
    lus = []
    for bloc in corps.decode().split("\n\n"):
        if bloc:
            nom, donnees = bloc.split("\n")
            lus.append((nom.removeprefix("event: "), json.loads(donnees.removeprefix("data: "))))
    return lus


async def ecoute(speech: voix.Speech) -> list[tuple[str, dict[str, Any]]]:
    envoyes: list[Message] = []

    async def send(message: Message) -> None:
        envoyes.append(message)

    async def receive() -> Message:
        raise AssertionError

    await voix.VoiceStream(speech)({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert envoyes[0]["type"] == "http.response.start"
    return evenements(b"".join(message.get("body", b"") for message in envoyes[1:]))


def son(lus: list[tuple[str, dict[str, Any]]]) -> dict[int, bytes]:
    par_phrase: dict[int, bytes] = {}
    for nom, donnees in lus:
        if nom == "son":
            rang = donnees["sentence"]
            par_phrase[rang] = par_phrase.get(rang, b"") + base64.b64decode(donnees["pcm"])
    return par_phrase


# --- les phrases parlables ------------------------------------------------------------------------------


def test_les_phrases_suivent_les_segments_et_un_montant_ne_se_dit_jamais() -> None:
    reponse = [
        {"t": "txt", "v": "Ce soir, des pâtes. Les courses ont "},
        {"t": "gras", "v": "coûté 42,50 €"},
        {"t": "txt", "v": ".\nBon appétit !"},
    ]

    assert voix.speakable_sentences(reponse) == ("Ce soir, des pâtes.", SHOWN_INSTEAD, "Bon appétit !")


def test_une_reponse_sans_texte_n_a_aucune_phrase() -> None:
    assert voix.speakable_sentences(segments("  ", "\n")) == ()


# --- le flux ----------------------------------------------------------------------------------------------


async def test_chaque_phrase_est_dite_dans_l_ordre_et_la_voix_de_popote_finit_la_reponse() -> None:
    voix_de_popote = Voix()
    plafond = Plafond()

    lus = await ecoute(
        parole("Ce soir, des pâtes.", "Bon appétit !", voix_de_popote=voix_de_popote, plafond=plafond)
    )

    assert lus[0] == ("phrases", {"sentences": ["Ce soir, des pâtes.", "Bon appétit !"]})
    assert son(lus) == {0: "Ce soir, des pâtes.".encode(), 1: "Bon appétit !".encode()}
    assert [nom for nom, _ in lus] == ["phrases", "son", "son", "son", "son", "fin"]
    assert lus[-1] == ("fin", {"device_from": None, "reason": None})
    assert plafond.demandes == 1


async def test_aucun_montant_n_est_envoye_a_la_synthese() -> None:
    voix_de_popote = Voix()
    phrases = voix.speakable_sentences(
        segments("Tu as dépensé 42,50 € cette semaine. ", "Ce soir, des pâtes.")
    )

    await ecoute(parole(*phrases, voix_de_popote=voix_de_popote))

    assert voix_de_popote.dites == [SHOWN_INSTEAD, "Ce soir, des pâtes."]


async def test_le_premier_son_part_avant_la_fin_de_la_synthese() -> None:
    libere = asyncio.Event()
    premier_son = asyncio.Event()
    corps: list[bytes] = []

    async def voix_lente(
        sentence: str, seconds: float, on_audio: Callable[[AudioChunk], None]
    ) -> Outcome[Result]:
        on_audio(AudioChunk(b"Ce soir"))
        await libere.wait()
        on_audio(AudioChunk(b", des pates."))
        return Served(ENTENDU, "voix", Mode.NORMAL, 1)

    async def send(message: Message) -> None:
        corps.append(message.get("body", b""))
        if b"event: son" in corps[-1]:
            premier_son.set()

    async def receive() -> Message:
        raise AssertionError

    flux = voix.VoiceStream(parole("Ce soir, des pâtes." * 15, voix_de_popote=voix_lente))
    reponse = asyncio.create_task(flux({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    async with asyncio.timeout(1):
        await premier_son.wait()

    assert not reponse.done()
    libere.set()
    await reponse
    assert evenements(b"".join(corps))[-1] == ("fin", {"device_from": None, "reason": None})


async def test_un_client_parti_arrete_la_voix() -> None:
    arretee = asyncio.Event()

    async def voix_sans_fin(
        sentence: str, seconds: float, on_audio: Callable[[AudioChunk], None]
    ) -> Outcome[Result]:
        on_audio(AudioChunk(b"Ce soir"))
        try:
            await asyncio.sleep(3_600)
        finally:
            arretee.set()
        raise AssertionError

    async def send(message: Message) -> None:
        if b"event: son" in message.get("body", b""):
            raise OSError("le client est parti")

    async def receive() -> Message:
        raise AssertionError

    flux = voix.VoiceStream(parole("Ce soir, des pâtes.", voix_de_popote=voix_sans_fin))
    depart = time.monotonic()
    with pytest.raises(ClientDisconnect):
        await flux({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)

    assert arretee.is_set()
    # Arrêtée par le départ du client, pas par la fin du temps de la voix.
    assert time.monotonic() - depart < voix.VOICE_SECONDS / 4


# --- le relais par la voix de l'appareil ---------------------------------------------------------------


async def test_au_plafond_du_jour_l_appareil_lit_toute_la_reponse_sans_appel() -> None:
    voix_de_popote = Voix()

    lus = await ecoute(
        parole("Ce soir, des pâtes.", voix_de_popote=voix_de_popote, plafond=Plafond(restantes=0))
    )

    assert lus[-1] == ("fin", {"device_from": 0, "reason": "plafond"})
    assert voix_de_popote.dites == []


async def test_sans_assistant_l_appareil_lit_la_reponse_sans_rien_compter() -> None:
    plafond = Plafond()

    lus = await ecoute(parole("Ce soir, des pâtes.", voix_de_popote=None, plafond=plafond))

    assert lus == [
        ("phrases", {"sentences": ["Ce soir, des pâtes."]}),
        ("fin", {"device_from": 0, "reason": "indisponible"}),
    ]
    assert plafond.demandes == 0


async def test_une_reponse_sans_phrase_ne_compte_rien() -> None:
    plafond = Plafond()

    lus = await ecoute(parole(voix_de_popote=Voix(), plafond=plafond))

    assert lus == [("phrases", {"sentences": []}), ("fin", {"device_from": None, "reason": None})]
    assert plafond.demandes == 0


async def test_une_phrase_qui_porte_un_prenom_passe_a_l_appareil_sans_partir() -> None:
    voix_de_popote = Voix()

    lus = await ecoute(
        parole(
            "Ce soir, des pâtes.", "Léa aime les poireaux.", "Bon appétit !", voix_de_popote=voix_de_popote
        )
    )

    assert voix_de_popote.dites == ["Ce soir, des pâtes."]
    assert lus[-1] == ("fin", {"device_from": 1, "reason": "donnee_personnelle"})


async def test_une_premiere_phrase_qui_porte_un_prenom_ne_compte_pas_au_plafond() -> None:
    plafond = Plafond()

    lus = await ecoute(parole("Sam, à table !", voix_de_popote=Voix(), plafond=plafond))

    assert lus[-1] == ("fin", {"device_from": 0, "reason": "donnee_personnelle"})
    assert plafond.demandes == 0


@pytest.mark.parametrize(
    ("panne", "raison"),
    [
        (Unavailable("parler", UnavailableReason.OUTAGE, None), "indisponible"),
        (SpeechCutError(), "panne"),
        (TransientError(), "panne"),
    ],
)
async def test_une_synthese_qui_tombe_passe_la_suite_a_l_appareil_sans_erreur(
    panne: Exception | Outcome[Result], raison: str
) -> None:
    lus = await ecoute(parole("Ce soir, des pâtes.", "Bon appétit !", voix_de_popote=Voix(pannes={1: panne})))

    assert son(lus) == {0: "Ce soir, des pâtes.".encode()}
    assert lus[-1] == ("fin", {"device_from": 1, "reason": raison})


async def test_une_panne_imprevue_ne_dit_que_son_type_au_journal(caplog: pytest.LogCaptureFixture) -> None:
    secret = "Léa a 42,50 € sur son compte"

    with caplog.at_level(logging.ERROR):
        lus = await ecoute(
            parole("Ce soir, des pâtes.", voix_de_popote=Voix(pannes={0: RuntimeError(secret)}))
        )

    assert lus[-1] == ("fin", {"device_from": 0, "reason": "panne"})
    assert "RuntimeError" in caplog.text
    assert secret not in caplog.text


async def test_une_phrase_ne_commence_que_si_elle_tient_dans_le_temps_qui_reste(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voix, "VOICE_SECONDS", 1.5)
    voix_de_popote = Voix(lent=0.6)

    lus = await ecoute(parole("Ce soir, des pâtes.", "Bon appétit !", voix_de_popote=voix_de_popote))

    assert voix_de_popote.dites == ["Ce soir, des pâtes."]
    assert 1.4 < voix_de_popote.echeances[0] <= 1.5
    assert lus[-1] == ("fin", {"device_from": 1, "reason": "delai"})


async def test_une_synthese_qui_depasse_le_temps_de_la_voix_est_arretee(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voix, "VOICE_SECONDS", 1.2)

    lus = await ecoute(parole("Ce soir, des pâtes.", voix_de_popote=Voix(lent=3_600)))

    assert lus[-1] == ("fin", {"device_from": 0, "reason": "delai"})
