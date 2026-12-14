"""Le catalogue mesuré : un fichier local, une recette par ligne JSON, exporté de la base (`docs/ia.md`)."""

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError


@dataclass(frozen=True)
class Recipe:
    id: str
    title: str
    ingredients: tuple[str, ...]


class _Line(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    titre: str = Field(min_length=1)
    ingredients: tuple[str, ...] = ()


class CorpusError(ValueError):
    pass


def read_corpus(path: Path) -> tuple[Recipe, ...]:
    recipes: dict[str, Recipe] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            read = _Line.model_validate(json.loads(line))
        except (ValueError, ValidationError) as error:
            raise CorpusError(f"{path.name}, ligne {number} : recette invalide") from error
        if str(read.id) in recipes:
            raise CorpusError(f"{path.name}, ligne {number} : recette en double")
        recipes[str(read.id)] = Recipe(id=str(read.id), title=read.titre, ingredients=read.ingredients)
    if not recipes:
        raise CorpusError(f"{path.name} : aucune recette")
    return tuple(recipes.values())
