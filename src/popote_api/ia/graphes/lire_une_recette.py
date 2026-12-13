"""Le lecteur d'une recette (spec Cuisiner § 8.2, voie R8b et R8c) : un texte collé, une dictée, une page sans
recette publiée ou de 1 à 3 photos deviennent ce que la source écrit (`domain.recipes.reading.Written`).

Un appel au nœud `cuisiner_lire` (tâche `lire_recette_texte`), donc pas de `StateGraph`. Le texte part comme
une donnée (`delimit`), en segments numérotés, ses adresses et identifiants retirés, les prénoms du foyer
remplacés par un marqueur. Le modèle n'a aucun outil et ne rend que des pointeurs (`RecipePointers`) : le
serveur ne garde que les mots qu'ils désignent dans la source.

Le texte part entier : une troncature ferait perdre une fin de recette sans le dire. Le plafond de jetons de
la tâche le refuse s'il est trop long (`InputTooLongError`), et la lecture est alors « trop grande ».

Des photos partent seules au nœud `cuisiner_lire_photo` (tâche `lire_recette_photo`), préparées par
`infra.photos` (un JPEG neuf, sans métadonnées, jamais gardé). Le serveur ne voit pas ce qu'elles écrivent :
le modèle le recopie (`CopiedRecipe`), sans outil, et ne fait que remplir un brouillon que la personne relit.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.domain.recipes.reading import (
    Excerpt,
    Failure,
    Pointers,
    StepRange,
    Written,
    segments,
    written_by_pointers,
    written_by_transcription,
)
from popote_api.ia.adaptateurs.base import Image, InputTooLongError, Message, Role, Text
from popote_api.ia.cache import CacheInput
from popote_api.ia.charge import Provenance, Pseudonyms, delimit, redact_contacts
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable
from popote_api.infra.photos import PreparedPhoto

GRAPH: Final = "lire_une_recette"
NODE: Final = "cuisiner_lire"  # sa tâche, `lire_recette_texte`, vient de `nodes` dans llm-config.yaml
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "lire.v1.md"
PHOTO_NODE: Final = "cuisiner_lire_photo"  # sa tâche, `lire_recette_photo`
PHOTO_PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "lire_photo.v1.md"
PHOTO_PROMPT_VERSION: Final = "cuisiner/lire_photo.v1"
# La lecture des photos ne passe par aucune table de correspondance : la clé du cache n'en a pas de version.
NO_TABLE: Final = "aucune"
JPEG: Final = "image/jpeg"

# Bornes larges : une recette plus grande qu'un brouillon doit passer le schéma pour que le serveur la dise
# « trop grande » ; une sortie non valide serait reprise jusqu'à l'indisponibilité.
SegmentNumber = Annotated[int, Field(ge=1)]
Words = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class PointedIngredient(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    segment: SegmentNumber
    text: Words


class PointedStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    first: SegmentNumber
    last: SegmentNumber


class RecipePointers(BaseModel):
    """Ce que le modèle peut rendre, et rien d'autre ; le serveur juge chaque valeur."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    is_recipe: bool
    title: Words | None
    servings: Annotated[int, Field(ge=1, le=20)] | None
    servings_segment: SegmentNumber | None
    ingredients: list[PointedIngredient] = Field(max_length=200)
    steps: list[PointedStep] = Field(max_length=200)


class CopiedRecipe(BaseModel):
    """Ce que le modèle recopie des photos, rien d'autre ; le serveur en lit les quantités et les durées."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    is_recipe: bool
    title: Words | None
    servings: Annotated[int, Field(ge=1, le=20)] | None
    servings_words: Words | None
    ingredients: list[Words] = Field(max_length=200)
    steps: list[Words] = Field(max_length=200)


@dataclass(frozen=True, slots=True)
class RecipeReader:
    """Le lecteur de `POST /recipe-readings` et de `POST /recipe-photo-readings` (`api.recipe_readings`)."""

    router: Structurer
    prompt: str = field(default_factory=lambda: PROMPT_PATH.read_text(encoding="utf-8"))
    photo_prompt: str = field(default_factory=lambda: PHOTO_PROMPT_PATH.read_text(encoding="utf-8"))

    async def read(
        self, text: str, *, household_id: UUID, person_id: UUID, member_names: tuple[str, ...]
    ) -> Written | Failure | Unavailable:
        source = segments(text)
        if not source:
            return Failure.ILLEGIBLE
        pseudonyms = Pseudonyms(member_names)
        numbered = "\n".join(
            f"[{number}] {pseudonyms.mask(redact_contacts(segment))}"
            for number, segment in enumerate(source, start=1)
        )
        request = Request(
            graph=GRAPH,
            node=NODE,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=self.prompt,
            messages=(Message(Role.USER, (Text(delimit(Provenance.MINE, numbered, max_chars=None)),)),),
            member_names=member_names,
        )
        try:
            outcome = await self.router.structure(request, RecipePointers)
        except InputTooLongError:
            return Failure.TOO_LARGE
        match outcome:
            case Served(value=structured) if structured.value.is_recipe:
                said = structured.value

                def restored(words: str) -> str:
                    # `delimit` a écrit chaque chevron en guillemet simple : la source les avait en chevrons.
                    return pseudonyms.unmask(words).replace("\u2039", "<")

                return written_by_pointers(
                    source,
                    Pointers(
                        title=None if said.title is None else restored(said.title),
                        servings=said.servings,
                        servings_segment=said.servings_segment,
                        ingredients=tuple(
                            Excerpt(pointed.segment, restored(pointed.text)) for pointed in said.ingredients
                        ),
                        steps=tuple(StepRange(pointed.first, pointed.last) for pointed in said.steps),
                    ),
                )
            case Served() | Declined() | Restart():
                return Failure.ILLEGIBLE
            case Unavailable() as unavailable:
                return unavailable

    async def read_photos(
        self,
        photos: tuple[PreparedPhoto, ...],
        *,
        household_id: UUID,
        person_id: UUID,
        member_names: tuple[str, ...],
    ) -> Written | Failure | Unavailable:
        request = Request(
            graph=GRAPH,
            node=PHOTO_NODE,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=self.photo_prompt,
            messages=(Message(Role.USER, tuple(Image(photo.jpeg, JPEG) for photo in photos)),),
            member_names=member_names,
        )
        try:
            outcome = await self.router.structure(request, CopiedRecipe, _photos_cache_input(photos))
        except InputTooLongError:
            return Failure.TOO_LARGE
        match outcome:
            case Served(value=structured) if structured.value.is_recipe:
                copied = structured.value
                return written_by_transcription(
                    copied.title, copied.servings, copied.servings_words, copied.ingredients, copied.steps
                )
            case Served() | Declined() | Restart():
                return Failure.ILLEGIBLE
            case Unavailable() as unavailable:
                return unavailable


def _photos_cache_input(photos: tuple[PreparedPhoto, ...]) -> CacheInput:
    """Les mêmes photos, dans le même ordre, sont la même lecture."""
    return CacheInput(
        prompt_version=PHOTO_PROMPT_VERSION,
        table_version=NO_TABLE,
        normalized_input=" ".join(photo.fingerprint for photo in photos),
    )
