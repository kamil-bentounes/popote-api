"""Une lecture ne paie que quatre allers-retours vers la base (#1241).

Sur l'essai, l'API est à `fr-par` et la base à `eu-west-1` : chaque aller-retour coûte une quinzaine de
millisecondes et tient la connexion du pool pendant ce temps. Une lecture en payait neuf ; sous 50 lecteurs,
l'attente du pool passait 2 s. On compte les attentes de psycopg qui touchent le réseau : un envoi suivi de sa
réponse. Celles qui ne lisent ni n'écrivent rien (le `commit` d'une connexion déjà au repos) ne comptent pas.
"""

from collections.abc import Callable, Generator
from typing import Any

import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

# `BEGIN`, l'ouverture de la session (délais, session, revendications, rôle, profil), la lecture, `COMMIT`.
ALLERS_RETOURS_D_UNE_LECTURE = 4


@pytest.fixture
def allers_retours(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Le nombre d'allers-retours de toutes les connexions de psycopg, remis à zéro par `clear()`."""
    compte: list[int] = []
    attend: Callable[..., Any] = psycopg.AsyncConnection.wait

    def compte_s_il_attend(echange: Generator[Any, Any, Any]) -> Generator[Any, Any, Any]:
        try:
            attente = next(echange)
        except StopIteration as fin:  # un échange qui finit sans rien attendre n'a rien envoyé
            return fin.value
        compte.append(1)
        while True:
            reponse = yield attente
            try:
                attente = echange.send(reponse)
            except StopIteration as fin:
                return fin.value

    async def compte_puis_attend(
        connexion: psycopg.AsyncConnection[Any], echange: Generator[Any, Any, Any], *args: Any, **kwargs: Any
    ) -> Any:
        return await attend(connexion, compte_s_il_attend(echange), *args, **kwargs)

    monkeypatch.setattr(psycopg.AsyncConnection, "wait", compte_puis_attend)
    return compte


@pytest.mark.parametrize(
    "chemin", ["/api/v1/me/week", "/api/v1/me/today", "/api/v1/me/fridge", "/api/v1/me/budget"]
)
async def test_une_lecture_a_chaud_ne_fait_que_quatre_allers_retours(
    base: Base,
    fabrique: Fabrique,
    monkeypatch: pytest.MonkeyPatch,
    allers_retours: list[int],
    chemin: str,
) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    async with client_de(application_de_test(base, monkeypatch)) as client:
        await client.get(chemin, headers=cookie(session))  # la connexion du pool s'ouvre
        allers_retours.clear()
        reponse = await client.get(chemin, headers=cookie(session))
    assert reponse.status_code == 200, reponse.text
    assert len(allers_retours) == ALLERS_RETOURS_D_UNE_LECTURE
