from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from popote_api.schemas.base import Sortie


class SectionDExport(Sortie):
    """Une section de l'export, telle que l'index l'annonce."""

    name: str = Field(description="Nom de la section, à reprendre dans `href`.")
    count: int = Field(description="Nombre d'éléments de la section au moment de l'index.")
    href: str = Field(description="Chemin de sa première page.")


class IndexDExport(Sortie):
    """L'index de l'export : ce que le client va lire, section après section."""

    sections: list[SectionDExport]
    exported_at: datetime = Field(description="Instant de l'index.")
    format_version: Literal[1] = Field(description="Version du format des éléments.")


class PageDExport(Sortie):
    """Une page d'une section : un JSON complet, lu seul, qui se redemande avec le même curseur."""

    section: str
    items: list[dict[str, Any]] = Field(
        description=(
            "Les éléments, dans l'ordre de la section. `donnees` : `{table, data}`, `data` étant la ligne "
            "de la table telle que la personne la possède ; `reglages` : `{table, data}`, un réglage par "
            "ligne ; `foyer.<table>` : la ligne telle que la personne la lit dans l'appli ; les autres "
            "sections : leurs champs, sans aucun secret."
        )
    )
    next_cursor: str | None = Field(description="Curseur de la page suivante ; `null` à la dernière.")
