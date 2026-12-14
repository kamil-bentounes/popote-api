"""Le stockage de Supabase : poser, lire et retirer l'image d'une recette (securite.md § 6.2).

Deux seaux, choisis par le chemin, jamais par l'appelant :
- `<foyer>/<fichier>` dans `photos-des-plats` (public, 0121) : la photo du plat, que l'ancienne appli charge
  encore par son adresse publique (`image_url`) jusqu'à la fermeture ;
- `catalogue/<fichier>` dans `images-des-sites` (privé, 0269) : l'image d'un site, copiée par le relais.

Une image se lit entière, bornée à 2 Mio ; `infra/stockage.py`, lui, lit en flux un objet de l'export, de
n'importe quel seau. Calqué sur `infra/auth_admin.py` : la clé secrète dans `apikey` seul, délais finis,
aucune reprise, redirections refusées (la clé ne suit pas un `Location`), mandataires du poste ignorés,
réponse bornée. Un objet absent se lit `None` et se retire sans erreur ; toute autre réponse lève
`StorageUnavailable`, dont le texte ne porte que le statut.
"""

import asyncio
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

import httpx
from pydantic import SecretStr

from popote_api.config import Settings, est_valeur_d_en_tete

CONNECT_TIMEOUT_S: Final = 3.0
READ_TIMEOUT_S: Final = 10.0
# Les délais d'httpx valent par étape : un serveur qui goutte à goutte les relancerait sans fin.
TOTAL_TIMEOUT_S: Final = 15.0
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


class Bucket(StrEnum):
    DISH_PHOTOS = "photos-des-plats"
    SITE_IMAGES = "images-des-sites"


class StorageUnavailable(Exception):
    """Le stockage n'a pas fait l'opération : non configuré, injoignable, trop lent ou en erreur. Rend 503."""


@dataclass(frozen=True)
class StoredImage:
    content: bytes
    media_type: str


def bucket_of(path: str) -> Bucket:
    return Bucket.SITE_IMAGES if path.startswith(SITE_FOLDER) else Bucket.DISH_PHOTOS


def _object_address(path: str) -> str:
    """`<seau>/<chemin>`. Un chemin qui n'est pas un nom d'objet n'entre jamais dans une adresse."""
    if len(path) > MAX_PATH_LENGTH or ".." in path or not OBJECT_PATH.fullmatch(path):
        raise ValueError("Ce chemin n'est pas un nom d'objet du stockage.")
    return f"{bucket_of(path)}/{path}"


class Storage:
    """Les trois opérations sur un objet. Sans état partagé : un client HTTP par appel, comme `AuthAdmin`."""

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

    async def _call(
        self, method: str, path: str, *, content: bytes | None = None, headers: dict[str, str] | None = None
    ) -> "_Answer":
        address = _object_address(path)
        if self._url is None or self._key is None:
            raise StorageUnavailable("Le stockage n'est pas configuré.")
        timeouts = httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S, pool=CONNECT_TIMEOUT_S)
        sent_headers = {"apikey": self._key.get_secret_value(), "Accept-Encoding": "identity"} | (
            headers or {}
        )
        try:
            async with asyncio.timeout(TOTAL_TIMEOUT_S):
                # trust_env=False : ni HTTP(S)_PROXY ni SSL_CERT_* du poste ne détournent la clé secrète.
                async with httpx.AsyncClient(
                    timeout=timeouts, transport=self._transport, follow_redirects=False, trust_env=False
                ) as client:
                    async with client.stream(
                        method,
                        f"{self._url}/storage/v1/object/{address}",
                        content=content,
                        headers=sent_headers,
                    ) as response:
                        media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                        return _Answer(response.status_code, await _read_bounded(response), media_type)
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as error:
            raise StorageUnavailable("Le stockage est injoignable ou trop lent.") from error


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
        if self.status == httpx.codes.NOT_FOUND:
            return True
        if self.status != httpx.codes.BAD_REQUEST:
            return False
        try:
            content = json.loads(self.body)
        except (ValueError, RecursionError):
            return False
        return isinstance(content, dict) and content.get("code") == MISSING_OBJECT_CODE


async def _read_bounded(response: httpx.Response) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > MAX_OBJECT_BYTES:
            raise StorageUnavailable(f"Le stockage a rendu un objet trop gros (HTTP {response.status_code}).")
    return bytes(body)


def create_storage(settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> Storage:
    """Le client de l'application. Non configuré (adresse ou clé absente) : 503 à chaque usage."""
    if settings.supabase_url is None or settings.supabase_secret_key is None:
        return Storage(None, None, transport=transport)
    return Storage(str(settings.supabase_url).rstrip("/"), settings.supabase_secret_key, transport=transport)
