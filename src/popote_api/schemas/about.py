"""`GET /about` : la version de l'API qui répond et les dernières nouveautés."""

from datetime import date

from pydantic import Field

from popote_api.schemas.base import Sortie


class AboutNews(Sortie):
    id: str
    date: date
    text: str


class About(Sortie):
    api_version: str = Field(description="L'empreinte de la construction qui tourne (`POPOTE_VERSION`).")
    news: list[AboutNews] = Field(
        description="Trois nouveautés au plus, la plus récente d'abord.", max_length=3
    )
