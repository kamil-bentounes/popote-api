"""Aides des tests des fonctions pures `public.budget_*` : connexion en `popote_api`, tirages, oracle."""

from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import oracle_budget as oracle
import psycopg
import pytest
from _connexions import DSN_API, connecte
from hypothesis import settings
from hypothesis import strategies as st

pytestmark = pytest.mark.integration

REGLAGES = settings(max_examples=300, deadline=None)
BORNE = 10_000_000_000
PERIODES = ["month", "quarter", "year"]
NOMS_DES_FONCTIONS = [
    "budget_arrondi_des_parts",
    "budget_seuil_du_reste",
    "budget_repartit",
    "budget_mensualise",
    "budget_garde_du_mois",
    "budget_reserve",
    "budget_manque_d_echeance",
    "budget_surplus_d_arrondi",
    "budget_plancher_euro",
    "budget_finir_le_mois",
    "budget_solde_sans_banque",
    "budget_compte_au_point",
    "budget_jours_restants",
    "budget_virement",
    "budget_point",
    "budget_effort_percent",
    "budget_jour_de_preparation",
    "budget_parts_du_reste",
    "budget_a_une_question",
]

# Des montants autour des frontières d'arrondi (un euro, un cycle) et sur toute l'étendue du domaine.
montants = st.one_of(st.integers(0, 1_000), st.integers(0, 9_999_900), st.integers(0, BORNE))
centimes_signes = st.one_of(st.integers(-1_000, 1_000), st.integers(-BORNE, BORNE))
totaux = st.one_of(st.integers(0, 1_000), st.integers(0, 100_000_000))
poids_valides = st.lists(st.integers(0, 100_000_000), min_size=1, max_size=2).filter(
    lambda poids: sum(poids) > 0
)
periodes = st.sampled_from(PERIODES)
mois = st.integers(1, 12)
sens = st.sampled_from(["haut", "bas"])
jours = st.dates(date(2020, 1, 1), date(2040, 12, 31))
premiers_de_mois = jours.map(lambda jour: jour.replace(day=1))


@pytest.fixture(scope="module")
def connexion() -> Iterator[psycopg.Connection[Any]]:
    with connecte(DSN_API) as connexion:
        connexion.autocommit = True
        yield connexion


def appelle(connexion: psycopg.Connection[Any], texte: str, *parametres: Any) -> tuple[Any, ...]:
    return connexion.execute(texte, parametres).fetchone() or ()


def valeur(connexion: psycopg.Connection[Any], texte: str, *parametres: Any) -> Any:
    return appelle(connexion, texte, *parametres)[0]


def sqlstate(connexion: psycopg.Connection[Any], texte: str, *parametres: Any) -> str:
    with pytest.raises(psycopg.Error) as erreur:
        connexion.execute(texte, parametres)
    return erreur.value.sqlstate or ""


def meme_chose_que_l_oracle(
    connexion: psycopg.Connection[Any], texte: str, parametres: tuple[Any, ...], attendu: Callable[[], Any]
) -> Any:
    """Le résultat de la base est celui de l'oracle ; une entrée refusée l'est avec le même `sqlstate`."""
    try:
        reponse: Any = attendu()
    except oracle.ErreurDeCalcul as erreur:
        assert sqlstate(connexion, texte, *parametres) == erreur.sqlstate
        return None
    obtenu = appelle(connexion, texte, *parametres)
    obtenu = obtenu if isinstance(reponse, tuple) else obtenu[0]
    assert obtenu == reponse
    return obtenu


REPARTIT = "select public.budget_repartit(%s::bigint, %s::bigint[], %s)"


def repartit(connexion: psycopg.Connection[Any], total: int, poids: list[int], sens_: str) -> list[int]:
    return list(valeur(connexion, REPARTIT, total, poids, sens_))
