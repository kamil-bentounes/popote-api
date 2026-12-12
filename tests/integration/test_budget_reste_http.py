"""`GET /budget/leftovers/current` (C16a) : la question du reste, lue à deux, et ses refus.

Le reste naît à la validation du point de novembre, jouée à son heure ; la lecture se fait à l'heure du
serveur : seul le mois que « Le déduire » viserait en dépend, il n'est pas vérifié ici.
"""

from dataclasses import dataclass
from uuid import UUID

import httpx
import pytest
from _budget_foyers import Foyers, appelle_a
from _budget_http import Acteur
from _budget_point import (
    LE_1ER_DECEMBRE_A_12_H,
    NOVEMBRE,
    commence_avec_les_courses,
    euros,
    un_mois_avec_un_reste,
)
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

RESTE = "/api/v1/budget/leftovers/current"


@dataclass
class Lecteurs:
    sam: Acteur
    lea: Acteur
    ailleurs: Acteur


@pytest.fixture
def lecteurs(duo: Foyers, base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> Lecteurs:
    client = client_de(application_de_test(base, monkeypatch))

    def acteur(identifiant: UUID) -> Acteur:
        return Acteur(identifiant, client, cookie(fabrique.session(identifiant)))

    commence_avec_les_courses(duo)
    return Lecteurs(acteur(duo.sam), acteur(duo.lea), acteur(fabrique.personne(fabrique.foyer()).id))


def refus(reponse: httpx.Response) -> tuple[int, str]:
    return reponse.status_code, reponse.json()["code"]


async def test_sans_question_le_reste_est_nul_avec_la_regle(lecteurs: Lecteurs) -> None:
    reponse = await lecteurs.lea.lit(RESTE)
    assert reponse.status_code == 200
    assert reponse.json() == {"leftover": None, "rule": "ask"}


async def test_la_question_se_lit_a_deux_avec_les_parts_de_chacun(duo: Foyers, lecteurs: Lecteurs) -> None:
    un_mois_avec_un_reste(duo, 6100)
    appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE)

    de_lea, de_sam = await lecteurs.lea.lit(RESTE), await lecteurs.sam.lit(RESTE)
    assert (de_lea.status_code, de_sam.status_code) == (200, 200)
    question = de_lea.json()["leftover"]
    assert (question["state"], question["months"], question["amount"], question["to_cushion"]) == (
        "to_decide", ["2026-11"], euros(6100), euros(100))  # fmt: skip
    assert [(p["person"]["is_me"], p["amount"]) for p in question["shares"]] == [
        (False, euros(3900)), (True, euros(2100))]  # fmt: skip
    assert [p["person"]["is_me"] for p in de_sam.json()["leftover"]["shares"]] == [True, False]
    assert (question["proposer"], question["proposal_id"]) == (None, None)

    inchange = await lecteurs.lea.client.get(
        RESTE, headers=lecteurs.lea.cookies | {"If-None-Match": de_lea.headers["ETag"]}
    )
    assert (inchange.status_code, inchange.content) == (304, b"")


async def test_un_autre_foyer_ne_lit_rien_du_reste(duo: Foyers, lecteurs: Lecteurs) -> None:
    un_mois_avec_un_reste(duo, 6000)
    appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE)
    reponse = await lecteurs.ailleurs.lit(RESTE)
    assert refus(reponse) == (409, "aucune_place")
    assert "6000" not in reponse.text
