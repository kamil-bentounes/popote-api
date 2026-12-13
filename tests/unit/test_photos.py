"""Préparer une photo : décodée en mémoire, redressée, réduite, ré-encodée en JPEG sans métadonnées.

Toutes les images sont générées ici : aucune photo réelle dans le dépôt.
"""

import hashlib
import struct
import zlib
from collections.abc import Callable
from io import BytesIO

import pytest
from PIL import ExifTags, Image, ImageCms, ImageFile, ImageOps
from PIL.PngImagePlugin import PngInfo

from popote_api.infra.photos import MAX_JPEG_SCANS, PhotoRefused, Refusal, prepare

MODEL = "Pixel de Sam"
XMP = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:Description>Sam, rue des Lilas</rdf:Description></x:xmpmeta>'
PNG_COMMENT = "Prise chez Sam et Léa"
START_OF_SCAN = b"\xff\xda"
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def exif_with_gps_and_model(orientation: int | None = None) -> Image.Exif:
    exif = Image.Exif()
    exif[ExifTags.Base.Model] = MODEL
    if orientation is not None:
        exif[ExifTags.Base.Orientation] = orientation
    exif.get_ifd(ExifTags.IFD.GPSInfo).update(
        {ExifTags.GPS.GPSLatitudeRef: "N", ExifTags.GPS.GPSLatitude: (48.0, 51.0, 24.0)}
    )
    return exif


def encode(image: Image.Image, image_format: str, **options: object) -> bytes:
    output = BytesIO()
    image.save(output, format=image_format, **options)
    return output.getvalue()


def opened(content: bytes) -> Image.Image:
    image = Image.open(BytesIO(content))
    image.load()
    return image


def assert_without_metadata(content: bytes) -> None:
    image = opened(content)
    assert (image.format, image.mode) == ("JPEG", "RGB")
    assert dict(image.getexif()) == {}
    assert set(image.info) <= {"jfif", "jfif_version", "jfif_unit", "jfif_density", "dpi"}
    for trace in (MODEL.encode(), b"Exif\x00\x00", b"ICC_PROFILE", b"http://ns.adobe.com/xap/1.0/", b"Lilas"):
        assert trace not in content


def png_header_only(width: int, height: int) -> bytes:
    """Un PNG qui annonce `width` x `height` sans porter ses pixels : ce qu'une bombe envoie."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00" * 64)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def jpeg_announcing(width: int, height: int) -> bytes:
    """Un petit JPEG dont l'en-tête SOF0 annonce `width` x `height`."""
    content = bytearray(encode(Image.new("RGB", (16, 16), "red"), "JPEG"))
    start_of_frame = content.index(b"\xff\xc0")
    struct.pack_into(">HH", content, start_of_frame + 5, height, width)
    return bytes(content)


def progressive_jpeg_with_scans(count: int) -> bytes:
    """Un JPEG progressif dont la dernière passe est répétée jusqu'à `count` passes."""
    content = encode(Image.effect_noise((64, 64), 64).convert("RGB"), "JPEG", progressive=True)
    last_scan = content.rindex(START_OF_SCAN)
    repeats = count - content.count(START_OF_SCAN) + 1
    return content[:last_scan] + content[last_scan:-2] * repeats + content[-2:]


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


def refusal_of(content: bytes) -> Refusal:
    with pytest.raises(PhotoRefused) as refused:
        prepare(content)
    return refused.value.reason


# --- Aucune métadonnée ne survit ------------------------------------------------------------------


def test_a_jpeg_loses_its_gps_model_icc_profile_and_xmp() -> None:
    source = encode(
        Image.new("RGB", (64, 48), "orange"),
        "JPEG",
        exif=exif_with_gps_and_model(),
        icc_profile=SRGB,
        xmp=XMP,
    )
    original = opened(source)
    assert original.getexif().get_ifd(ExifTags.IFD.GPSInfo)
    assert original.info["icc_profile"] == SRGB
    assert XMP in source

    assert_without_metadata(prepare(source).jpeg)


def test_a_jpeg_loses_its_comment_which_the_jpeg_encoder_would_otherwise_copy() -> None:
    source = encode(Image.new("RGB", (64, 48), "orange"), "JPEG", comment="Sam, rue des Lilas")
    assert opened(source).info["comment"] == b"Sam, rue des Lilas"

    assert_without_metadata(prepare(source).jpeg)


def test_a_png_comment_does_not_become_a_jpeg_comment() -> None:
    chunks = PngInfo()
    chunks.add_text("comment", "Sam, rue des Lilas")
    source = encode(Image.new("RGB", (64, 48), "green"), "PNG", pnginfo=chunks)

    assert_without_metadata(prepare(source).jpeg)


def test_a_png_loses_its_text_chunks_exif_and_icc_profile() -> None:
    chunks = PngInfo()
    chunks.add_text("Comment", PNG_COMMENT)
    chunks.add_itxt("XML:com.adobe.xmp", XMP.decode())
    source = encode(
        Image.new("RGB", (64, 48), "green"),
        "PNG",
        pnginfo=chunks,
        exif=exif_with_gps_and_model(),
        icc_profile=SRGB,
    )
    assert opened(source).info["Comment"] == PNG_COMMENT

    prepared = prepare(source).jpeg

    assert_without_metadata(prepared)
    assert PNG_COMMENT.encode() not in prepared


def test_a_webp_loses_its_exif_icc_profile_and_xmp() -> None:
    source = encode(
        Image.new("RGB", (64, 48), "blue"), "WEBP", exif=exif_with_gps_and_model(), icc_profile=SRGB, xmp=XMP
    )
    assert opened(source).getexif()[ExifTags.Base.Model] == MODEL

    assert_without_metadata(prepare(source).jpeg)


# --- Redressée, réduite, en RGB --------------------------------------------------------------------


def test_the_exif_orientation_is_applied_before_the_metadata_goes() -> None:
    sideways = encode(
        Image.new("RGB", (200, 100), "white"), "JPEG", exif=exif_with_gps_and_model(orientation=6)
    )

    assert opened(prepare(sideways).jpeg).size == (100, 200)


@pytest.mark.parametrize("orientation", range(1, 9))
def test_every_exif_orientation_is_turned_like_pillow_does(orientation: int) -> None:
    corners = Image.new("RGB", (40, 20), "white")
    corners.paste((255, 0, 0), (0, 0, 10, 10))
    corners.paste((0, 0, 255), (30, 10, 40, 20))
    source = encode(corners, "PNG", exif=exif_with_gps_and_model(orientation))
    expected = ImageOps.exif_transpose(opened(source)).convert("RGB")

    upright = opened(prepare(source).jpeg)

    assert upright.size == expected.size
    for x in (2, upright.width - 3):
        for y in (2, upright.height - 3):
            got, wanted = upright.getpixel((x, y)), expected.getpixel((x, y))
            assert isinstance(got, tuple) and isinstance(wanted, tuple)
            assert all(abs(a - b) < 40 for a, b in zip(got, wanted, strict=True))


def test_an_exif_with_a_mistyped_entry_is_still_turned_upright() -> None:
    """Une résolution écrite en texte : Pillow la lit, mais ne saurait pas la réécrire."""

    def entry(tag: int, kind: int, count: int, value: bytes) -> bytes:
        return struct.pack(">HHI4s", tag, kind, count, value)

    orientation_6 = entry(ExifTags.Base.Orientation, 3, 1, struct.pack(">HH", 6, 0))
    resolution_as_text = entry(ExifTags.Base.XResolution, 2, 4, b"abc\x00")
    ifd = struct.pack(">H", 2) + orientation_6 + resolution_as_text + struct.pack(">I", 0)
    exif = b"Exif\x00\x00MM\x00\x2a" + struct.pack(">I", 8) + ifd
    sideways = encode(Image.new("RGB", (200, 100), "white"), "JPEG", exif=exif)

    assert opened(prepare(sideways).jpeg).size == (100, 200)


def test_the_longest_side_is_brought_down_to_1600_pixels() -> None:
    source = encode(Image.new("RGB", (4000, 3000), "white"), "PNG")

    assert opened(prepare(source).jpeg).size == (1600, 1200)


def test_a_small_photo_is_not_enlarged() -> None:
    source = encode(Image.new("RGB", (640, 480), "white"), "JPEG")

    assert opened(prepare(source).jpeg).size == (640, 480)


def test_a_25_megapixel_jpeg_is_decoded_at_a_reduced_scale(decodings: list[tuple[int, int]]) -> None:
    source = encode(Image.new("L", (5000, 5000), 128), "JPEG")

    prepared = prepare(source)

    assert decodings == [(2500, 2500)]
    assert opened(prepared.jpeg).size == (1600, 1600)


def test_a_multi_picture_jpeg_from_a_phone_is_read() -> None:
    first, second = Image.new("RGB", (64, 48), "red"), Image.new("RGB", (64, 48), "blue")
    source = encode(first, "MPO", save_all=True, append_images=[second], exif=exif_with_gps_and_model())
    assert Image.open(BytesIO(source)).format == "MPO"

    assert_without_metadata(prepare(source).jpeg)


@pytest.mark.parametrize(
    ("mode", "image_format"),
    [("RGBA", "PNG"), ("P", "PNG"), ("LA", "PNG"), ("I;16", "PNG"), ("CMYK", "JPEG"), ("L", "WEBP")],
)
def test_every_colour_mode_comes_out_as_rgb_jpeg(mode: str, image_format: str) -> None:
    source = encode(Image.new(mode, (32, 32)), image_format)

    assert_without_metadata(prepare(source).jpeg)


# --- Refusée avant de décoder ----------------------------------------------------------------------


def test_a_pixel_bomb_is_refused_without_being_decoded(decodings: list[tuple[int, int]]) -> None:
    assert refusal_of(png_header_only(50_000, 50_000)) is Refusal.UNREADABLE
    assert decodings == []


def test_a_photo_above_25_megapixels_is_refused_without_being_decoded(
    decodings: list[tuple[int, int]],
) -> None:
    """6000 x 5000 reste sous le seuil propre à Pillow : c'est notre plafond qui refuse."""
    assert refusal_of(png_header_only(6000, 5000)) is Refusal.UNREADABLE
    assert decodings == []


def test_a_photo_of_exactly_25_megapixels_is_read() -> None:
    source = encode(Image.new("L", (5000, 5000), 200), "PNG")

    assert opened(prepare(source).jpeg).size == (1600, 1600)


def test_a_jpeg_above_25_megapixels_is_refused_even_if_it_would_decode_smaller(
    decodings: list[tuple[int, int]],
) -> None:
    """Un JPEG progressif garde les coefficients de sa taille annoncée, quelle que soit l'échelle."""
    assert refusal_of(jpeg_announcing(8000, 6000)) is Refusal.UNREADABLE
    assert decodings == []


def test_a_progressive_jpeg_with_as_many_scans_as_allowed_is_read() -> None:
    source = progressive_jpeg_with_scans(MAX_JPEG_SCANS)

    assert_without_metadata(prepare(source).jpeg)


def test_a_jpeg_with_more_scans_than_allowed_is_refused_without_being_decoded(
    decodings: list[tuple[int, int]],
) -> None:
    """Chaque passe parcourt toute l'image : des milliers tiennent en 4 Mio et occupent le processeur."""
    assert refusal_of(progressive_jpeg_with_scans(MAX_JPEG_SCANS + 1)) is Refusal.UNREADABLE
    assert decodings == []


def test_a_jpeg_too_large_even_at_its_smallest_scale_is_refused(decodings: list[tuple[int, int]]) -> None:
    assert refusal_of(jpeg_announcing(65_000, 65_000)) is Refusal.UNREADABLE
    assert decodings == []


# --- Ce qui n'est pas une photo JPEG, PNG ou WEBP --------------------------------------------------


def executable() -> bytes:
    return b"\x7fELF\x02\x01\x01" + bytes(57)


def truncated_jpeg() -> bytes:
    whole = encode(Image.effect_noise((256, 256), 64).convert("RGB"), "JPEG")
    return whole[: len(whole) // 2]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"", id="vide"),
        pytest.param(executable(), id="executable"),
        pytest.param(b"%PDF-1.7\n" + bytes(64), id="pdf"),
        pytest.param(encode(Image.new("RGB", (8, 8)), "GIF"), id="gif"),
        pytest.param(encode(Image.new("RGB", (8, 8)), "BMP"), id="bmp"),
        pytest.param(encode(Image.new("RGB", (8, 8)), "TIFF"), id="tiff"),
        pytest.param(truncated_jpeg(), id="jpeg-tronque"),
        pytest.param(b"\x89PNG\r\n\x1a\n" + bytes(32), id="png-sans-en-tete"),
    ],
)
def test_what_is_not_a_readable_jpeg_png_or_webp_is_refused(content: bytes) -> None:
    assert refusal_of(content) is Refusal.UNREADABLE


@pytest.mark.parametrize(
    "corrupt",
    [
        pytest.param(lambda content: content.replace(b"IDAT", b"IDAx", 1), id="png-bloc-casse"),
        pytest.param(lambda content: content[: len(content) // 2], id="png-coupe"),
    ],
)
def test_a_corrupted_png_is_refused(corrupt: Callable[[bytes], bytes]) -> None:
    source = encode(Image.effect_noise((64, 64), 64).convert("RGB"), "PNG")

    assert refusal_of(corrupt(source)) is Refusal.UNREADABLE


# --- L'empreinte, clé du cache de résultats ------------------------------------------------------------


def test_the_fingerprint_is_the_sha256_of_the_prepared_jpeg() -> None:
    prepared = prepare(encode(Image.effect_noise((64, 48), 64).convert("RGB"), "JPEG"))

    assert prepared.fingerprint == hashlib.sha256(prepared.jpeg).hexdigest()


def test_the_same_photo_sent_twice_has_the_same_fingerprint() -> None:
    source = encode(Image.effect_noise((64, 48), 64).convert("RGB"), "JPEG")

    assert prepare(source).fingerprint == prepare(source).fingerprint


def test_the_fingerprint_does_not_depend_on_the_metadata_the_photo_loses() -> None:
    pixels = Image.effect_noise((64, 48), 64).convert("RGB")
    bare = encode(pixels, "JPEG")
    tagged = encode(pixels, "JPEG", exif=exif_with_gps_and_model(), icc_profile=SRGB, xmp=XMP, comment="Sam")

    assert prepare(bare).fingerprint == prepare(tagged).fingerprint


def test_the_orientation_turns_the_pixels_so_it_changes_the_fingerprint() -> None:
    pixels = Image.effect_noise((64, 48), 64).convert("RGB")
    turned = Image.Exif()
    turned[ExifTags.Base.Orientation] = 6

    upright, sideways = prepare(encode(pixels, "JPEG")), prepare(encode(pixels, "JPEG", exif=turned))

    assert upright.fingerprint != sideways.fingerprint


def test_two_different_photos_have_different_fingerprints() -> None:
    orange = prepare(encode(Image.new("RGB", (64, 48), "orange"), "JPEG"))
    blue = prepare(encode(Image.new("RGB", (64, 48), "blue"), "JPEG"))

    assert orange.fingerprint != blue.fingerprint
