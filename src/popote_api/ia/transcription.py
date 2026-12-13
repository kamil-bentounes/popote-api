"""La dictée (plan socle 0.6, J1) : un WAV lu en mémoire, jamais écrit, et sa durée.

Le client enregistre en PCM 16 bits mono, de 8 à 48 kHz : le format que Whisper et Gemini lisent tous deux
sans conversion. La durée se calcule des octets du son réellement reçus, pas de la taille annoncée : un
en-tête de flux (taille `0xFFFFFFFF`) ou menteur ne fait ni passer un son trop long ni refuser un son court.
"""

import struct
from dataclasses import dataclass, field
from typing import Final

WAV_MIME_TYPE: Final = "audio/wav"
_PCM: Final = 1
_BITS: Final = 16
_SAMPLE_BYTES: Final = _BITS // 8
_RATES: Final = range(8_000, 48_001)
_FORMAT_BYTES: Final = 16
_CHUNK_HEADER: Final = struct.Struct("<4sI")


class UnreadableAudioError(ValueError):
    """Pas un WAV PCM 16 bits mono de 8 à 48 kHz, ou sans son."""


class AudioTooLongError(ValueError):
    """Plus long que la dictée ne le permet."""


@dataclass(frozen=True)
class Dictation:
    audio: bytes = field(repr=False)
    seconds: float
    mime_type: str = WAV_MIME_TYPE


def read_dictation(body: bytes, max_seconds: float) -> Dictation:
    """Le son tel qu'il partira au modèle, et sa durée ; lève si ce n'est pas un WAV attendu ou s'il dure plus
    de `max_seconds`."""
    if len(body) < 12 or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise UnreadableAudioError
    rate = None
    offset = 12
    while offset + _CHUNK_HEADER.size <= len(body):
        name, declared = _CHUNK_HEADER.unpack_from(body, offset)
        start = offset + _CHUNK_HEADER.size
        if name == b"fmt ":
            rate = _sample_rate(body[start : start + declared])
        elif name == b"data":
            if rate is None:
                raise UnreadableAudioError
            received = min(declared, len(body) - start)
            samples = received // _SAMPLE_BYTES
            if samples == 0:
                raise UnreadableAudioError
            seconds = samples / rate
            if seconds > max_seconds:
                raise AudioTooLongError
            return Dictation(body, seconds)
        # Un bloc de taille impaire est suivi d'un octet de bourrage.
        offset = start + declared + declared % 2
    raise UnreadableAudioError


def _sample_rate(chunk: bytes) -> int:
    if len(chunk) < _FORMAT_BYTES:
        raise UnreadableAudioError
    audio_format, channels, rate, byte_rate, block_align, bits = struct.unpack_from("<HHIIHH", chunk)
    if (
        audio_format != _PCM
        or channels != 1
        or bits != _BITS
        or rate not in _RATES
        or block_align != _SAMPLE_BYTES
        or byte_rate != rate * _SAMPLE_BYTES
    ):
        raise UnreadableAudioError
    return int(rate)
