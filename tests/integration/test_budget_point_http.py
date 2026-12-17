"""Le point du mois par l'API (B10) : `GET /budget/reviews/{month}`, son statut, sa forme, son `ETag`.

Ce qu'il compte est éprouvé dans `test_budget_point.py` ; ici, la route. Le budget commence en novembre 2026 :
à l'heure du serveur, le point de novembre est dû (aucune banque : dès le 1er décembre à 0 h).
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import pytest
from _budget_foyers import Foyers
from _budget_http import Acteur
from _budget_point import commence_avec_les_courses, euros
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

REVIEWS = "/api/v1/budget/reviews"


@dataclass
class Lecteurs:
    sam: Acteur
    lea: Acteur
    sans_budget: Acteur


@pytest.fixture
def lecteurs(duo: Foyers, base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> Lecteurs:
    client = client_de(application_de_test(base, monkeypatch))

    def acteur(identifiant: UUID) -> Acteur:
        return Acteur(identifiant, client, cookie(fabrique.session(identifiant)))

    commence_avec_les_courses(duo)
    return Lecteurs(acteur(duo.sam), acteur(duo.lea), acteur(fabrique.personne(fabrique.foyer()).id))


def refus(reponse: httpx.Response) -> tuple[int, str]:
    return reponse.status_code, reponse.json()["code"]


async def test_le_point_se_lit_a_deux_avec_les_memes_chiffres(duo: Foyers, lecteurs: Lecteurs) -> None:
    reponse = await lecteurs.sam.lit(f"{REVIEWS}/2026-11")
    assert reponse.status_code == 200
    point = reponse.json()
    assert (point["month"], point["state"], point["version"], point["validated_by"]) == (
        "2026-11",
        "due",
        1,
        None,
    )
    assert (point["planned"], point["spent"], point["leftover"], point["shortfall"]) == (
        euros(146240),
        euros(106240),
        euros(40000),
        euros(0),
    )
    assert point["fixed"] == {"planned": euros(106240), "counted": euros(106240)}
    assert [(p["label"], p["planned"], p["spent"], p["gap"]) for p in point["posts"]] == [
        ("Courses", euros(40000), euros(0), euros(-40000))
    ]
    assert point["choices"] == {"pay_more": None, "cover_from_cushion": False}
    assert (point["decision"], point["figures_read_at"], point["figures_outdated"]) == (None, None, False)
    vu_par_lea = (await lecteurs.lea.lit(f"{REVIEWS}/2026-11")).json()

    # Les virements qui manquent se disent à chacun, le sien d'abord ; tout le reste est commun.
    def manquants(lu: dict[str, Any]) -> list[tuple[bool, dict[str, Any]]]:
        return [(v["person"]["is_me"], v["amount"]) for v in lu.pop("missing_transfers")]

    assert manquants(point) == [(True, euros(95100)), (False, euros(51200))]
    assert manquants(vu_par_lea) == [(True, euros(51200)), (False, euros(95100))]
    assert vu_par_lea == point


async def test_le_point_relu_sans_changement_rend_304(lecteurs: Lecteurs) -> None:
    premiere = await lecteurs.sam.lit(f"{REVIEWS}/2026-11")
    etiquette = premiere.headers["ETag"]
    suite = await lecteurs.sam.client.get(
        f"{REVIEWS}/2026-11", headers=lecteurs.sam.cookies | {"If-None-Match": etiquette}
    )
    assert (suite.status_code, suite.content, suite.headers["ETag"]) == (304, b"", etiquette)


@pytest.mark.parametrize(
    ("mois", "attendu"),
    [
        ("2026-10", (404, "point_introuvable")),
        ("2027-01", (404, "point_introuvable")),
        ("2026-12", (404, "point_pas_encore_du")),
    ],
)
async def test_un_point_sans_mois_ou_pas_encore_du_est_introuvable(
    lecteurs: Lecteurs, mois: str, attendu: tuple[int, str]
) -> None:
    assert refus(await lecteurs.sam.lit(f"{REVIEWS}/{mois}")) == attendu


@pytest.mark.parametrize("mois", ["2026-13", "2026-00", "2026-1", "0000-11", "2026-11-01", "novembre"])
async def test_un_mois_mal_ecrit_est_refuse(lecteurs: Lecteurs, mois: str) -> None:
    assert (await lecteurs.sam.lit(f"{REVIEWS}/{mois}")).status_code == 422


async def test_un_autre_foyer_ne_lit_rien_du_point(duo: Foyers, lecteurs: Lecteurs) -> None:
    reponse = await lecteurs.sans_budget.lit(f"{REVIEWS}/2026-11")
    assert refus(reponse) == (409, "aucune_place")
    assert str(duo.place_sam) not in reponse.text
