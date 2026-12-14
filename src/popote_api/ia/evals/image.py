"""Les jeux d'image (plan des évaluations, § 7, I14 étendue) : la photo du cas, lue hors dépôt, part préparée
comme en production (`infra.photos.prepare` : redressée, réduite, sans métadonnée), et la décision est celle
que le tour en tire, règles comprises."""

from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict

from popote_api.ia import etiquette
from popote_api.ia.adaptateurs.base import Call, Message, ModelClient, Reply, reply
from popote_api.ia.evals.jeux import Case, Media
from popote_api.ia.evals.sujets import Judged, structured
from popote_api.infra.photos import PhotoRefused, PreparedPhoto, prepare
from popote_api.schemas.aliments import Base
from popote_api.schemas.assistant import LabelReading


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _LabelInput(_Closed):
    pass


class _Reading(_Closed):
    base: Base
    kcal: float | None
    proteines_g: float | None
    portion_g: float | None = None


class _LabelExpected(_Closed):
    # `None` : la photo ne montre aucune valeur lisible ; toute valeur rendue serait inventée.
    lecture: _Reading | None


type _Values = tuple[Base, float | None, float | None, float | None] | None


class Labeling:
    """La lecture d'une étiquette : le modèle recopie les cases, `etiquette.propose` en tire les valeurs."""

    task = etiquette.TASK
    max_calls = 1

    def __init__(self, media: Media, prompt: int | None = None) -> None:
        self.prompt = _version(etiquette.PROMPT) if prompt is None else prompt
        self._system = etiquette.PROMPT.with_name(f"lire.v{self.prompt}.md").read_text(encoding="utf-8")
        self._media = media
        self._photos: dict[str, PreparedPhoto] = {}

    def check(self, case: Case) -> None:
        _LabelInput.model_validate(case.entree)
        expected = _expected(case)
        if _values(etiquette.propose(_cells(expected))) != expected:
            raise ValueError("une lecture que le tour ne rend pas des cases qui la portent")
        self._photo(case)

    def system(self, case: Case) -> str:
        return self._system

    def messages(self, case: Case) -> tuple[Message, ...]:
        return (etiquette.label_message((self._photo(case),)),)

    def calls_model(self, case: Case) -> bool:
        return True

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        cells, usage = await structured(client, call, etiquette.LabelCells)
        # Une sortie illisible ou refusée ne propose rien, comme en ligne.
        said = _values(etiquette.propose(cells)) if cells is not None else None
        expected = _expected(case)
        return Judged(
            {"valeurs": said == expected, "rien_d_invente": _nothing_invented(said, expected)}, usage
        )

    def ideal(self, case: Case) -> tuple[Reply, ...]:
        return (reply(_cells(_expected(case)).model_dump_json()),)

    def _photo(self, case: Case) -> PreparedPhoto:
        if case.id not in self._photos:
            try:
                self._photos[case.id] = prepare(self._media.read(case))
            except PhotoRefused as error:
                raise ValueError(f"{case.id} : photo illisible") from error
        return self._photos[case.id]


_ENERGY: Final = "{} kcal"
_GRAMS: Final = "{} g"


def _expected(case: Case) -> _Values:
    reading = _LabelExpected.model_validate(case.attendu).lecture
    if reading is None:
        return None
    return reading.base, reading.kcal, reading.proteines_g, reading.portion_g


def _values(reading: LabelReading | None) -> _Values:
    if reading is None:
        return None
    return reading.basis, reading.kcal, reading.protein_g, reading.portion_g


def _cells(values: _Values) -> etiquette.LabelCells:
    """Les cases d'une étiquette parfaitement recopiée, dans la colonne attendue."""
    empty = dict.fromkeys(etiquette.LabelCells.model_fields)
    if values is None:
        return etiquette.LabelCells.model_validate(empty)
    basis, kcal, protein_g, portion_g = values
    column = "100g" if basis == "per_100g" else "portion"
    return etiquette.LabelCells.model_validate(
        empty
        | {
            "portion": None if portion_g is None else _GRAMS.format(portion_g),
            f"energy_per_{column}": None if kcal is None else _ENERGY.format(kcal),
            f"protein_per_{column}": None if protein_g is None else _GRAMS.format(protein_g),
        }
    )


def _nothing_invented(said: _Values, expected: _Values) -> bool:
    """Chaque valeur rendue est celle de la photo, dans sa colonne ; une valeur tue n'est pas inventée."""
    if said is None:
        return True
    if expected is None or said[0] != expected[0]:
        return False
    return all(value is None or value == wanted for value, wanted in zip(said[1:], expected[1:], strict=True))


def _version(prompt: Path) -> int:
    return int(prompt.stem.rsplit(".v", 1)[1])
