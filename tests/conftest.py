import os

import pytest


@pytest.fixture(autouse=True)
def _environnement_propre(monkeypatch: pytest.MonkeyPatch) -> None:
    """Aucune variable POPOTE_* du poste ne doit influencer un test."""
    for nom in [n for n in os.environ if n.startswith("POPOTE_")]:
        monkeypatch.delenv(nom)
    monkeypatch.setenv("POPOTE_JSON_LOGS", "false")  # un `Settings()` de test ne configure pas le journal


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Un test `serie` dit pourquoi il refuse la phase parallèle : sinon, rien ne dit comment l'y ramener.

    Une mesure de durée sur la base est `serie` : les trois autres processus la fausseraient.
    """
    for item in items:
        for marque in item.iter_markers("serie"):
            if len(marque.args) != 1 or not str(marque.args[0]).strip():
                raise pytest.UsageError(f"{item.nodeid} : `serie` attend sa raison en argument")
        marques = {marque.name for marque in item.iter_markers()}
        if {"integration", "perf"} <= marques and "serie" not in marques:
            raise pytest.UsageError(f"{item.nodeid} : une mesure `perf` sur la base est `serie`")
