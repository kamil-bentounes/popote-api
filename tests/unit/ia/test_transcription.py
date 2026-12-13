"""La dictée (plan socle 0.6, J1) : le WAV lu en mémoire et sa durée.

La tâche `transcrire` du routeur est dans `test_routeur.py` ; la route, son débit et l'absence de toute trace
du son dans `tests/integration/ia/test_transcription_route.py`.
"""

import struct

import pytest
from _wav import chunk, fmt, wav

from popote_api.ia.adaptateurs.base import TranscriptionCall
from popote_api.ia.transcription import (
    WAV_MIME_TYPE,
    AudioTooLongError,
    UnreadableAudioError,
    read_dictation,
)

MAX_SECONDS = 60


# --- le WAV ------------------------------------------------------------------------------------------------


def test_la_duree_se_lit_de_l_en_tete_et_des_octets_du_son() -> None:
    dictation = read_dictation(wav(2.5), MAX_SECONDS)

    assert dictation.seconds == 2.5
    assert dictation.mime_type == WAV_MIME_TYPE


def test_60_s_passent_et_61_s_sont_refusees_sans_rien_lire_d_autre() -> None:
    assert read_dictation(wav(60, rate=8_000), MAX_SECONDS).seconds == 60

    with pytest.raises(AudioTooLongError):
        read_dictation(wav(61, rate=8_000), MAX_SECONDS)


def test_un_bloc_inconnu_de_taille_impaire_est_saute() -> None:
    dictation = read_dictation(wav(1, before_data=chunk(b"LIST", b"INFOx")), MAX_SECONDS)

    assert dictation.seconds == 1


def test_une_taille_de_son_annoncee_plus_grande_que_le_corps_ne_compte_que_les_octets_recus() -> None:
    samples = b"\x01\x00" * 8_000
    body = b"WAVE" + fmt() + chunk(b"data", samples, declared=0xFFFF_FFFF)

    assert read_dictation(b"RIFF" + struct.pack("<I", 0xFFFF_FFFF) + body, MAX_SECONDS).seconds == 0.5


@pytest.mark.parametrize(
    "audio",
    [
        pytest.param(b"", id="vide"),
        pytest.param(b"ID3\x04" + b"\0" * 64, id="mp3"),
        pytest.param(b"RIFF\0\0\0\0AVI " + b"\0" * 64, id="pas-un-wav"),
        pytest.param(wav(1, channels=2), id="stereo"),
        pytest.param(wav(1, bits=8), id="8-bits"),
        pytest.param(wav(1, audio_format=3), id="flottant"),
        pytest.param(wav(1, rate=7_999), id="trop-grave"),
        pytest.param(wav(1, rate=48_001), id="trop-aigu"),
        pytest.param(wav(0), id="sans-son"),
        pytest.param(
            b"RIFF\x24\0\0\0WAVE" + chunk(b"data", b"\x01\x00" * 100) + fmt(), id="son-avant-format"
        ),
        pytest.param(b"RIFF\x0c\0\0\0WAVE" + fmt(), id="sans-bloc-de-son"),
        pytest.param(wav(1)[:30], id="format-coupe"),
        pytest.param(b"RIFF\x10\0\0\0WAVEfmt \x10", id="en-tete-de-bloc-coupe"),
        pytest.param(
            b"RIFF\x24\0\0\0WAVE"
            + chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 16_000, 16_000, 2, 16))
            + chunk(b"data", b"\x01\x00" * 100),
            id="debit-incoherent",
        ),
    ],
)
def test_un_son_qui_n_est_pas_un_wav_pcm_16_bits_mono_est_illisible(audio: bytes) -> None:
    with pytest.raises(UnreadableAudioError):
        read_dictation(audio, MAX_SECONDS)


def test_le_son_n_apparait_jamais_dans_la_representation_d_une_dictee_ni_d_un_appel() -> None:
    audio = wav(0.01)

    dictation = read_dictation(audio, MAX_SECONDS)
    call = TranscriptionCall("groq/whisper-large-v3", audio, WAV_MIME_TYPE, timeout_seconds=5)

    for shown in (repr(dictation), repr(call)):
        assert audio.hex() not in shown
        assert repr(audio) not in shown
