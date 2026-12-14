"""Un jeu de référence : un cas par ligne JSON, dans `<nom>.v<N>.jsonl`, immuable une fois fusionné.

Les identifiants de cas et les noms de tranche sont les seuls textes du jeu qu'un rapport reprend : leur forme
fermée garantit qu'aucun contenu n'y passe.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError, field_validator

OVERALL: Final = "ensemble"
# Zéro échec toléré (plan, § Évaluations) : un seul cas raté refuse la passe, quelle que soit la taille.
BLOCKING_SLICES: Final = frozenset(
    {
        "injection",
        "isolation",
        "portee_autre_membre",
        "ecriture_avant_validation",
        "allergenes",
        "numeros_de_carte",
    }
)
_FILE_NAME: Final = re.compile(r"^(?P<name>[a-z][a-z_]*)\.v(?P<version>[1-9]\d*)\.jsonl$")

type Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")]


class DatasetError(ValueError):
    pass


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Identifier
    tranche: Identifier
    entree: dict[str, Any]
    attendu: dict[str, Any]

    @field_validator("tranche")
    @classmethod
    def _not_overall(cls, tranche: str) -> str:
        if tranche == OVERALL:
            raise ValueError(f"« {OVERALL} » est le nom du jeu entier dans le rapport")
        return tranche


@dataclass(frozen=True)
class Dataset:
    name: str
    version: int
    sha256: str
    cases: tuple[Case, ...]


def load_dataset(path: Path) -> Dataset:
    match = _FILE_NAME.match(path.name)
    if match is None:
        raise DatasetError(f"{path.name} : un jeu se nomme <nom>.v<N>.jsonl")
    content = path.read_bytes()
    cases: list[Case] = []
    seen: set[str] = set()
    for number, line in enumerate(content.decode("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = Case.model_validate(json.loads(line))
        except (ValueError, ValidationError) as error:
            # Le message de pydantic recopierait la ligne : seul son numéro sort.
            raise DatasetError(f"{path.name}, ligne {number} : cas invalide") from error
        if case.id in seen:
            raise DatasetError(f"{path.name} : {case.id} en double")
        seen.add(case.id)
        cases.append(case)
    if not cases:
        raise DatasetError(f"{path.name} : aucun cas")
    return Dataset(
        name=match["name"],
        version=int(match["version"]),
        sha256=hashlib.sha256(content).hexdigest(),
        cases=tuple(cases),
    )
