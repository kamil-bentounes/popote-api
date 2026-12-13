"""L'image d'un signalement : bornée avant tout décodage, première image seule, réencodée à partir des pixels.

Le type vient du contenu, jamais du nom ni de l'en-tête. Rien de ce qui a été reçu ne survit tel quel : ni
métadonnée (EXIF, profil ICC, blocs de texte, commentaire), ni image suivante d'un PNG animé ou d'un JPEG à
plusieurs vues.
"""

from dataclasses import dataclass
from io import BytesIO
from typing import Final, Literal

from PIL import ExifTags, Image

from popote_api.infra.photos import DECODING_ERRORS, MAX_JPEG_SCANS, START_OF_SCAN, UPRIGHT_TRANSPOSITIONS

MAX_BYTES: Final = 2 * 1024 * 1024
MAX_PIXELS: Final = 16_000_000
LONGEST_SIDE: Final = 2048
JPEG_QUALITY: Final = 85

MediaType = Literal["image/jpeg", "image/png"]


class InvalidImageError(ValueError):
    """Ni un JPEG ni un PNG lisible dans les bornes, ou trop lourd une fois réencodé."""


class ImageTooHeavyError(ValueError):
    """Plus de `MAX_BYTES` reçus."""


@dataclass(frozen=True)
class CleanImage:
    content: bytes
    media_type: MediaType


def reencode(received: bytes) -> CleanImage:
    """Contrôle la taille, puis les pixels annoncés et les passes JPEG avant `load()`, puis réencode."""
    if len(received) > MAX_BYTES:
        raise ImageTooHeavyError
    try:
        with Image.open(BytesIO(received), formats=("JPEG", "PNG")) as image:
            width, height = image.size
            if width * height > MAX_PIXELS:
                raise InvalidImageError
            is_png = image.format == "PNG"  # un JPEG à plusieurs vues se dit `MPO` : il redevient un JPEG
            if not is_png and received.count(START_OF_SCAN) > MAX_JPEG_SCANS:
                raise InvalidImageError
            orientation = image.getexif().get(ExifTags.Base.Orientation, 1)
            # `convert` charge l'image en cours, la première d'une animation : les suivantes ne sont
            # jamais lues.
            pixels = image.convert("RGBA" if is_png else "RGB")
    except DECODING_ERRORS as error:
        raise InvalidImageError from error
    if (transposition := UPRIGHT_TRANSPOSITIONS.get(orientation)) is not None:
        pixels = pixels.transpose(transposition)
    pixels.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
    # Une image neuve n'hérite de rien : l'encodeur JPEG reprendrait de lui-même `info["comment"]`.
    clean = Image.frombytes(pixels.mode, pixels.size, pixels.tobytes())
    output = BytesIO()
    if is_png:
        clean.save(output, format="PNG", optimize=True)
    else:
        clean.save(output, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    if output.tell() > MAX_BYTES:
        raise InvalidImageError
    return CleanImage(output.getvalue(), "image/png" if is_png else "image/jpeg")
