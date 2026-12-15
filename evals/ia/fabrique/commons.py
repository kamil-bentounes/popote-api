"""Les photos de Wikimedia Commons des jeux d'image (plan des évaluations, § 2 et I15c) : choisies par une
requête sur leur licence, puis relues une à une par nous ; le dépôt garde leur titre, leur auteur, leur
licence et l'empreinte du fichier relu, jamais la photo.

Une photo se télécharge entière, se compare à son empreinte (un fichier remplacé sur Commons n'est plus celui
qu'on a étiqueté) puis se réduit ici, à l'identique d'une fois sur l'autre. L'API ne demande pas de clé, mais
un agent qui se nomme et des appels espacés : `off.py` les fait déjà.
"""

import hashlib
import html
import io
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final

import off
from PIL import Image, ImageOps

from popote_api.infra.photos import LONGEST_SIDE

API: Final = "https://commons.wikimedia.org/w/api.php"
# Le nom court de Commons, puis celui d'`ATTRIBUTIONS.md`. Jamais NC ni ND (plan, § 2), ni une licence
# transposée à un pays, dont les clauses changent : un jeu doit pouvoir servir et se dériver sans demander.
LICENSES: Final[Mapping[str, str]] = {
    "CC0": "CC0 1.0",
    "CC BY 2.0": "CC BY 2.0",
    "CC BY 3.0": "CC BY 3.0",
    "CC BY 4.0": "CC BY 4.0",
    "CC BY-SA 2.0": "CC BY-SA 2.0",
    "CC BY-SA 3.0": "CC BY-SA 3.0",
    "CC BY-SA 4.0": "CC BY-SA 4.0",
}
# Une photo plus petite mesurerait la photo, pas le modèle.
MIN_SIDE: Final = 720
_QUALITY: Final = 85
_PAGE_SIZE: Final = "50"
_TAGS: Final = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class Photo:
    title: str
    author: str
    license: str
    page: str
    url: str
    sha1: str


def candidates(category: str) -> Iterator[Photo]:
    """Les JPEG de la catégorie sous une licence admise, assez grands et d'un auteur nommé, dans l'ordre de
    leur titre ; chacun reste à relire avant d'entrer dans un jeu."""
    parameters = {
        "action": "query",
        "format": "json",
        "generator": "categorymembers",
        "gcmtitle": f"Category:{category}",
        "gcmtype": "file",
        "gcmlimit": _PAGE_SIZE,
        "prop": "imageinfo",
        "iiprop": "url|sha1|size|mime|extmetadata",
    }
    following: dict[str, str] = {}
    while True:
        found = off.get_json(API, parameters | following)
        pages = sorted(found.get("query", {}).get("pages", {}).values(), key=lambda page: page["title"])
        yield from (photo for page in pages if (photo := photo_of(page)) is not None)
        if "continue" not in found:
            return
        following = {key: str(value) for key, value in found["continue"].items()}


def photo_of(page: Mapping[str, Any]) -> Photo | None:
    """La photo d'une page de fichier, ou `None` quand sa licence, sa taille, son format ou son auteur ne
    conviennent pas."""
    (info,) = page["imageinfo"]
    metadata = info.get("extmetadata") or {}
    license_name = LICENSES.get((metadata.get("LicenseShortName") or {}).get("value", ""))
    author = " ".join(html.unescape(_TAGS.sub("", (metadata.get("Artist") or {}).get("value", ""))).split())
    if (
        license_name is None
        or not author
        or info.get("mime") != "image/jpeg"
        or min(info.get("width", 0), info.get("height", 0)) < MIN_SIDE
    ):
        return None
    return Photo(
        title=str(page["title"]).removeprefix("File:"),
        author=author,
        license=license_name,
        page=str(info["descriptionurl"]),
        url=str(info["url"]),
        sha1=str(info["sha1"]),
    )


def download(photo: Photo) -> bytes:
    content = off.download(photo.url)
    # Wikimedia ne publie que le SHA-1 du fichier : il dit que l'octet téléchargé est celui qui a été relu,
    # il ne protège rien. semgrep, qui le refuse partout, est écarté pour cette seule ligne.
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1
    if hashlib.sha1(content, usedforsecurity=False).hexdigest() != photo.sha1:
        raise ValueError(f"{photo.title} : le fichier n'est plus celui qui a été relu")
    return reduced(content)


def reduced(content: bytes) -> bytes:
    """La photo redressée, en JPEG sans métadonnée, pas plus grande que ce que la route envoie au modèle."""
    with Image.open(io.BytesIO(content)) as image:
        upright = ImageOps.exif_transpose(image).convert("RGB")
    upright.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
    output = io.BytesIO()
    upright.save(output, "JPEG", quality=_QUALITY)
    return output.getvalue()
