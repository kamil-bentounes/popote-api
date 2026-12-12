from uuid import UUID

from popote_api.schemas.base import Sortie


class FoodReference(Sortie):
    id: UUID
    name: str


class FoodReferences(Sortie):
    """Les aliments trouvés, le nom qui commence par la recherche d'abord, puis le plus court."""

    items: list[FoodReference]
