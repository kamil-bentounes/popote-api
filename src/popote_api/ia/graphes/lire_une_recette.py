"""Le lecteur d'une recette (spec Cuisiner § 8.2, voie R8b) : un texte collé, une dictée ou une page sans
recette publiée devient ce que la source écrit (`domain.recipes.reading.Written`).

Un appel au nœud `cuisiner_lire` (tâche `lire_recette_texte`), donc pas de `StateGraph`. Le texte part comme
une donnée (`delimit`), en segments numérotés, ses adresses et identifiants retirés, les prénoms du foyer
remplacés par un marqueur. Le modèle n'a aucun outil et ne rend que des pointeurs (`RecipePointers`) : le
serveur ne garde que les mots qu'ils désignent dans la source. Un texte qui contient plusieurs recettes se
partage par le segment où chacune commence.

Le texte part entier : une troncature ferait perdre une fin de recette sans le dire. Le plafond de jetons de
la tâche le refuse s'il est trop long (`InputTooLongError`), et la lecture est alors « trop grande ».

Des photos (1 à 3, préparées par `infra.photos` : un JPEG neuf, sans métadonnées, jamais gardé) partent seules
sous leur consigne, à la tâche `lire_recette_photo` (classe D2). Elles n'ont pas de texte à désigner : le
modèle recopie la recette (`TranscribedRecipe`) et la personne relit le brouillon avant de le garder.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.domain.recipes.reading import (
    Excerpt,
    Failure,
    PartStart,
    Pointers,
    StepRange,
    Written,
    segments,
    written_by_pointers,
    written_by_transcription,
)
from popote_api.ia.adaptateurs.base import Image, InputTooLongError, Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit, redact_contacts
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable
from popote_api.infra.photos import PreparedPhoto

GRAPH: Final = "lire_une_recette"
NODE: Final = "cuisiner_lire"  # sa tâche, `lire_recette_texte`, vient de `nodes` dans llm-config.yaml
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "lire.v2.md"
PHOTO_NODE: Final = "cuisiner_lire_photo"
PHOTO_TASK: Final = "lire_recette_photo"
PHOTO_PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "lire_photo.v1.md"
JPEG: Final = "image/jpeg"

# Bornes larges : une recette plus grande qu'un brouillon doit passer le schéma pour que le serveur la dise
# « trop grande » ; une sortie non valide serait reprise jusqu'à l'indisponibilité.
SegmentNumber = Annotated[int, Field(ge=1)]
Words = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class SaidRecipe(BaseModel):
    """Ce que le modèle peut rendre, et rien d'autre ; le serveur juge chaque valeur."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    is_recipe: bool


class PointedIngredient(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    segment: SegmentNumber
    text: Words


class PointedStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    first: SegmentNumber
    last: SegmentNumber


class PointedPart(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Words
    first: SegmentNumber


class RecipePointers(SaidRecipe):
    title: Words | None
    servings: Annotated[int, Field(ge=1, le=20)] | None
    servings_segment: SegmentNumber | None
    ingredients: list[PointedIngredient] = Field(max_length=200)
    steps: list[PointedStep] = Field(max_length=200)
    parts: list[PointedPart] = Field(max_length=20)


class TranscribedRecipe(SaidRecipe):
    """`servings` : le nombre de parts écrit sur les photos, jamais supposé."""

    title: Words | None
    servings: Annotated[int, Field(ge=1, le=20)] | None
    ingredients: list[Words] = Field(max_length=200)
    steps: list[Words] = Field(max_length=200)


@dataclass(frozen=True, slots=True)
class RecipeReader:
    """Le lecteur de `POST /recipe-readings` (`api.recipe_readings`)."""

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
        request = Request(
            graph=GRAPH,
            node=NODE,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=self.prompt,
            messages=(source_message(source, pseudonyms),),
            member_names=member_names,
        )
        said = await self._recipe(request, RecipePointers)
        if isinstance(said, Failure | Unavailable):
            return said

        return kept(source, said, pseudonyms)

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
            task=PHOTO_TASK,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=self.photo_prompt,
            messages=(photo_message(photos),),
            member_names=member_names,
        )
        said = await self._recipe(request, TranscribedRecipe)
        if isinstance(said, Failure | Unavailable):
            return said
        return written_by_transcription(said.title, said.servings, said.ingredients, said.steps)

    async def _recipe[T: SaidRecipe](self, request: Request, schema: type[T]) -> T | Failure | Unavailable:
        """Ce que le modèle dit de la source ; ce qui n'est pas une recette est illisible."""
        try:
            outcome = await self.router.structure(request, schema)
        except InputTooLongError:
            return Failure.TOO_LARGE
        match outcome:
            case Served(value=structured) if structured.value.is_recipe:
                return structured.value
            case Served() | Declined() | Restart():
                return Failure.ILLEGIBLE
            case Unavailable() as unavailable:
                return unavailable


def source_message(source: Sequence[str], pseudonyms: Pseudonyms) -> Message:
    """Les segments numérotés, en donnée, leurs adresses retirées et les prénoms du foyer masqués."""
    numbered = "\n".join(
        f"[{number}] {pseudonyms.mask(redact_contacts(segment))}"
        for number, segment in enumerate(source, start=1)
    )
    return Message(Role.USER, (Text(delimit(Provenance.MINE, numbered, max_chars=None)),))


def photo_message(photos: Sequence[PreparedPhoto]) -> Message:
    """Les photos seules, dans l'ordre de la recette : aucun texte ne les accompagne."""
    return Message(Role.USER, tuple(Image(photo.jpeg, JPEG) for photo in photos))


def kept(source: Sequence[str], said: RecipePointers, pseudonyms: Pseudonyms) -> Written:
    """Ce que le serveur garde d'une recette désignée : les mots que les pointeurs trouvent dans la source."""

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
            parts=tuple(PartStart(restored(part.title), part.first) for part in said.parts),
        ),
    )
