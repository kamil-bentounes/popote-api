"""Réencoder l'image d'un signalement : bornée avant décodage, première image seule, tout part des pixels.

Toutes les images sont fabriquées ici : aucune capture réelle dans le dépôt.
"""

import random
import struct
import zlib
from io import BytesIO

import pytest
from PIL import ExifTags, Image, ImageCms, ImageFile
from PIL.PngImagePlugin import PngInfo

from popote_api.infra.image_signalement import (
    LONGEST_SIDE,
    MAX_BYTES,
    ImageTooHeavyError,
    InvalidImageError,
    reencode,
)
from popote_api.infra.photos import MAX_JPEG_SCANS, START_OF_SCAN

MODEL = "Pixel de Sam"
COMMENT = "Capture chez Sam et Léa"
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def encode(image: Image.Image, image_format: str, **options: object) -> bytes:
    output = BytesIO()
    image.save(output, format=image_format, **options)
    return output.getvalue()


def opened(content: bytes) -> Image.Image:
    image = Image.open(BytesIO(content))
    image.load()
    return image


def exif_with_model(orientation: int | None = None) -> Image.Exif:
    exif = Image.Exif()
    exif[ExifTags.Base.Model] = MODEL
    if orientation is not None:
        exif[ExifTags.Base.Orientation] = orientation
    return exif


def png_header_only(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(64)))


def progressive_jpeg_with_scans(count: int) -> bytes:
    content = encode(Image.effect_noise((64, 64), 64).convert("RGB"), "JPEG", progressive=True)
    last_scan = content.rindex(START_OF_SCAN)
    repeats = count - content.count(START_OF_SCAN) + 1
    return content[:last_scan] + content[last_scan:-2] * repeats + content[-2:]


def noisy_palette_png(width: int, height: int) -> bytes:
    """Seize couleurs au hasard sur 4 bits : petit à l'entrée, énorme une fois en RGBA."""
    draw = random.Random(20261114)
    image = Image.frombytes("P", (width, height), bytes(draw.randrange(16) for _ in range(width * height)))
    image.putpalette([draw.randrange(256) for _ in range(48)])
    return encode(image, "PNG", bits=4)


@pytest.fixture
def decodings(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Les tailles décodées : une image refusée avant `load()` n'y apparaît pas."""
    sizes: list[tuple[int, int]] = []
    load = ImageFile.ImageFile.load

    def counting_load(image: ImageFile.ImageFile) -> object:
        sizes.append(image.size)
        return load(image)

    monkeypatch.setattr(ImageFile.ImageFile, "load", counting_load)
    return sizes


# --- Réencodée, sans aucune métadonnée -------------------------------------------------------------


def test_a_jpeg_is_reencoded_without_exif_icc_profile_or_comment() -> None:
    source = encode(
        Image.new("RGB", (40, 30), "red"), "JPEG", exif=exif_with_model(), icc_profile=SRGB, comment=COMMENT
    )

    clean = reencode(source)

    assert clean.media_type == "image/jpeg"
    assert clean.content != source
    image = opened(clean.content)
    assert (image.format, image.mode, image.size) == ("JPEG", "RGB", (40, 30))
    assert dict(image.getexif()) == {}
    assert "icc_profile" not in image.info
    assert "comment" not in image.info
    for trace in (MODEL.encode(), b"Exif\x00\x00", b"ICC_PROFILE", COMMENT.encode()):
        assert trace not in clean.content


def test_a_png_is_reencoded_without_text_chunks_exif_or_icc_profile() -> None:
    text = PngInfo()
    text.add_text("Comment", COMMENT)
    text.add_itxt("Description", COMMENT)
    source = encode(
        Image.new("RGBA", (40, 30), (0, 128, 0, 100)),
        "PNG",
        pnginfo=text,
        exif=exif_with_model(),
        icc_profile=SRGB,
    )

    clean = reencode(source)

    assert clean.media_type == "image/png"
    image = opened(clean.content)
    assert (image.format, image.mode, image.size) == ("PNG", "RGBA", (40, 30))
    assert image.getpixel((0, 0)) == (0, 128, 0, 100)
    assert dict(image.getexif()) == {}
    assert set(image.info) <= {"dpi"}
    for trace in (b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"iCCP", MODEL.encode()):
        assert trace not in clean.content


def test_a_jpeg_sent_under_a_png_name_is_read_for_what_it_is() -> None:
    clean = reencode(encode(Image.new("RGB", (8, 8), "blue"), "JPEG"))

    assert clean.media_type == "image/jpeg"
    assert opened(clean.content).format == "JPEG"


def test_a_multi_picture_jpeg_from_a_phone_comes_out_as_a_plain_jpeg() -> None:
    first, second = Image.new("RGB", (16, 16), "red"), Image.new("RGB", (16, 16), "blue")
    source = encode(first, "MPO", save_all=True, append_images=[second], exif=exif_with_model())

    clean = reencode(source)

    assert clean.media_type == "image/jpeg"
    assert opened(clean.content).format == "JPEG"
    assert MODEL.encode() not in clean.content


@pytest.mark.parametrize(
    ("mode", "image_format", "expected_mode"),
    [
        ("L", "JPEG", "RGB"),
        ("CMYK", "JPEG", "RGB"),
        ("1", "PNG", "RGBA"),
        ("L", "PNG", "RGBA"),
        ("LA", "PNG", "RGBA"),
        ("P", "PNG", "RGBA"),
        ("I;16", "PNG", "RGBA"),
        ("RGB", "PNG", "RGBA"),
    ],
)
def test_every_colour_mode_comes_out_in_the_mode_of_its_format(
    mode: str, image_format: str, expected_mode: str
) -> None:
    clean = reencode(encode(Image.new(mode, (8, 8)), image_format))

    assert opened(clean.content).mode == expected_mode


def test_an_animated_png_keeps_its_first_frame_only() -> None:
    first, second = Image.new("RGBA", (16, 16), "red"), Image.new("RGBA", (16, 16), "blue")
    source = encode(first, "PNG", save_all=True, append_images=[second])
    assert opened(source).n_frames == 2

    image = opened(reencode(source).content)

    assert not getattr(image, "is_animated", False)
    assert image.getpixel((8, 8)) == (255, 0, 0, 255)
    assert b"acTL" not in reencode(source).content


def test_the_exif_orientation_is_applied_before_the_metadata_goes() -> None:
    source = encode(Image.new("RGB", (40, 20), "red"), "JPEG", exif=exif_with_model(orientation=6))

    assert opened(reencode(source).content).size == (20, 40)


def test_the_longest_side_is_brought_down_to_2048_pixels() -> None:
    clean = reencode(encode(Image.new("RGB", (3000, 1500), "red"), "PNG"))

    assert opened(clean.content).size == (LONGEST_SIDE, 1024)


# --- Bornée avant tout décodage ----------------------------------------------------------------------


def test_a_20000_by_20000_png_of_a_few_bytes_is_refused_before_decoding(
    decodings: list[tuple[int, int]],
) -> None:
    source = png_header_only(20_000, 20_000)
    assert len(source) < 200

    with pytest.raises(InvalidImageError):
        reencode(source)
    assert decodings == []


def test_a_png_just_above_16_megapixels_is_refused_before_decoding(decodings: list[tuple[int, int]]) -> None:
    with pytest.raises(InvalidImageError):
        reencode(png_header_only(4001, 4000))
    assert decodings == []


def test_a_jpeg_with_more_scans_than_allowed_is_refused_before_decoding(
    decodings: list[tuple[int, int]],
) -> None:
    with pytest.raises(InvalidImageError):
        reencode(progressive_jpeg_with_scans(MAX_JPEG_SCANS + 1))
    assert decodings == []


def test_more_than_2_mebibytes_is_too_heavy_before_anything_is_read(decodings: list[tuple[int, int]]) -> None:
    with pytest.raises(ImageTooHeavyError):
        reencode(encode(Image.new("RGB", (8, 8)), "PNG") + bytes(MAX_BYTES))
    assert decodings == []


def test_a_png_that_would_come_out_above_2_mebibytes_is_invalid() -> None:
    source = noisy_palette_png(1200, 1000)
    assert len(source) < MAX_BYTES

    with pytest.raises(InvalidImageError):
        reencode(source)


# --- Ce qui n'est pas un JPEG ou un PNG lisible ---------------------------------------------------


def truncated_jpeg() -> bytes:
    whole = encode(Image.effect_noise((256, 256), 64).convert("RGB"), "JPEG")
    return whole[: len(whole) // 2]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"", id="vide"),
        pytest.param(b"Un texte, pas une image.", id="texte"),
        pytest.param(encode(Image.new("RGB", (8, 8)), "GIF"), id="gif"),
        pytest.param(encode(Image.new("RGB", (8, 8)), "WEBP"), id="webp"),
        pytest.param(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', id="svg"),
        pytest.param(encode(Image.new("RGB", (8, 8)), "BMP"), id="bmp"),
        pytest.param(truncated_jpeg(), id="jpeg-tronque"),
        pytest.param(
            encode(Image.new("RGB", (8, 8)), "PNG").replace(b"IDAT", b"IDAx", 1), id="png-bloc-casse"
        ),
    ],
)
def test_what_is_not_a_readable_jpeg_or_png_is_invalid(content: bytes) -> None:
    with pytest.raises(InvalidImageError):
        reencode(content)
