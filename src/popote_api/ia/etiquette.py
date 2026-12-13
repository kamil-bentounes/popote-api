"""Lire une étiquette (plan socle 0.6, J7 ; spec « Aujourd'hui » § 5.6, P7).

Le modèle recopie les cases du tableau nutritionnel telles qu'imprimées ; les nombres en sont tirés ici. Une
valeur qui n'est pas dans sa case (un nombre du nom, une consigne écrite sur l'emballage, un calcul du modèle)
n'en sort donc jamais, et une case sans nombre lisible laisse la valeur nulle : la personne la dira. Rien
n'est écrit : la lecture a la forme de `POST /foods`, que la personne envoie une fois les valeurs relues.
"""

import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from popote_api.ia.adaptateurs.base import Image, Message, Role
from popote_api.ia.cache import CacheInput
from popote_api.infra.photos import PreparedPhoto
from popote_api.schemas.aliments import (
    GRAMMES_MAX,
    KCAL_MAX,
    PORTION_MAX,
    PORTION_MIN,
    UNITE_MAX,
    Base,
    pour_100_g,
)
from popote_api.schemas.assistant import LabelReading
from popote_api.schemas.valeurs import sans_controle

TASK: Final = "lire_etiquette"
PROMPT: Final = Path(__file__).parent / "prompts" / "lire_etiquette" / "lire.v1.md"
PROMPT_VERSION: Final = "lire_etiquette/lire.v1"
# La lecture ne passe par aucune table de correspondance : la clé du cache n'en a pas de version.
NO_TABLE: Final = "aucune"
JPEG: Final = "image/jpeg"

# Un nombre tel qu'imprimé, milliers séparés par une espace ou non (« 1 250,5 », « 8,5 »), et la borne qui le
# précède le cas échéant (« <0,5 »).
_NUMBER: Final = r"(?P<bound><\s*)?(?P<value>(?:\d{1,3}(?:[\u0020\u00a0\u202f]\d{3})+|\d+)(?:[.,]\d+)?)"
_KCAL: Final = re.compile(_NUMBER + r"\s*kcal\b", re.IGNORECASE)
_GRAMS: Final = re.compile(_NUMBER + r"\s*g\b", re.IGNORECASE)

type _Cell = Annotated[str, BeforeValidator(sans_controle), Field(max_length=40)] | None


class LabelCells(BaseModel):
    """Ce que la tâche rend : les cases recopiées, rien de calculé."""

    model_config = ConfigDict(extra="forbid")

    product: Annotated[str, BeforeValidator(sans_controle), Field(max_length=80)] | None
    unit: Annotated[str, BeforeValidator(sans_controle), Field(max_length=UNITE_MAX)] | None
    portion: _Cell
    energy_per_100g: _Cell
    protein_per_100g: _Cell
    energy_per_portion: _Cell
    protein_per_portion: _Cell


def label_message(photos: tuple[PreparedPhoto, ...]) -> Message:
    return Message(Role.USER, tuple(Image(photo.jpeg, JPEG) for photo in photos))


def cache_input(photos: tuple[PreparedPhoto, ...]) -> CacheInput:
    """Les mêmes photos, dans le même ordre, sont la même lecture."""
    return CacheInput(
        prompt_version=PROMPT_VERSION,
        table_version=NO_TABLE,
        normalized_input=" ".join(photo.fingerprint for photo in photos),
    )


def propose(cells: LabelCells) -> LabelReading | None:
    """Les valeurs de la colonne la plus complète, pour 100 g à égalité (la forme légale) ; `None` quand
    l'étiquette n'en donne aucune."""
    portion_g = _number(_GRAMS, cells.portion)
    if portion_g is not None and not PORTION_MIN <= portion_g <= PORTION_MAX:
        portion_g = None
    per_100g = _column("per_100g", cells.energy_per_100g, cells.protein_per_100g, None)
    per_portion = (
        (None, None)
        if portion_g is None
        else _column("per_portion", cells.energy_per_portion, cells.protein_per_portion, portion_g)
    )
    basis: Base
    if _count(per_100g) > 0 and _count(per_100g) >= _count(per_portion):
        basis, (kcal, protein_g) = "per_100g", per_100g
    elif _count(per_portion) > 0:
        basis, (kcal, protein_g) = "per_portion", per_portion
    else:
        return None
    unit = cells.unit if portion_g is not None and cells.unit and cells.unit.casefold() != "g" else None
    return LabelReading(
        name=cells.product or None,
        basis=basis,
        portion_g=float(portion_g) if portion_g is not None else None,
        unit=unit,
        kcal=kcal,
        protein_g=protein_g,
    )


def _column(
    basis: Base, energy: str | None, protein: str | None, portion_g: Decimal | None
) -> tuple[float | None, float | None]:
    """Chaque valeur ne vaut que si, ramenée à 100 g, elle tient dans les bornes de `POST /foods` : un kJ
    lu pour un kcal, ou une colonne pour 100 ml, n'y tient souvent pas."""
    kcal = _number(_KCAL, energy)
    protein_g = _number(_GRAMS, protein)
    weight = None if portion_g is None else float(portion_g)
    return (
        _within(kcal, KCAL_MAX, basis, weight),
        _within(protein_g, GRAMMES_MAX, basis, weight),
    )


def _within(value: Decimal | None, high: int, basis: Base, portion_g: float | None) -> float | None:
    if value is None or pour_100_g(float(value), basis, portion_g) > high:
        return None
    return float(value)


def _number(pattern: re.Pattern[str], cell: str | None) -> Decimal | None:
    """Le premier nombre de la case suivi de son unité, au dixième ; nul si la case n'en a pas ou si c'est
    une borne (« <0,5 g » n'est pas une mesure)."""
    if cell is None or (match := pattern.search(cell)) is None or match["bound"]:
        return None
    printed = re.sub(r"\s", "", match["value"]).replace(",", ".")
    return Decimal(printed).quantize(Decimal("0.1"), ROUND_HALF_UP)


def _count(values: tuple[float | None, float | None]) -> int:
    return sum(value is not None for value in values)
