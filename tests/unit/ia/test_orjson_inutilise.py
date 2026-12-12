"""`orjson` est installé (langgraph l'importe) mais jamais appelé : ses failles restent hors d'atteinte (I1).

CVE-2026-111182, -111186, -111189 et -120506 : `pip-audit` les ignore, ce test en tient la raison. Il tombe si
un graphe, ses points de reprise ou la télémétrie se mettent à sérialiser par `orjson`.
"""

from typing import TypedDict

import orjson
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langsmith._internal import _orjson as langsmith_orjson

from popote_api.ia.telemetrie import cut_telemetry


class Compteur(TypedDict):
    valeur: int


@pytest.fixture
def appels_a_orjson(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Chaque entrée d'`orjson`, y compris celles que LangSmith a liées à l'import, notée puis refusée."""
    appels: list[str] = []
    for module in (orjson, langsmith_orjson):
        for nom in ("dumps", "loads"):

            def piege(*_arguments: object, nom: str = nom, **_options: object) -> None:
                appels.append(nom)
                raise AssertionError(f"orjson.{nom} appelé")

            monkeypatch.setattr(module, nom, piege)
    return appels


def test_un_graphe_et_ses_points_de_reprise_n_appellent_jamais_orjson(appels_a_orjson: list[str]) -> None:
    cut_telemetry()
    graphe = StateGraph(Compteur)
    graphe.add_node("ajoute", lambda etat: {"valeur": etat["valeur"] + 1})
    graphe.add_edge(START, "ajoute")
    graphe.add_edge("ajoute", END)
    application = graphe.compile(checkpointer=InMemorySaver())
    fil = {"configurable": {"thread_id": "fil"}}

    application.invoke({"valeur": 1}, fil)
    application.invoke({"valeur": 5}, fil)

    assert application.get_state(fil).values == {"valeur": 6}
    assert appels_a_orjson == []
