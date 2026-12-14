"""Les photos d'une lecture : lues par flux en mémoire, ré-encodées en JPEG sans métadonnées, jamais écrites.

Le corps entier est déjà borné par `limites.TailleMax` (8 Mio sur ces chemins). Ici, chaque photo est bornée
pendant la lecture, avant tout décodage ; le type annoncé d'une partie est ignoré : seule la signature compte.
"""

import asyncio
import hashlib
import math
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import StrEnum
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import ExifTags, Image
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.requests import ClientDisconnect, Request

if TYPE_CHECKING:
    from python_multipart.multipart import MultipartCallbacks

MAX_PHOTOS = 3
PHOTO_MAX_BYTES = 4 * 1024 * 1024
TEXT_FIELD_MAX_BYTES = 256
PHOTO_FIELD = "photo"
MAX_PIXELS = 25_000_000
LONGEST_SIDE = 1600
JPEG_QUALITY = 85
ACCEPTED_FORMATS = ("JPEG", "PNG", "WEBP")
MAX_BOUNDARY_LENGTH = 70  # RFC 2046 § 5.1.1
# Chaque passe d'un JPEG progressif parcourt toute l'image ; les encodeurs en écrivent une dizaine.
MAX_JPEG_SCANS = 100
START_OF_SCAN = b"\xff\xda"
# Un décodage garde jusqu'à 200 Mo (coefficients d'un JPEG progressif de 25 Mpx) et continue après un
# délai dépassé, un fil ne s'annulant pas : deux à la fois au plus, les autres attendent leur tour. Les images
# des signalements passent par le même réservoir.
MAX_CONCURRENT_DECODINGS = 2
# Ce que Pillow lève sur un fichier hostile ou abîmé ; `DecompressionBombError` n'hérite d'aucune d'elles.
DECODING_ERRORS = (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError)
DECODING_POOL = ThreadPoolExecutor(MAX_CONCURRENT_DECODINGS, thread_name_prefix="photos")
# Le redressement de chaque orientation EXIF, comme `ImageOps.exif_transpose`, qui réécrit en plus l'EXIF
# et lève alors sur une entrée mal typée : on n'en garde rien, on ne fait que tourner l'image.
UPRIGHT_TRANSPOSITIONS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


class Refusal(StrEnum):
    MALFORMED = "malformed"
    TOO_MANY = "too_many"
    TOO_LARGE = "too_large"
    NO_PHOTO = "no_photo"
    INVALID_FIELD = "invalid_field"
    UNREADABLE = "unreadable"


class PhotoRefused(Exception):
    """Le formulaire ou une de ses photos est refusé ; `errors.installe` en fait un problème HTTP."""

    def __init__(self, reason: Refusal, max_photos: int = MAX_PHOTOS) -> None:
        super().__init__(reason.value)
        self.reason = reason
        # Combien la route en lit : le refus dit combien en envoyer.
        self.max_photos = max_photos


@dataclass(frozen=True)
class PreparedPhoto:
    """Un JPEG neuf issu de `prepare` : le seul type qu'on transmet au modèle."""

    jpeg: bytes

    @property
    def fingerprint(self) -> str:
        """La clé du cache de résultats : prise sur le JPEG neuf, elle ignore les métadonnées retirées."""
        return hashlib.sha256(self.jpeg).hexdigest()


@dataclass(frozen=True)
class PhotoForm:
    fields: Mapping[str, str]
    photos: tuple[PreparedPhoto, ...]


def prepare(content: bytes) -> PreparedPhoto:
    """Décode une photo JPEG, PNG ou WEBP, la redresse, la réduit et la ré-encode sans aucune métadonnée.

    La taille annoncée et le nombre de passes JPEG sont contrôlés avant tout décodage : une bombe est refusée
    sans être allouée.
    """
    try:
        with Image.open(BytesIO(content), formats=ACCEPTED_FORMATS) as image:
            width, height = image.size
            if width * height > MAX_PIXELS:
                raise PhotoRefused(Refusal.UNREADABLE)
            # Compte large : un 0xFFDA ne peut apparaître dans les données d'une passe, seulement dans un
            # segment de métadonnées, ce qui refuserait au pire une photo improbable.
            if image.format in {"JPEG", "MPO"} and content.count(START_OF_SCAN) > MAX_JPEG_SCANS:
                raise PhotoRefused(Refusal.UNREADABLE)
            image.draft("RGB", _fitted_size(width, height))
            orientation = image.getexif().get(ExifTags.Base.Orientation, 1)
            upright = image.convert("RGB")
    except DECODING_ERRORS as error:
        raise PhotoRefused(Refusal.UNREADABLE) from error
    if (transposition := UPRIGHT_TRANSPOSITIONS.get(orientation)) is not None:
        upright = upright.transpose(transposition)
    upright.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
    # L'encodeur JPEG reprend de lui-même `info["comment"]` : une image neuve n'hérite d'aucune métadonnée.
    clean = Image.frombytes("RGB", upright.size, upright.tobytes())
    output = BytesIO()
    clean.save(output, format="JPEG", quality=JPEG_QUALITY)
    return PreparedPhoto(output.getvalue())


def _fitted_size(width: int, height: int) -> tuple[int, int]:
    """La taille visée dans le carré de `LONGEST_SIDE`, proportions gardées : un JPEG s'y décode réduit."""
    scale = min(1.0, LONGEST_SIDE / max(width, height, 1))
    return math.ceil(width * scale), math.ceil(height * scale)


async def read_photo_form(
    request: Request, text_fields: frozenset[str], max_photos: int = MAX_PHOTOS
) -> PhotoForm:
    """Lit un `multipart/form-data` (1 à `max_photos` photos, champs `text_fields`) et prépare les photos.

    Les parties vont dans des tampons en mémoire (jamais `UploadFile`, qui déborde sur le disque au-delà
    de 1 Mio). Une photo de trop ou trop grosse est refusée dès qu'elle se présente, avant tout décodage.
    """
    parser_state = _FormState(text_fields, max_photos)
    parser = MultipartParser(_boundary(request), parser_state.callbacks())
    try:
        async for chunk in request.stream():
            parser.write(chunk)
        parser.finalize()
    except (MultipartParseError, ClientDisconnect) as error:
        raise PhotoRefused(Refusal.MALFORMED) from error
    if not parser_state.ended:
        raise PhotoRefused(Refusal.MALFORMED)
    if not parser_state.photos:
        raise PhotoRefused(Refusal.NO_PHOTO)
    loop = asyncio.get_running_loop()
    prepared = []
    for photo in parser_state.photos:
        prepared.append(await loop.run_in_executor(DECODING_POOL, prepare, photo.getvalue()))
        photo.close()
    return PhotoForm(fields=parser_state.fields, photos=tuple(prepared))


def _boundary(request: Request) -> bytes:
    media_type, options = parse_options_header(request.headers.get("content-type", ""))
    boundary = options.get(b"boundary", b"")
    if media_type != b"multipart/form-data" or not 0 < len(boundary) <= MAX_BOUNDARY_LENGTH:
        raise PhotoRefused(Refusal.MALFORMED)
    return boundary


@dataclass
class _FormState:
    """Ce que les rappels de `MultipartParser` ont lu, partie après partie."""

    text_fields: frozenset[str]
    max_photos: int
    fields: dict[str, str] = field(default_factory=dict)
    photos: list[BytesIO] = field(default_factory=list)
    ended: bool = False
    _header_name: bytearray = field(default_factory=bytearray)
    _header_value: bytearray = field(default_factory=bytearray)
    _disposition: bytes = b""
    _target: BytesIO = field(default_factory=BytesIO)
    _limit: int = 0
    _text_name: str | None = None

    def callbacks(self) -> "MultipartCallbacks":
        return {
            "on_part_begin": self._on_part_begin,
            "on_header_field": self._on_header_field,
            "on_header_value": self._on_header_value,
            "on_header_end": self._on_header_end,
            "on_headers_finished": self._on_headers_finished,
            "on_part_data": self._on_part_data,
            "on_part_end": self._on_part_end,
            "on_end": self._on_end,
        }

    def _on_part_begin(self) -> None:
        self._disposition = b""

    def _on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_name += data[start:end]

    def _on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value += data[start:end]

    def _on_header_end(self) -> None:
        if self._header_name.lower() == b"content-disposition":
            self._disposition = bytes(self._header_value)
        self._header_name.clear()
        self._header_value.clear()

    def _on_headers_finished(self) -> None:
        disposition, options = parse_options_header(self._disposition)
        name = options.get(b"name")
        if disposition != b"form-data" or name is None:
            raise PhotoRefused(Refusal.MALFORMED)
        self._target = BytesIO()
        if name == PHOTO_FIELD.encode():
            if len(self.photos) == self.max_photos:
                raise PhotoRefused(Refusal.TOO_MANY, self.max_photos)
            self.photos.append(self._target)
            self._limit, self._text_name = PHOTO_MAX_BYTES, None
            return
        text_name = name.decode("latin-1")
        if text_name not in self.text_fields or text_name in self.fields:
            raise PhotoRefused(Refusal.INVALID_FIELD)
        self._limit, self._text_name = TEXT_FIELD_MAX_BYTES, text_name

    def _on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._target.tell() + end - start > self._limit:
            raise PhotoRefused(Refusal.TOO_LARGE if self._text_name is None else Refusal.INVALID_FIELD)
        self._target.write(data[start:end])

    def _on_part_end(self) -> None:
        if self._text_name is None:
            return
        try:
            self.fields[self._text_name] = self._target.getvalue().decode("utf-8")
        except UnicodeDecodeError as error:
            raise PhotoRefused(Refusal.INVALID_FIELD) from error

    def _on_end(self) -> None:
        self.ended = True
