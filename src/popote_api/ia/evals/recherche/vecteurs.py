"""Les vecteurs : les empreintes du catalogue, calculées une fois par `gemini-embedding-2` (palier payant) et
gardées hors base dans un fichier local, puis une recherche par cosinus sur ce fichier.

Une empreinte est rangée sous l'empreinte SHA-256 de son texte, du modèle et de la dimension : une recette
dont le titre change, ou un autre modèle, se recalcule ; le reste ne se paie qu'une fois.
"""

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Final

from popote_api.ia.evals.recherche.corpus import Recipe

MODEL: Final = "gemini-embedding-2"
LINK: Final = f"gemini_payant/{MODEL}"
DIMENSIONS: Final = 768
# Le délai d'un lot de 100 textes.
TIMEOUT_SECONDS: Final = 60

type Vector = tuple[float, ...]


def recipe_text(recipe: Recipe) -> str:
    if not recipe.ingredients:
        return recipe.title
    return f"{recipe.title}\nIngrédients : {', '.join(recipe.ingredients)}"


def text_key(text: str) -> str:
    return hashlib.sha256(f"{MODEL}/{DIMENSIONS}\n{text}".encode()).hexdigest()


def read_embeddings(path: Path) -> dict[str, Vector]:
    if not path.exists():
        return {}
    embeddings: dict[str, Vector] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        read = json.loads(line)
        embeddings[read["cle"]] = tuple(float(value) for value in read["vecteur"])
    return embeddings


def append_embeddings(path: Path, embeddings: Mapping[str, Vector]) -> None:
    """Ajoute plutôt que réécrire : les empreintes déjà payées restent."""
    with path.open("a", encoding="utf-8") as file:
        for text, vector in embeddings.items():
            file.write(json.dumps({"cle": text_key(text), "vecteur": list(vector)}) + "\n")


def _unit(vector: Iterable[float]) -> Vector:
    values = tuple(vector)
    norm = math.sqrt(sum(value * value for value in values))
    if norm == 0:
        raise ValueError("une empreinte nulle n'a pas de direction")
    return tuple(value / norm for value in values)


class VectorIndex:
    """Un parcours de tout le catalogue : 2 161 produits scalaires par demande, sans index ; le temps mesuré
    est donc un plafond de ce que ferait `pgvector`. Les recettes sont normées : le produit scalaire est le
    cosinus à la norme de la demande près, qui ne change pas l'ordre."""

    def __init__(self, vectors: Mapping[str, Vector]) -> None:
        self._vectors = {recipe: _unit(vector) for recipe, vector in vectors.items()}

    def search(self, query: Vector, *, limit: int) -> list[str]:
        similarity = {
            recipe: math.fsum(a * b for a, b in zip(query, vector, strict=True))
            for recipe, vector in self._vectors.items()
        }
        return sorted(similarity, key=lambda recipe: (-similarity[recipe], recipe))[:limit]
