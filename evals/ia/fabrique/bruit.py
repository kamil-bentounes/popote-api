"""Le bruit de cuisine des clips de `dictee` (plan des évaluations, § 2 et I15d) : une hotte, de l'eau qui
coule, des couverts et des casseroles, mélangés à la voix à 20, 10 et 5 dB de rapport signal sur bruit.

Les trois bruits sont générés, d'une graine, par filtrage de bruit rose : aucun enregistrement à citer, et
le rapport le dit (`ATTRIBUTIONS.md`). La bibliothèque standard suffit : un clip dure quelques secondes.

Le rapport signal sur bruit est celui des puissances moyennes : la voix sur sa durée, silences compris, le
bruit sur tout le clip. Le bruit commence avant la voix et finit après, comme quand on lance la dictée.
"""

import io
import math
import random
import wave
from array import array
from collections.abc import Callable, Sequence
from typing import Final

NOISES: Final = ("hotte", "eau", "couverts")
SNR_LEVELS: Final = (20, 10, 5)
LEAD_SECONDS: Final = 0.5
# La voix à -26 dBFS : de la marge pour les crêtes du bruit le plus fort, sans écrêter.
SPEECH_RMS: Final = 10 ** (-26 / 20)
_PEAK: Final = 0.98
_FULL_SCALE: Final = 32767
_SAMPLE_BYTES: Final = 2


def read_wav(content: bytes) -> tuple[int, list[float]]:
    """La fréquence et les échantillons, de -1 à 1, d'un WAV PCM 16 bits mono."""
    with wave.open(io.BytesIO(content)) as sound:
        if sound.getnchannels() != 1 or sound.getsampwidth() != _SAMPLE_BYTES:
            raise ValueError("un WAV PCM 16 bits mono")
        samples = array("h", sound.readframes(sound.getnframes()))
        return sound.getframerate(), [sample / _FULL_SCALE for sample in samples]


def wav_bytes(rate: int, samples: Sequence[int]) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(_SAMPLE_BYTES)
        sound.setframerate(rate)
        sound.writeframes(array("h", samples).tobytes())
    return buffer.getvalue()


def power(samples: Sequence[float]) -> float:
    return math.fsum(sample * sample for sample in samples) / len(samples)


def mix(speech: Sequence[float], noise: Sequence[float], snr_db: float, lead: int) -> list[int]:
    """La voix posée à `lead` échantillons dans le bruit, à `snr_db` au-dessus de lui, en PCM 16 bits.

    Un seul gain final, tiré de la crête que la somme pourrait atteindre, évite l'écrêtage sans toucher au
    rapport."""
    if not speech or len(noise) < lead + len(speech):
        raise ValueError("le bruit doit couvrir la voix posée à son départ")
    speech_power, noise_power = power(speech), power(noise)
    if speech_power == 0 or noise_power == 0:
        raise ValueError("une voix ou un bruit muet")
    speech_gain = SPEECH_RMS / math.sqrt(speech_power)
    noise_gain = SPEECH_RMS / 10 ** (snr_db / 20) / math.sqrt(noise_power)
    voice = [0.0] * lead + [sample * speech_gain for sample in speech]
    voice += [0.0] * (len(noise) - len(voice))
    background = [sample * noise_gain for sample in noise]
    crest = max(abs(said) + abs(heard) for said, heard in zip(voice, background, strict=True))
    gain = min(1.0, _PEAK / crest) * _FULL_SCALE
    return [round((said + heard) * gain) for said, heard in zip(voice, background, strict=True)]


def kitchen_noise(kind: str, rate: int, length: int, rng: random.Random) -> list[float]:
    """`length` échantillons du bruit `kind`, de puissance 1."""
    return _unit(_GENERATORS[kind](rate, length, rng))


def _hood(rate: int, length: int, rng: random.Random) -> list[float]:
    # Le souffle grave du ventilateur et le ronflement de son moteur.
    breath = _lowpass(_pink(length, rng), rate, 700)
    phase = rng.uniform(0, 2 * math.pi)
    hum = [
        0.04 * math.sin(2 * math.pi * 100 * index / rate + phase)
        + 0.02 * math.sin(2 * math.pi * 200 * index / rate + phase)
        for index in range(length)
    ]
    return [left + right for left, right in zip(_unit(breath), hum, strict=True)]


def _water(rate: int, length: int, rng: random.Random) -> list[float]:
    # Un souffle aigu qui ondule, comme un filet d'eau sur l'évier.
    hiss = _highpass(_pink(length, rng), rate, 1200)
    frequency, phase = rng.uniform(2, 5), rng.uniform(0, 2 * math.pi)
    return [
        sample * (0.75 + 0.25 * math.sin(2 * math.pi * frequency * index / rate + phase))
        for index, sample in enumerate(hiss)
    ]


def _cutlery(rate: int, length: int, rng: random.Random) -> list[float]:
    # Des tintements brefs, en moyenne un et demi par seconde, sur le fond d'une cuisine.
    samples = [0.3 * sample for sample in _unit(_pink(length, rng))]
    start = rng.expovariate(1.5) * rate
    while start < length:
        decay = rng.uniform(0.02, 0.08) * rate
        amplitude = rng.uniform(1, 3)
        partials = [rng.uniform(1800, min(6500, 0.45 * rate)) for _ in range(rng.randint(2, 3))]
        for offset in range(min(int(5 * decay), length - int(start))):
            envelope = amplitude * math.exp(-offset / decay)
            samples[int(start) + offset] += (
                envelope
                * math.fsum(math.sin(2 * math.pi * partial * offset / rate) for partial in partials)
                / len(partials)
            )
        start += rng.expovariate(1.5) * rate
    return samples


_GENERATORS: Final[dict[str, Callable[[int, int, random.Random], list[float]]]] = {
    "hotte": _hood,
    "eau": _water,
    "couverts": _cutlery,
}


def _pink(length: int, rng: random.Random) -> list[float]:
    """Du bruit rose (-3 dB par octave), par le filtre de Paul Kellet sur un bruit blanc."""
    first = second = third = 0.0
    samples = []
    for _ in range(length):
        white = rng.gauss(0, 1)
        first = 0.99765 * first + white * 0.0990460
        second = 0.96300 * second + white * 0.2965164
        third = 0.57000 * third + white * 1.0526913
        samples.append(first + second + third + white * 0.1848)
    return samples


def _lowpass(samples: Sequence[float], rate: int, cutoff: float) -> list[float]:
    keep = math.exp(-2 * math.pi * cutoff / rate)
    smoothed, filtered = 0.0, []
    for sample in samples:
        smoothed = (1 - keep) * sample + keep * smoothed
        filtered.append(smoothed)
    return filtered


def _highpass(samples: Sequence[float], rate: int, cutoff: float) -> list[float]:
    return [sample - low for sample, low in zip(samples, _lowpass(samples, rate, cutoff), strict=True)]


def _unit(samples: list[float]) -> list[float]:
    scale = math.sqrt(power(samples))
    return [sample / scale for sample in samples]
