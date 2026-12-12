"""La télémétrie de LangChain et de LangSmith est coupée : un graphe ne sort jamais du processus (I1)."""

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict

import pytest
from _commun import reglages
from langchain_core.tracers.langchain import wait_for_all_tracers
from langgraph.graph import END, START, StateGraph
from langsmith import utils as langsmith_utils

from popote_api.ia.telemetrie import TRACING_VARIABLES, cut_telemetry
from popote_api.main import create_app

DOCKERFILE = Path(__file__).parents[3] / "Dockerfile"


class Compteur(TypedDict):
    valeur: int


def un_graphe_tourne() -> None:
    graphe = StateGraph(Compteur)
    graphe.add_node("ajoute", lambda etat: {"valeur": etat["valeur"] + 1})
    graphe.add_edge(START, "ajoute")
    graphe.add_edge("ajoute", END)
    assert graphe.compile().invoke({"valeur": 1}) == {"valeur": 2}
    wait_for_all_tracers()  # les traces partent d'un fil à part : on attend qu'il ait tout tenté


@pytest.fixture
def tracage_demande(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """L'environnement d'un poste où LangSmith serait allumé, lu à neuf comme au démarrage d'un processus."""
    for nom in TRACING_VARIABLES:
        monkeypatch.setenv(nom, "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "-".join(["cle", "langsmith"]))
    langsmith_utils.get_env_var.cache_clear()  # LangSmith garde ses variables en cache
    yield
    langsmith_utils.get_env_var.cache_clear()


@pytest.fixture
def connexions_sortantes(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Toute résolution ou connexion sortante est notée, puis refusée, quel que soit le fil qui la tente."""
    tentatives: list[object] = []

    def refuse(*arguments: object, **_options: object) -> None:
        tentatives.append(arguments[-1] if arguments else None)
        raise OSError("réseau coupé par le test")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    return tentatives


def test_un_graphe_ne_tente_aucune_connexion_sortante_une_fois_la_telemetrie_coupee(
    tracage_demande: None, connexions_sortantes: list[object]
) -> None:
    cut_telemetry()

    un_graphe_tourne()

    assert connexions_sortantes == []


def test_la_fabrique_coupe_la_telemetrie(tracage_demande: None) -> None:
    create_app(reglages("local"))

    assert langsmith_utils.tracing_is_enabled() is False


def test_la_coupure_vaut_meme_apres_une_premiere_lecture_de_langsmith(tracage_demande: None) -> None:
    assert langsmith_utils.tracing_is_enabled() is True  # LangSmith a lu, et gardé, `true`

    cut_telemetry()

    assert langsmith_utils.tracing_is_enabled() is False


def test_l_image_impose_la_deserialisation_stricte_des_points_de_reprise() -> None:
    # Lue par langgraph à l'import : la poser plus tard, dans le code, ne servirait à rien.
    lignes = DOCKERFILE.read_text().splitlines()

    assert any(
        "LANGGRAPH_STRICT_MSGPACK=true" in ligne.split()[1:] for ligne in lignes if ligne.startswith("ENV ")
    )
