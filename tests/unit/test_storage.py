"""Le client du stockage de Supabase, contre un serveur simulé : ce qui part, revient ou est refusé."""

import logging
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from popote_api import errors
from popote_api.config import Settings
from popote_api.infra.storage import (
    CHUNK_SIZE,
    MAX_OBJECT_BYTES,
    ObjectNotFound,
    Storage,
    StorageUnavailable,
    StoredImage,
    StreamInterrupted,
    create_storage,
)

URL = "http://stockage.test"
KEY = "sb_secret_cle-de-demonstration"
HOUSEHOLD = "0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f"
DISH = f"{HOUSEHOLD}/plat-1.jpg"
SITE = "catalogue/quiche.webp"
NO_SUCH_KEY = {"statusCode": "404", "error": "not_found", "message": "Object not found", "code": "NoSuchKey"}

Handler = Callable[[httpx.Request], httpx.Response]


def storage(handler: Handler) -> tuple[Storage, list[httpx.Request]]:
    sent: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    return Storage(URL, SecretStr(KEY), transport=httpx.MockTransport(record)), sent


def answer(status: int = 200, **kwargs: object) -> Handler:
    return lambda _: httpx.Response(status, **kwargs)  # type: ignore[arg-type]


async def test_a_photo_is_put_in_the_dish_bucket_with_the_secret_key_alone_and_never_overwrites() -> None:
    client, sent = storage(answer(json={"Key": f"photos-des-plats/{DISH}"}))
    await client.put(DISH, b"jpeg", "image/jpeg")
    [request] = sent
    assert (request.method, str(request.url)) == ("POST", f"{URL}/storage/v1/object/photos-des-plats/{DISH}")
    assert request.headers["apikey"] == KEY
    assert "authorization" not in request.headers
    assert (request.headers["content-type"], request.headers["x-upsert"]) == ("image/jpeg", "false")
    assert request.content == b"jpeg"


async def test_an_image_of_a_site_goes_to_the_private_bucket() -> None:
    client, sent = storage(answer(json={}))
    await client.put(SITE, b"webp", "image/webp")
    assert str(sent[0].url) == f"{URL}/storage/v1/object/images-des-sites/{SITE}"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"statusCode": "409", "error": "Duplicate", "code": "KeyAlreadyExists"}),
        httpx.Response(500, text="panne"),
        httpx.Response(302, headers={"Location": "http://ailleurs.test/"}),
    ],
)
async def test_a_put_that_is_not_a_success_is_unavailable(response: httpx.Response) -> None:
    client, sent = storage(lambda _: response)
    with pytest.raises(StorageUnavailable):
        await client.put(DISH, b"jpeg", "image/jpeg")
    assert len(sent) == 1  # ni reprise, ni redirection suivie


async def test_an_image_is_read_with_its_type() -> None:
    client, sent = storage(answer(content=b"webp", headers={"Content-Type": "image/webp"}))
    assert await client.get(SITE) == StoredImage(b"webp", "image/webp")
    assert (sent[0].method, str(sent[0].url)) == ("GET", f"{URL}/storage/v1/object/images-des-sites/{SITE}")
    assert sent[0].headers["apikey"] == KEY


@pytest.mark.parametrize("response", [httpx.Response(400, json=NO_SUCH_KEY), httpx.Response(404, json={})])
async def test_a_missing_object_reads_as_none(response: httpx.Response) -> None:
    client, _ = storage(lambda _: response)
    assert await client.get(DISH) is None


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"statusCode": "403", "error": "Unauthorized", "code": "AccessDenied"}),
        httpx.Response(200, content=b"<svg/>", headers={"Content-Type": "image/svg+xml"}),
        httpx.Response(200, content=b"<html>", headers={"Content-Type": "text/html"}),
        httpx.Response(200, content=b"x" * (MAX_OBJECT_BYTES + 1), headers={"Content-Type": "image/jpeg"}),
        httpx.Response(503, text="panne"),
    ],
)
async def test_a_read_that_is_not_an_image_of_ours_is_unavailable(response: httpx.Response) -> None:
    client, _ = storage(lambda _: response)
    with pytest.raises(StorageUnavailable):
        await client.get(DISH)


@pytest.mark.parametrize("response", [httpx.Response(200, json={}), httpx.Response(400, json=NO_SUCH_KEY)])
async def test_deleting_an_object_or_a_missing_one_succeeds(response: httpx.Response) -> None:
    client, sent = storage(lambda _: response)
    await client.delete(DISH)
    assert (sent[0].method, str(sent[0].url)) == (
        "DELETE",
        f"{URL}/storage/v1/object/photos-des-plats/{DISH}",
    )


async def test_a_failed_delete_is_unavailable() -> None:
    client, _ = storage(answer(500))
    with pytest.raises(StorageUnavailable):
        await client.delete(DISH)


async def test_an_unreachable_storage_is_unavailable_and_never_names_the_key() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refusée", request=request)

    client, _ = storage(fail)
    with pytest.raises(StorageUnavailable) as raised:
        await client.get(DISH)
    assert KEY not in str(raised.value)
    assert KEY not in repr(client)


@pytest.mark.parametrize(
    "path",
    [
        "../secret.jpg",
        f"{HOUSEHOLD}/../x.jpg",
        f"{HOUSEHOLD}/a/b.jpg",
        f"{HOUSEHOLD}/.cache.jpg",
        f"{HOUSEHOLD}/a..b.jpg",
        f"{HOUSEHOLD}/p.jpg?x=1",
        "autre/p.jpg",
        f"{HOUSEHOLD.upper()}/p.jpg",
        f"{HOUSEHOLD}/" + "a" * 200,
    ],
)
async def test_a_path_that_is_not_an_object_name_never_enters_an_address(path: str) -> None:
    client, sent = storage(answer(json={}))
    for call in (client.get(path), client.delete(path), client.put(path, b"x", "image/jpeg")):
        with pytest.raises(ValueError, match="objet"):
            await call
    assert sent == []


async def test_without_address_or_key_nothing_is_sent() -> None:
    unconfigured = Storage(None, None)
    assert not unconfigured.configured
    with pytest.raises(StorageUnavailable):
        await unconfigured.get(DISH)
    with pytest.raises(StorageUnavailable):
        unconfigured.public_url(DISH)


def test_the_public_address_of_a_dish_photo_is_the_one_the_old_app_loads() -> None:
    client, _ = storage(answer())
    assert client.public_url(DISH) == f"{URL}/storage/v1/object/public/photos-des-plats/{DISH}"
    with pytest.raises(ValueError, match="publique"):
        client.public_url(SITE)


def test_the_public_address_of_a_dish_photo_gives_back_its_path_and_no_other_address_does() -> None:
    client, sent = storage(answer())
    public = f"{URL}/storage/v1/object/public"

    assert client.dish_photo_path(f"{public}/photos-des-plats/{DISH}") == DISH
    assert client.dish_photo_path(f"{public}/images-des-sites/{SITE}") is None
    assert client.dish_photo_path(f"{public}/photos-des-plats/{SITE}") is None
    assert client.dish_photo_path(f"{public}/photos-des-plats/{HOUSEHOLD}/../{DISH}") is None
    assert (
        client.dish_photo_path(f"https://ailleurs.test/storage/v1/object/public/photos-des-plats/{DISH}")
        is None
    )
    assert client.dish_photo_path("https://assets.afcdn.com/recipe/quiche.jpg") is None
    assert Storage(None, None).dish_photo_path(f"{public}/photos-des-plats/{DISH}") is None
    assert sent == []


def test_a_key_that_cannot_travel_in_a_header_is_refused_at_once() -> None:
    with pytest.raises(ValueError, match="en-tête"):
        Storage(URL, SecretStr("cle\nAutre: x"))


def test_the_application_storage_follows_the_settings() -> None:
    configured = create_storage(
        Settings.model_validate(
            {"env": "local", "supabase_url": "http://127.0.0.1:54321/", "supabase_secret_key": KEY}
        )
    )
    assert configured.configured
    assert configured.public_url(DISH).startswith("http://127.0.0.1:54321/storage/v1/object/public/")
    assert not create_storage(Settings.model_validate({"env": "local"})).configured


async def test_an_unavailable_storage_answers_503_and_logs_its_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = FastAPI()
    errors.installe(app)
    failure = StorageUnavailable("Le stockage est injoignable ou trop lent.")
    failure.__cause__ = httpx.ConnectError("refusée")

    @app.get("/essai")
    async def essai() -> None:
        raise failure

    with caplog.at_level(logging.WARNING):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/essai")

    assert (response.status_code, response.json()["code"]) == (503, "stockage_indisponible")
    assert "injoignable" not in response.text
    assert any(
        record.exc_info is not None and "injoignable" in record.getMessage() for record in caplog.records
    )


# ── Un objet en flux (l'export des photos, 0.4ter F10b) ─────────────────────────────────────────────────
BUCKET = "photos-des-plats"
NAME = f"{HOUSEHOLD}/plat du jour.jpg"


async def read_all(chunks: AsyncIterator[bytes]) -> list[bytes]:
    return [chunk async for chunk in chunks]


class ObservedBody(httpx.AsyncByteStream):
    """A body that tells whether it was closed, and that can break after its first chunk."""

    def __init__(self, chunks: list[bytes], breaks_after: int | None = None) -> None:
        self.chunks = chunks
        self.breaks_after = breaks_after
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for rank, chunk in enumerate(self.chunks):
            if rank == self.breaks_after:
                raise httpx.ReadError("connexion coupée")
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


async def test_a_streamed_object_comes_in_chunks_of_64_kib_at_most_with_the_secret_key_alone() -> None:
    content = bytes(range(256)) * 600  # 150 Kio : plus que la borne d'une image, que le flux ne connaît pas
    client, sent = storage(answer(content=content))

    stream = await client.open_stream(BUCKET, NAME)
    chunks = await read_all(stream.chunks)

    assert b"".join(chunks) == content
    assert max(len(chunk) for chunk in chunks) == CHUNK_SIZE == 64 * 1024
    assert stream.size == len(content)
    [request] = sent
    assert request.method == "GET"
    assert str(request.url) == (
        f"{URL}/storage/v1/object/authenticated/photos-des-plats/{HOUSEHOLD}/plat%20du%20jour.jpg"
    )
    assert request.headers["apikey"] == KEY
    assert "authorization" not in request.headers
    assert request.headers["accept-encoding"] == "identity"


async def test_the_connection_closes_once_the_object_is_read() -> None:
    body = ObservedBody([b"a" * 10, b"b" * 10])
    client, _ = storage(lambda _: httpx.Response(200, stream=body))

    stream = await client.open_stream(BUCKET, NAME)
    assert not body.closed
    assert b"".join(await read_all(stream.chunks)) == b"a" * 10 + b"b" * 10
    assert body.closed
    assert stream.size is None  # sans `Content-Length`, la taille n'est pas inventée


async def test_a_stream_dropped_before_its_first_byte_releases_its_connection() -> None:
    body = ObservedBody([b"a" * 10])
    client, _ = storage(lambda _: httpx.Response(200, stream=body))

    stream = await client.open_stream(BUCKET, NAME)
    await stream.close()
    await stream.close()
    assert body.closed


async def test_a_cut_while_reading_breaks_the_stream_instead_of_ending_it() -> None:
    body = ObservedBody([b"a" * 10, b"b" * 10], breaks_after=1)
    client, _ = storage(lambda _: httpx.Response(200, stream=body))

    stream = await client.open_stream(BUCKET, NAME)
    with pytest.raises(StreamInterrupted) as raised:
        await read_all(stream.chunks)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert body.closed


@pytest.mark.parametrize(
    "response",
    [httpx.Response(404, json={"error": "not_found"}), httpx.Response(400, json=NO_SUCH_KEY)],
    ids=["404", "400-NoSuchKey"],
)
async def test_a_missing_object_cannot_be_streamed(response: httpx.Response) -> None:
    client, _ = storage(lambda _: response)
    with pytest.raises(ObjectNotFound):
        await client.open_stream(BUCKET, NAME)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"statusCode": "400"}),
        httpx.Response(500),
        httpx.Response(302, headers={"Location": "https://ailleurs.example/x"}),
        httpx.Response(200, content=b"x", headers={"Content-Encoding": "gzip"}),
    ],
    ids=["400", "500", "redirection", "compressed"],
)
async def test_any_other_answer_to_a_stream_is_unavailable(response: httpx.Response) -> None:
    client, sent = storage(lambda _: response)
    with pytest.raises(StorageUnavailable) as raised:
        await client.open_stream(BUCKET, NAME)
    assert KEY not in str(raised.value)
    assert len(sent) == 1  # une redirection n'est pas suivie : la clé ne part pas ailleurs


async def test_an_error_answer_cut_while_it_is_read_is_unavailable() -> None:
    body = ObservedBody([b'{"code":', b'"NoSuchKey"}'], breaks_after=1)
    client, _ = storage(lambda _: httpx.Response(400, stream=body))
    with pytest.raises(StorageUnavailable):
        await client.open_stream(BUCKET, NAME)
    assert body.closed


async def test_an_unreachable_storage_cannot_stream_and_never_names_the_object() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refusée", request=request)

    client, _ = storage(fail)
    with pytest.raises(StorageUnavailable) as raised:
        await client.open_stream(BUCKET, NAME)
    assert NAME not in str(raised.value)


@pytest.mark.parametrize(
    "name", ["../autre/x.jpg", "a/./x.jpg", "a//x.jpg", "/a/x.jpg", "a/x.jpg/", "a/..", ""]
)
async def test_a_name_that_would_leave_its_bucket_is_never_sent(name: str) -> None:
    client, sent = storage(answer(content=b"x"))
    with pytest.raises(ObjectNotFound):
        await client.open_stream(BUCKET, name)
    assert sent == []


@pytest.mark.parametrize("bucket", ["", ".", ".."])
async def test_a_bucket_that_is_not_a_segment_is_never_sent(bucket: str) -> None:
    client, sent = storage(answer(content=b"x"))
    with pytest.raises(ObjectNotFound):
        await client.open_stream(bucket, NAME)
    assert sent == []


async def test_a_bucket_is_encoded_as_a_single_segment() -> None:
    client, sent = storage(answer(content=b"x"))
    await read_all((await client.open_stream("seau/../autre", "a/x.jpg")).chunks)
    assert sent[0].url.raw_path == b"/storage/v1/object/authenticated/seau%2F..%2Fautre/a/x.jpg"


async def test_without_address_or_key_no_stream_is_sent() -> None:
    with pytest.raises(StorageUnavailable):
        await Storage(None, None).open_stream(BUCKET, NAME)
