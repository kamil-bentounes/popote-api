"""Une précision décimale : la règle du serveur et ce que le contrat en publie sont la même."""

from typing import Annotated

import pytest
from pydantic import Field, TypeAdapter, ValidationError

from popote_api.schemas.valeurs import AU_DIXIEME, AU_MILLIEME

Millieme = TypeAdapter(Annotated[float, Field(gt=0, le=100_000), AU_MILLIEME])
Dixieme = TypeAdapter(Annotated[float, Field(ge=0), AU_DIXIEME])


@pytest.mark.parametrize("valeur", [0.001, 0.3, 1.234, 2100.5, 99_999.999, 100_000])
def test_une_valeur_au_millieme_passe(valeur: float) -> None:
    assert Millieme.validate_python(valeur) == valeur


@pytest.mark.parametrize("valeur", [1e-9, 0.0005, 1.0001])
def test_une_valeur_plus_fine_que_le_millieme_est_refusee(valeur: float) -> None:
    with pytest.raises(ValidationError, match="au millième au plus"):
        Millieme.validate_python(valeur)


def test_le_dixieme_refuse_le_centieme() -> None:
    assert Dixieme.validate_python(12.3) == 12.3
    with pytest.raises(ValidationError, match="au dixième au plus"):
        Dixieme.validate_python(12.34)


def test_le_contrat_dit_la_precision_et_garde_les_bornes() -> None:
    assert Millieme.json_schema() == {
        "type": "number",
        "exclusiveMinimum": 0,
        "maximum": 100_000,
        "multipleOf": 0.001,
    }
    assert Dixieme.json_schema() == {"type": "number", "minimum": 0, "multipleOf": 0.1}
