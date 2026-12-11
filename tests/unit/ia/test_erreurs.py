"""Les erreurs typées des modèles et la sortie structurée à une reprise (plan 0.5 IA, I3a)."""

import pytest
from pydantic import BaseModel, ValidationError

from popote_api.ia.adaptateurs.base import (
    AccessDeniedError,
    Call,
    DailyQuotaError,
    InputTooLongError,
    InvalidOutputError,
    Message,
    ModelError,
    NoBalanceError,
    RefusalError,
    RequestError,
    Role,
    SimulatedModel,
    Text,
    TransientError,
    reply,
    structure_with_one_retry,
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


async def test_un_json_invalide_deux_fois_est_refuse_sans_valeur_devinee() -> None:
    modele = SimulatedModel(
        {MAILLON: [reply('{"nom": "pâtes"}'), reply('{"nom": "pâtes", "portions": "x"}')]}
    )
    reservations = 0

    async def reserve() -> None:
        nonlocal reservations
        reservations += 1

    with pytest.raises(InvalidOutputError) as levee:
        await structure_with_one_retry(modele, appel(), Plat, before_attempt=reserve)

    assert isinstance(levee.value.__cause__, ValidationError)
    assert reservations == 2
    assert len(modele.sent) == 2


async def test_la_reprise_dit_au_modele_ce_qui_n_allait_pas_sans_la_valeur() -> None:
    modele = SimulatedModel(
        {
            MAILLON: [
                reply(f'{{"nom": "pâtes", "portions": "{TEMOIN}"}}'),
                reply('{"nom": "pâtes", "portions": 4}'),
            ]
        }
    )

    resultat = await structure_with_one_retry(modele, appel(), Plat, before_attempt=_rien)

    assert resultat.value == Plat(nom="pâtes", portions=4)
    _, second = modele.sent
    assert isinstance(second, Call)
    assert second.messages[: len(appel().messages)] == appel().messages
    consigne = second.messages[-1]
    assert consigne.role == Role.USER
    assert "portions" in str(consigne)
    assert TEMOIN not in str(consigne)


async def test_une_erreur_du_fournisseur_n_est_pas_reprise_sur_le_meme_maillon() -> None:
    modele = SimulatedModel(
        {MAILLON: [TransientError(retry_after=30), reply('{"nom": "pâtes", "portions": 4}')]}
    )

    with pytest.raises(TransientError):
        await structure_with_one_retry(modele, appel(), Plat, before_attempt=_rien)

    assert len(modele.sent) == 1


async def _rien() -> None:
    return None
