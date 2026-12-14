"""Le seul client du stockage de Supabase (securite.md § 6.2), avec deux usages.

L'image d'une recette se pose, se lit entière (bornée à 2 Mio) et se retire. Deux seaux, choisis par le
chemin, jamais par l'appelant :
- `<foyer>/<fichier>` dans `photos-des-plats` (public, 0121) : la photo du plat, que l'ancienne appli charge
  encore par son adresse publique (`image_url`) jusqu'à la fermeture ;
- `catalogue/<fichier>` dans `images-des-sites` (privé, 0269) : l'image d'un site, copiée par le relais.
Un objet absent se lit `None` et se retire sans erreur.

Un objet de l'export (0.4ter F10b) se lit en flux, de n'importe quel seau, par morceaux de 64 Kio : il
n'est jamais tout en mémoire. La route a déjà vérifié en base, dans le contexte de la personne, que l'objet
est à elle (`public.mon_export_photo`) ; ici, un nom qui sortirait de son seau (`..`, `.`, segment vide) ne
part jamais.

Calqué sur `infra/auth_admin.py` : la clé secrète dans `apikey` seul, délais finis, aucune reprise,
redirections refusées (la clé ne suit pas un `Location`), mandataires du poste ignorés, aucune compression.
Les erreurs ne portent que le statut : ni la clé, ni le nom de l'objet.
"""

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from popote_api.config import Settings, est_valeur_d_en_tete

journal = logging.getLogger(__name__)

CONNECT_TIMEOUT_S: Final = 3.0
READ_TIMEOUT_S: Final = 10.0
# Les délais d'httpx valent par étape : un serveur qui goutte à goutte les relancerait sans fin.
TOTAL_TIMEOUT_S: Final = 15.0
# Un flux, jusqu'aux en-têtes de la réponse : bien en deçà des 25 s de la requête, qui couvrent sa suite.
STREAM_OPEN_TIMEOUT_S: Final = 12.0
CHUNK_SIZE: Final = 64 * 1024
MAX_OBJECT_BYTES: Final = 2 * 1024 * 1024  # la limite des deux seaux
IMAGE_TYPES: Final = frozenset({"image/jpeg", "image/png", "image/webp"})
# La même forme que la contrainte de `recipe.image_path` (0269) : un dossier, un nom de fichier.
OBJECT_PATH: Final = re.compile(
    r"(catalogue|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/[A-Za-z0-9_-][A-Za-z0-9._-]*"
)
MAX_PATH_LENGTH: Final = 200
SITE_FOLDER: Final = "catalogue/"
# Une version du stockage dit l'objet absent en `404`, une autre en `400` avec ce code.
MISSING_OBJECT_CODE: Final = "NoSuchKey"
FORBIDDEN_SEGMENTS: Final = frozenset({"", ".", ".."})


class Bucket(StrEnum):
    DISH_PHOTOS = "photos-des-plats"
    SITE_IMAGES = "images-des-sites"


class StorageError(Exception):
    """Base des erreurs du stockage. Le texte n'en contient ni la clé ni le nom de l'objet."""


class StorageUnavailable(StorageError):
    """Le stockage n'a pas fait l'opération : non configuré, injoignable, trop lent ou en erreur. Rend 503."""


class ObjectNotFound(StorageError):
    """Le stockage n'a pas l'objet à lire en flux, ou son nom ne désigne pas un objet de son seau."""


class StreamInterrupted(StorageError):
    """Le flux s'est coupé après les en-têtes : la réponse est déjà partie, elle ne peut que s'interrompre."""


@dataclass(frozen=True)
class StoredImage:
    content: bytes
    media_type: str


@dataclass(frozen=True, slots=True)
class Stream:
    """Un objet ouvert : sa taille si le stockage la donne, ses morceaux, et de quoi tout fermer.

    `close` se rappelle sans risque ; il libère la connexion même si les morceaux n'ont jamais été lus
    (le client est parti avant le premier octet).
    """

    size: int | None
    chunks: AsyncGenerator[bytes]
    _resources: AsyncExitStack

    async def close(self) -> None:
        await self.chunks.aclose()
        await self._resources.aclose()


def bucket_of(path: str) -> Bucket:
    return Bucket.SITE_IMAGES if path.startswith(SITE_FOLDER) else Bucket.DISH_PHOTOS


def _object_address(path: str) -> str:
    """`<seau>/<chemin>`. Un chemin qui n'est pas un nom d'objet n'entre jamais dans une adresse."""
    if len(path) > MAX_PATH_LENGTH or ".." in path or not OBJECT_PATH.fullmatch(path):
        raise ValueError("Ce chemin n'est pas un nom d'objet du stockage.")
    return f"{bucket_of(path)}/{path}"


class Storage:
    """Sans état partagé : un client HTTP par appel (par flux, fermé avec lui), comme `AuthAdmin`.

    Non configuré (`url` ou `key` à `None`), chaque appel lève `StorageUnavailable` sans rien envoyer.
    """

    def __init__(
        self, url: str | None, key: SecretStr | None, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        if key is not None and not est_valeur_d_en_tete(key.get_secret_value()):
            # Sinon h11 recopierait la clé dans son message d'erreur, et ce message finirait au journal.
            raise ValueError("Clé du stockage non transmissible dans un en-tête.")
        self._url = url
        self._key = key
        self._transport = transport

    @property
    def configured(self) -> bool:
        return self._url is not None and self._key is not None

    def __repr__(self) -> str:
        return f"Storage(configured={self.configured})"

    def public_url(self, path: str) -> str:
        """L'adresse publique d'une photo de plat : celle que l'ancienne appli lit dans `image_url`."""
        address = _object_address(path)
        if bucket_of(path) is not Bucket.DISH_PHOTOS:
            raise ValueError("Une image de site n'a pas d'adresse publique.")
        if self._url is None:
            raise StorageUnavailable("Le stockage n'est pas configuré.")
        return f"{self._url}/storage/v1/object/public/{address}"

    def dish_photo_path(self, url: str) -> str | None:
        """Le chemin de la photo de plat dont `url` est l'adresse publique ; `None` pour une autre adresse."""
        if self._url is None:
            return None
        path = url.removeprefix(f"{self._url}/storage/v1/object/public/{Bucket.DISH_PHOTOS}/")
        if path == url or bucket_of(path) is not Bucket.DISH_PHOTOS:
            return None
        try:
            _object_address(path)
        except ValueError:
            return None
        return path

    async def put(self, path: str, content: bytes, media_type: str) -> None:
        """Pose un objet neuf ; un objet déjà là n'est jamais remplacé (`x-upsert: false`)."""
        answer = await self._call(
            "POST", path, content=content, headers={"Content-Type": media_type, "x-upsert": "false"}
        )
        if not answer.succeeded:
            raise StorageUnavailable(f"Le stockage a refusé l'objet (HTTP {answer.status}).")

    async def get(self, path: str) -> StoredImage | None:
        answer = await self._call("GET", path)
        if answer.missing:
            return None
        if answer.status != httpx.codes.OK or answer.media_type not in IMAGE_TYPES:
            raise StorageUnavailable(f"Le stockage n'a pas rendu une image (HTTP {answer.status}).")
        return StoredImage(answer.body, answer.media_type)

    async def delete(self, path: str) -> None:
        """Retire un objet ; déjà absent vaut succès."""
        answer = await self._call("DELETE", path)
        if not (answer.succeeded or answer.missing):
            raise StorageUnavailable(f"Le stockage n'a pas retiré l'objet (HTTP {answer.status}).")

    async def open_stream(self, bucket: str, name: str) -> Stream:
        """Ouvre l'objet `name` du seau `bucket`. Lève `ObjectNotFound` ou `StorageUnavailable`."""
        object_path = _stream_path(bucket, name)
        url, key = self._configuration()
        async with AsyncExitStack() as resources:
            try:
                async with asyncio.timeout(STREAM_OPEN_TIMEOUT_S):
                    client = await resources.enter_async_context(self._client())
                    response = await resources.enter_async_context(
                        client.stream("GET", url + object_path, headers=_headers(key))
                    )
                    missing = response.status_code != httpx.codes.OK and await _says_missing(response)
            except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as error:
                raise StorageUnavailable("Le stockage est injoignable ou trop lent.") from error
            if missing:
                raise ObjectNotFound("Le stockage n'a pas cet objet.")
            if response.status_code != httpx.codes.OK:
                raise StorageUnavailable(f"Le stockage a répondu HTTP {response.status_code}.")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise StorageUnavailable("Le stockage a compressé l'objet sans qu'on le demande.")
            # À partir d'ici, c'est le flux qui ferme la connexion.
            owned = resources.pop_all()
            return Stream(_size(response), _chunks(response, owned), owned)

    async def _call(
        self, method: str, path: str, *, content: bytes | None = None, headers: dict[str, str] | None = None
    ) -> "_Answer":
        address = _object_address(path)
        url, key = self._configuration()
        try:
            async with asyncio.timeout(TOTAL_TIMEOUT_S):
                async with self._client() as client:
                    async with client.stream(
                        method,
                        f"{url}/storage/v1/object/{address}",
                        content=content,
                        headers=_headers(key) | (headers or {}),
                    ) as response:
                        media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                        return _Answer(response.status_code, await _read_bounded(response), media_type)
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as error:
            raise StorageUnavailable("Le stockage est injoignable ou trop lent.") from error

    def _configuration(self) -> tuple[str, SecretStr]:
        if self._url is None or self._key is None:
            raise StorageUnavailable("Le stockage n'est pas configuré.")
        return self._url, self._key

    def _client(self) -> httpx.AsyncClient:
        timeouts = httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S, pool=CONNECT_TIMEOUT_S)
        # trust_env=False : ni HTTP(S)_PROXY ni SSL_CERT_* du poste ne détournent la clé secrète.
        return httpx.AsyncClient(
            timeout=timeouts, transport=self._transport, follow_redirects=False, trust_env=False
        )


def _headers(key: SecretStr) -> dict[str, str]:
    return {"apikey": key.get_secret_value(), "Accept-Encoding": "identity"}


@dataclass(frozen=True)
class _Answer:
    status: int
    body: bytes
    media_type: str

    @property
    def succeeded(self) -> bool:
        return httpx.codes.is_success(self.status)

    @property
    def missing(self) -> bool:
        return _is_missing(self.status, self.body)


def _is_missing(status: int, body: bytes) -> bool:
    if status == httpx.codes.NOT_FOUND:
        return True
    if status != httpx.codes.BAD_REQUEST:
        return False
    try:
        content = json.loads(body)
    except (ValueError, RecursionError):
        return False
    return isinstance(content, dict) and content.get("code") == MISSING_OBJECT_CODE


async def _says_missing(response: httpx.Response) -> bool:
    """Une réponse d'erreur dit-elle l'objet absent ? Son corps n'est lu (borné) que pour un `400`."""
    if response.status_code != httpx.codes.BAD_REQUEST:
        return response.status_code == httpx.codes.NOT_FOUND
    return _is_missing(response.status_code, await _read_bounded(response))


async def _read_bounded(response: httpx.Response) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > MAX_OBJECT_BYTES:
            raise StorageUnavailable(f"Le stockage a rendu un objet trop gros (HTTP {response.status_code}).")
    return bytes(body)


def _stream_path(bucket: str, name: str) -> str:
    """Le chemin d'un objet lu en flux : le seau en un seul segment, le nom segment par segment, encodés."""
    segments = name.split("/")
    if not bucket or any(segment in FORBIDDEN_SEGMENTS for segment in segments):
        raise ObjectNotFound("Ce nom ne désigne pas un objet de son seau.")
    return "/".join(
        ["/storage/v1/object/authenticated", quote(bucket, safe=""), *(quote(s, safe="") for s in segments)]
    )


async def _chunks(response: httpx.Response, resources: AsyncExitStack) -> AsyncGenerator[bytes]:
    async with resources:
        try:
            async for chunk in response.aiter_bytes(CHUNK_SIZE):
                yield chunk
        except httpx.HTTPError as error:
            journal.warning("Lecture d'un objet du stockage interrompue : %s", type(error).__name__)
            raise StreamInterrupted("Le flux du stockage s'est coupé.") from None


def _size(response: httpx.Response) -> int | None:
    value = response.headers.get("Content-Length", "")
    return int(value) if value.isascii() and value.isdigit() else None


def create_storage(settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> Storage:
    """Le client de l'application. Non configuré (adresse ou clé absente) : 503 à chaque usage."""
    if settings.supabase_url is None or settings.supabase_secret_key is None:
        return Storage(None, None, transport=transport)
    # `AnyHttpUrl` écrit l'adresse avec une barre finale ; le chemin des objets commence par la sienne.
    return Storage(str(settings.supabase_url).rstrip("/"), settings.supabase_secret_key, transport=transport)
