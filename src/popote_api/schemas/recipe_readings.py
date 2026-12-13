"""Le corps de `POST /recipe-readings`, le champ du formulaire de `POST /recipe-photo-readings` et leur
réponse (spec Cuisiner § 8.2)."""

from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field

from popote_api.infra.link_reading import MAX_URL_LENGTH
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.recipe_drafts import TEXT

TEXT_MIN: Final = 40
TEXT_MAX: Final = 24_000

DraftId = Annotated[
    UUID,
    Field(description="Le brouillon, tiré par le client : le rejouer rend le même brouillon, sans relire."),
]


class TextReading(Entree):
    id: DraftId
    kind: Literal["text", "dictation"] = Field(
        description="`dictation` : ce que la dictée a transcrit, lu comme un texte collé."
    )
    text: str = Field(min_length=TEXT_MIN, max_length=TEXT_MAX, pattern=TEXT)


class LinkReading(Entree):
    id: DraftId
    kind: Literal["link"]
    url: str = Field(
        min_length=1,
        max_length=MAX_URL_LENGTH,
        description="Une adresse `https` publique ; une page qui publie sa recette se lit sans modèle.",
    )


RecipeReading = Annotated[TextReading | LinkReading, Field(discriminator="kind")]


class PhotoReading(Entree):
    """Le champ texte du formulaire ; ses photos se lisent par flux (`infra.photos.read_photo_form`)."""

    id: DraftId


class ReadingResult(Sortie):
    draft_id: UUID = Field(description="Le brouillon lu : `GET /recipe-drafts/{id}`.")
