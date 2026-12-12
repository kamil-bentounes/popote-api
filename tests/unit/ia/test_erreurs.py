"""Les erreurs typées des modèles (plan 0.5 IA, I3a) ; la reprise d'une sortie invalide est au routeur."""

import pytest
from pydantic import BaseModel

from popote_api.ia.adaptateurs.base import (
    AccessDeniedError,
    Call,
    DailyQuotaError,
    InputTooLongError,
    InvalidOutputError,
    Message,
    ModelError,
    ModelRemovedError,
    NoBalanceError,
    RefusalError,
    RequestError,
    Role,
    Text,
    TransientError,
)

TEMOIN = "Léa-7c1f"
MAILLON = "gemini_payant/gemini-3.5-flash-lite"


class Plat(BaseModel):
    nom: str
    portions: int


def appel() -> Call:
    return Call(
        link=MAILLON,
        system="Rends le plat décrit.",
        messages=(Message(Role.USER, (Text("Des pâtes pour quatre."),)),),
        max_output_tokens=200,
        timeout_seconds=5,
    )


ERREURS: list[ModelError] = [
    TransientError(retry_after=30),
    DailyQuotaError(),
    NoBalanceError(),
    AccessDeniedError(),
    ModelRemovedError(),
    RefusalError(),
    RequestError(),
    InvalidOutputError("portions : entier attendu"),
    InputTooLongError(),
]


def test_chaque_erreur_a_son_code_propre() -> None:
    codes = [erreur.code for erreur in ERREURS]

    assert len(set(codes)) == len(codes)


@pytest.mark.parametrize("erreur", ERREURS, ids=lambda erreur: erreur.code)
def test_une_erreur_ne_dit_jamais_le_texte_de_sa_cause(erreur: ModelError) -> None:
    with pytest.raises(ModelError) as levee:
        try:
            raise RuntimeError(f"réponse du fournisseur pour {TEMOIN}")
        except RuntimeError as cause:
            raise erreur from cause

    assert isinstance(levee.value.__cause__, RuntimeError)
    assert TEMOIN not in str(levee.value)


def test_une_erreur_transitoire_garde_le_delai_du_fournisseur() -> None:
    assert TransientError(retry_after=12.5).retry_after == 12.5
    assert TransientError().retry_after is None
