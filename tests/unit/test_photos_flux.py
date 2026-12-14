"""Lire un formulaire de photos par flux : plafonds avant le décodage, rien sur le disque."""

import asyncio
import builtins
import os
import tempfile
import threading
import time
from io import BytesIO

import httpx
import pytest
from _commun import ECRITURE_LOCALE, reglages
from fastapi import FastAPI
from PIL import Image
from starlette.requests import Request
from starlette.types import Message

from popote_api.infra import photos
from popote_api.infra.photos import (
    MAX_CONCURRENT_DECODINGS,
    MAX_PHOTOS,
    PHOTO_MAX_BYTES,
    PhotoForm,
    PhotoRefused,
    Refusal,
    read_photo_form,
)
from popote_api.limites import PHOTO_BODY_MAX_BYTES
from popote_api.main import create_app

BOUNDARY = "frontiere-de-sam"
FORM_TYPE = f"multipart/form-data; boundary={BOUNDARY}"
DRAFT_ID = "5d0c1f9e-3b8a-4f43-9a51-2f1f3c7d8e01"
TEXT_FIELDS = frozenset({"id"})
PATH = "/api/v1/recipe-readings"


def jpeg(colour: str = "orange") -> bytes:
    output = BytesIO()
    Image.new("RGB", (64, 48), colour).save(output, format="JPEG")
    return output.getvalue()


def noisy_png() -> bytes:
    """Plus d'un Mio : au-delà, un `UploadFile` déborderait sur le disque."""
    output = BytesIO()
    Image.effect_noise((900, 900), 100).convert("RGB").save(output, format="PNG")
    content = output.getvalue()
    assert 1024 * 1024 < len(content) < PHOTO_MAX_BYTES
    return content


def part(name: str | None, content: bytes, *, content_type: str | None = None) -> bytes:
    disposition = "form-data" if name is None else f'form-data; name="{name}"'
    if name == "photo":
        disposition += '; filename="plat.jpg"'
    headers = f"Content-Disposition: {disposition}\r\n"
    if content_type is not None:
        headers += f"Content-Type: {content_type}\r\n"
    return f"--{BOUNDARY}\r\n{headers}\r\n".encode() + content + b"\r\n"


def form(*parts: bytes) -> bytes:
    return b"".join(parts) + f"--{BOUNDARY}--\r\n".encode()


def photo(content: bytes) -> bytes:
    return part("photo", content, content_type="image/jpeg")


class Stream:
    """Le corps livré par morceaux, comme le serveur le reçoit ; compte ce qui a été lu."""

    def __init__(self, body: bytes, chunk_size: int, disconnect_after: int | None = None) -> None:
        self.chunks = [body[start : start + chunk_size] for start in range(0, len(body), chunk_size)] or [b""]
        self.disconnect_after = disconnect_after
        self.read = 0

    async def receive(self) -> Message:
        if self.read == self.disconnect_after:
            return {"type": "http.disconnect"}
        chunk = self.chunks[self.read]
        self.read += 1
        return {"type": "http.request", "body": chunk, "more_body": self.read < len(self.chunks)}


def request(stream: Stream, content_type: str | None = FORM_TYPE) -> Request:
    headers = [] if content_type is None else [(b"content-type", content_type.encode("latin-1"))]
    scope = {"type": "http", "method": "POST", "path": PATH, "headers": headers}
    return Request(scope, stream.receive)


async def read(body: bytes, chunk_size: int = 64 * 1024, content_type: str | None = FORM_TYPE) -> PhotoForm:
    return await read_photo_form(request(Stream(body, chunk_size), content_type), TEXT_FIELDS)


async def refusal_of(
    body: bytes, chunk_size: int = 64 * 1024, content_type: str | None = FORM_TYPE
) -> Refusal:
    with pytest.raises(PhotoRefused) as refused:
        await read(body, chunk_size, content_type)
    return refused.value.reason


@pytest.fixture
def preparations(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """La taille de chaque photo passée au décodage."""
    sizes: list[int] = []
    prepare = photos.prepare

    def counting_prepare(content: bytes) -> photos.PreparedPhoto:
        sizes.append(len(content))
        return prepare(content)

    monkeypatch.setattr(photos, "prepare", counting_prepare)
    return sizes


# --- Ce qui est lu --------------------------------------------------------------------------------


async def test_an_id_and_three_photos_are_read() -> None:
    body = form(part("id", DRAFT_ID.encode()), photo(jpeg("red")), photo(jpeg("green")), photo(jpeg("blue")))

    result = await read(body)

    assert result.fields == {"id": DRAFT_ID}
    assert len(result.photos) == 3
    assert all(Image.open(BytesIO(prepared.jpeg)).format == "JPEG" for prepared in result.photos)


async def test_a_boundary_split_across_every_chunk_is_still_found() -> None:
    body = form(part("id", DRAFT_ID.encode()), photo(jpeg()), photo(jpeg()))

    result = await read(body, chunk_size=7)

    assert (result.fields, len(result.photos)) == ({"id": DRAFT_ID}, 2)


async def test_a_quoted_boundary_is_accepted() -> None:
    result = await read(form(photo(jpeg())), content_type=f'multipart/form-data; boundary="{BOUNDARY}"')

    assert len(result.photos) == 1


async def test_a_form_without_the_text_field_is_read_and_left_to_the_route() -> None:
    result = await read(form(photo(jpeg())))

    assert (result.fields, len(result.photos)) == ({}, 1)


async def test_nothing_is_written_to_disk_even_for_photos_above_one_mebibyte(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = form(part("id", DRAFT_ID.encode()), photo(noisy_png()), photo(noisy_png()), photo(noisy_png()))

    def no_disk(*args: object, **kwargs: object) -> None:
        raise AssertionError("une photo ne s'écrit jamais")

    for module, name in [
        (builtins, "open"),
        (os, "open"),
        (tempfile, "SpooledTemporaryFile"),
        (tempfile, "TemporaryFile"),
        (tempfile, "NamedTemporaryFile"),
        (tempfile, "mkstemp"),
    ]:
        monkeypatch.setattr(module, name, no_disk)

    result = await read(body)

    assert len(result.photos) == 3


# --- Plafonds, avant le décodage ------------------------------------------------------------------


async def test_a_fourth_photo_is_refused_before_anything_is_decoded_or_read_further(
    preparations: list[int],
) -> None:
    body = form(*(photo(jpeg()) for _ in range(4)), photo(jpeg()))
    stream = Stream(body, chunk_size=256)

    with pytest.raises(PhotoRefused) as refused:
        await read_photo_form(request(stream), TEXT_FIELDS)

    assert refused.value.reason is Refusal.TOO_MANY
    assert preparations == []
    assert stream.read < len(stream.chunks)


async def test_a_route_that_reads_one_photo_refuses_the_second_before_decoding(
    preparations: list[int],
) -> None:
    stream = Stream(form(photo(jpeg()), photo(jpeg()), photo(jpeg())), chunk_size=256)

    with pytest.raises(PhotoRefused) as refused:
        await read_photo_form(request(stream), TEXT_FIELDS, max_photos=1)

    assert (refused.value.reason, refused.value.max_photos) == (Refusal.TOO_MANY, 1)
    assert preparations == []
    assert stream.read < len(stream.chunks)


async def test_a_photo_of_four_mebibytes_reaches_the_decoder(preparations: list[int]) -> None:
    assert await refusal_of(form(photo(b"x" * PHOTO_MAX_BYTES))) is Refusal.UNREADABLE
    assert preparations == [PHOTO_MAX_BYTES]


async def test_a_photo_one_byte_over_four_mebibytes_is_refused_before_decoding(
    preparations: list[int],
) -> None:
    assert await refusal_of(form(photo(b"x" * (PHOTO_MAX_BYTES + 1)))) is Refusal.TOO_LARGE
    assert preparations == []


async def test_one_unreadable_photo_stops_the_others_from_being_decoded(preparations: list[int]) -> None:
    body = form(photo(b"pas une image"), photo(jpeg()), photo(jpeg()))

    assert await refusal_of(body) is Refusal.UNREADABLE
    assert preparations == [len(b"pas une image")]


# --- Le type annoncé ne compte pas ----------------------------------------------------------------


async def test_no_more_than_two_photos_are_decoded_at_once_across_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un décodage garde jusqu'à 200 Mo et continue après un délai dépassé : il ne s'empile pas."""
    lock = threading.Lock()
    running, peak = 0, 0
    prepare = photos.prepare

    def slow_prepare(content: bytes) -> photos.PreparedPhoto:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return prepare(content)

    monkeypatch.setattr(photos, "prepare", slow_prepare)

    await asyncio.gather(*(read(form(photo(jpeg()))) for _ in range(4)))

    assert peak == MAX_CONCURRENT_DECODINGS == 2


async def test_an_executable_announced_as_a_jpeg_is_unreadable() -> None:
    executable = b"\x7fELF\x02\x01\x01" + bytes(57)

    assert await refusal_of(form(part("photo", executable, content_type="image/jpeg"))) is Refusal.UNREADABLE


async def test_a_jpeg_announced_as_text_is_read() -> None:
    result = await read(form(part("photo", jpeg(), content_type="text/plain")))

    assert len(result.photos) == 1


# --- Les champs -----------------------------------------------------------------------------------


async def test_a_form_without_photo_is_refused() -> None:
    assert await refusal_of(form(part("id", DRAFT_ID.encode()))) is Refusal.NO_PHOTO


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(part("note", b"Sam"), id="champ-inconnu"),
        pytest.param(part("id", DRAFT_ID.encode()), id="id-repete"),
        pytest.param(part("id", b"x" * 257), id="id-trop-long"),
        pytest.param(part("id", b"\xff\xfe"), id="id-pas-utf8"),
    ],
)
async def test_a_field_outside_the_form_is_refused(extra: bytes) -> None:
    body = form(part("id", DRAFT_ID.encode()) if b'name="id"' in extra else b"", extra, photo(jpeg()))

    assert await refusal_of(body) is Refusal.INVALID_FIELD


async def test_an_id_of_256_bytes_is_accepted() -> None:
    result = await read(form(part("id", b"x" * 256), photo(jpeg())))

    assert result.fields == {"id": "x" * 256}


# --- Formulaire mal formé -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content_type",
    [
        pytest.param(None, id="sans-type"),
        pytest.param("application/json", id="json"),
        pytest.param("multipart/form-data", id="sans-frontiere"),
        pytest.param("multipart/form-data; boundary=", id="frontiere-vide"),
        pytest.param(f"multipart/form-data; boundary={'b' * 71}", id="frontiere-de-71"),
        pytest.param(f"multipart/mixed; boundary={BOUNDARY}", id="multipart-mixed"),
    ],
)
async def test_a_request_that_is_not_a_multipart_form_is_malformed(content_type: str | None) -> None:
    assert await refusal_of(form(photo(jpeg())), content_type=content_type) is Refusal.MALFORMED


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"des octets sans frontiere", id="sans-frontiere"),
        pytest.param(form(photo(jpeg()))[:-8], id="sans-fin"),
        pytest.param(b"", id="vide"),
        pytest.param(part(None, jpeg()) + f"--{BOUNDARY}--\r\n".encode(), id="partie-sans-nom"),
    ],
)
async def test_a_broken_body_is_malformed(body: bytes) -> None:
    assert await refusal_of(body) is Refusal.MALFORMED


async def test_a_client_that_disconnects_mid_body_is_malformed(preparations: list[int]) -> None:
    stream = Stream(form(photo(jpeg()), photo(jpeg())), chunk_size=128, disconnect_after=3)

    with pytest.raises(PhotoRefused) as refused:
        await read_photo_form(request(stream), TEXT_FIELDS)

    assert refused.value.reason is Refusal.MALFORMED
    assert preparations == []


# --- Dans l'application complète ------------------------------------------------------------------


def app_with_reading_route(max_photos: int = MAX_PHOTOS) -> tuple[FastAPI, list[int]]:
    app = create_app(reglages("local"))
    reached: list[int] = []

    async def reading(request: Request) -> dict[str, int]:
        reached.append(1)
        result = await read_photo_form(request, TEXT_FIELDS, max_photos=max_photos)
        return {"photos": len(result.photos)}

    # Devant la vraie lecture, qui exige une session : seule la pile des photos est sous test ici.
    app.router.add_api_route(PATH, reading, methods=["POST"])
    app.router.routes.insert(0, app.router.routes.pop())
    return app, reached


async def post(app: FastAPI, body: bytes) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(PATH, content=body, headers=ECRITURE_LOCALE | {"Content-Type": FORM_TYPE})


async def test_three_photos_cross_the_whole_stack() -> None:
    app, _ = app_with_reading_route()

    response = await post(
        app, form(part("id", DRAFT_ID.encode()), photo(noisy_png()), photo(jpeg()), photo(jpeg()))
    )

    assert (response.status_code, response.json()) == (200, {"photos": 3})


async def test_a_body_above_eight_mebibytes_is_refused_before_the_route() -> None:
    app, reached = app_with_reading_route()

    response = await post(app, form(photo(b"x" * PHOTO_BODY_MAX_BYTES)))

    assert (response.status_code, response.json()["code"]) == (413, "corps_trop_gros")
    assert reached == []


@pytest.mark.parametrize(
    ("max_photos", "detail"), [(1, "Envoie une seule photo."), (3, "Envoie 3 photos au plus.")]
)
async def test_the_refusal_says_how_many_photos_the_route_reads(max_photos: int, detail: str) -> None:
    app, reached = app_with_reading_route(max_photos)

    response = await post(app, form(*(photo(jpeg()) for _ in range(max_photos + 1))))

    assert (response.status_code, response.json()["code"]) == (422, "photos_trop_nombreuses")
    assert response.json()["detail"] == detail
    assert reached == [1]


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        pytest.param(form(*(photo(jpeg()) for _ in range(4))), 422, "photos_trop_nombreuses", id="quatre"),
        pytest.param(form(photo(b"x" * (PHOTO_MAX_BYTES + 1))), 413, "corps_trop_gros", id="trop-grosse"),
        pytest.param(form(photo(b"\x7fELF")), 422, "lecture_illisible", id="illisible"),
        pytest.param(form(part("id", DRAFT_ID.encode())), 422, "donnees_invalides", id="sans-photo"),
        pytest.param(form(part("note", b"Sam"), photo(jpeg())), 422, "donnees_invalides", id="champ-inconnu"),
        pytest.param(b"des octets sans frontiere", 400, "requete_mal_formee", id="mal-forme"),
    ],
)
async def test_each_refusal_is_a_problem_with_its_stable_code(body: bytes, status: int, code: str) -> None:
    app, _ = app_with_reading_route()

    response = await post(app, body)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert response.headers["content-type"].startswith("application/problem+json")
