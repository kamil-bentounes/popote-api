"""Des WAV écrits à la main pour les tests de la dictée (plan socle 0.6, J1)."""

import struct


def chunk(name: bytes, payload: bytes, declared: int | None = None) -> bytes:
    size = len(payload) if declared is None else declared
    return name + struct.pack("<I", size) + payload + (b"\0" if len(payload) % 2 else b"")


def fmt(*, audio_format: int = 1, channels: int = 1, rate: int = 16_000, bits: int = 16) -> bytes:
    block_align = channels * bits // 8
    return chunk(
        b"fmt ", struct.pack("<HHIIHH", audio_format, channels, rate, rate * block_align, block_align, bits)
    )


def wav(seconds: float, *, rate: int = 16_000, before_data: bytes = b"", **format_fields: int) -> bytes:
    return wav_of(b"\x01\x00" * round(seconds * rate), rate=rate, before_data=before_data, **format_fields)


def wav_of(samples: bytes, *, rate: int = 16_000, before_data: bytes = b"", **format_fields: int) -> bytes:
    body = b"WAVE" + fmt(rate=rate, **format_fields) + before_data + chunk(b"data", samples)
    return b"RIFF" + struct.pack("<I", len(body)) + body
