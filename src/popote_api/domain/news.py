"""« Quoi de neuf » d'À propos : les nouveautés écrites à la main dans `news.json`, la plus récente d'abord.

Le fichier est lu une fois, au démarrage : un fichier invalide arrête l'application au lieu de se replier en
silence sur une liste vide. Un fichier valide peut en avoir moins de trois, ou aucune.
"""

from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints, TypeAdapter

NEWS_FILE = Path(__file__).resolve().parent.parent / "news.json"
SHOWN = 3


class News(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)]
    date: date
    text: Annotated[str, StringConstraints(min_length=1, max_length=200)]


_FILE_FORMAT = TypeAdapter(list[News])


def latest_news(path: Path) -> tuple[News, ...]:
    """Les `SHOWN` premières ; `ValueError` si le fichier est mal formé, mal trié ou répète un identifiant."""
    news = _FILE_FORMAT.validate_json(path.read_bytes())
    if any(earlier.date < later.date for earlier, later in pairwise(news)):
        raise ValueError(f"{path.name} : les nouveautés vont de la plus récente à la plus ancienne")
    if len({item.id for item in news}) != len(news):
        raise ValueError(f"{path.name} : un identifiant de nouveauté est répété")
    return tuple(news[:SHOWN])
