"""L'outil du propriétaire est un script local (G17, arbitrage I2) : aucune route ne lit ceux des autres.

La seule surface HTTP des signalements est celle de la personne, sous `/api/v1/me/`. Une route
`owner`, ou un `/bug-reports` ailleurs (un `/admin/bug-reports`, un `/households/…/bug-reports`), ouvrirait au
réseau ce que seul `popote_internal` exécute aujourd'hui."""

import json
from pathlib import Path

import pytest
from _commun import reglages
from _routes import autres_routes, routes_de_l_api

from popote_api.main import create_app

CONTRAT = Path(__file__).parents[2] / "openapi.json"
CHEMIN_DE_LA_PERSONNE = "/api/v1/me/"


def chemins_interdits(chemins: list[str]) -> list[str]:
    return [
        chemin
        for chemin in chemins
        if "owner" in chemin.lower()
        or ("bug-report" in chemin and not chemin.startswith(CHEMIN_DE_LA_PERSONNE))
    ]


@pytest.mark.parametrize("env", ["local", "essai", "prod"])
def test_l_application_n_a_aucune_route_du_proprietaire(env: str) -> None:
    app = create_app(reglages(env))
    chemins = [route.path for route in routes_de_l_api(app)] + [route.path for route in autres_routes(app)]

    assert chemins_interdits(chemins) == []
    assert any(chemin.startswith(f"{CHEMIN_DE_LA_PERSONNE}bug-reports") for chemin in chemins)


def test_le_contrat_n_a_aucune_route_du_proprietaire() -> None:
    chemins = list(json.loads(CONTRAT.read_text(encoding="utf-8"))["paths"])

    assert chemins_interdits(chemins) == []
    assert any(chemin.startswith(f"{CHEMIN_DE_LA_PERSONNE}bug-reports") for chemin in chemins)


@pytest.mark.parametrize(
    "chemin",
    [
        "/api/v1/owner/reports",
        "/api/v1/admin/bug-reports",
        "/api/v1/households/{id}/bug-reports",
        "/api/v1/Owner",
    ],
)
def test_le_controle_attrape_une_route_du_proprietaire(chemin: str) -> None:
    assert chemins_interdits(["/api/v1/me/bug-reports/{id}", chemin]) == [chemin]
