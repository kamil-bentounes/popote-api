"""`GET /me/data-contents` (E-A2) : ce que contient le téléchargement, en codes que le front traduit."""

from pydantic import Field

from popote_api.domain.export_registry import HouseholdContent, PersonalContent
from popote_api.schemas.base import Sortie


class DataContents(Sortie):
    personal: list[PersonalContent] = Field(description="Ce qui est à la personne : ses seules lignes.")
    household: list[HouseholdContent] = Field(
        description="Ce qui est au foyer : tout le foyer, y compris les repas et les objectifs de l'autre."
    )
    never_other: list[PersonalContent] = Field(
        description="Ce qui, de l'autre membre, ne sort jamais : il ne le lit pas non plus dans l'appli."
    )
