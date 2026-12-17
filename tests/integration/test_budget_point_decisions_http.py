"""Décider du manque et valider le point par l'API (B10) : `PUT …/decision`, `POST …/validations`.

Ce que les décisions font est éprouvé dans `test_budget_point_decisions.py` ; ici, les routes : la version en
`If-Match`, le `412` avec le point à jour, les refus, le rejeu. Novembre manque de 48 € ; à l'heure du
serveur, son point est dû.
"""

from dataclasses import dataclass
from uuid import UUID

import httpx
import pytest
from _budget_etat import recoit
from _budget_foyers import Foyers
from _budget_http import Acteur
from _budget_point import coussin, euros, novembre_a_48_euros_de_plus
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

NOVEMBRE = "/api/v1/budget/reviews/2026-11"
DECISION = f"{NOVEMBRE}/decision"
VALIDATIONS = f"{NOVEMBRE}/validations"
PROPOSALS = "/api/v1/budget/proposals"


@dataclass
class Foyer:
    sam: Acteur
    lea: Acteur
    ailleurs: Acteur


@pytest.fixture
def foyer(duo: Foyers, base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> Foyer:
    client = client_de(application_de_test(base, monkeypatch))

    def acteur(identifiant: UUID) -> Acteur:
        return Acteur(identifiant, client, cookie(fabrique.session(identifiant)))

    novembre_a_48_euros_de_plus(duo)
    return Foyer(acteur(duo.sam), acteur(duo.lea), acteur(fabrique.personne(fabrique.foyer()).id))


def refus(reponse: httpx.Response) -> tuple[int, str]:
    return reponse.status_code, reponse.json()["code"]


async def test_verser_plus_rend_le_point_et_ouvre_la_proposition_que_l_autre_accepte(
    duo: Foyers, foyer: Foyer
) -> None:
    reponse = await foyer.sam.ecrit("PUT", DECISION, {"choice": "pay_more"}, **{"If-Match": '"v1"'})
    assert reponse.status_code == 200
    point = reponse.json()
    assert (point["version"], point["decision"]["choice"], point["decision"]["amount"]) == (
        2, "pay_more", euros(4800))  # fmt: skip
    connue = {"If-None-Match": reponse.headers["ETag"]}
    relu = await foyer.sam.client.get(NOVEMBRE, headers=foyer.sam.cookies | connue)
    assert relu.status_code == 304

    proposition = (await foyer.lea.lit(f"{PROPOSALS}/current")).json()["proposal"]
    assert (proposition["kind"], proposition["id"]) == ("review", point["decision"]["proposal_id"])
    changement = proposition["changes"][0]
    assert (changement["type"], changement["month"], changement["amount_cents"]) == (
        "shortfall",
        "2026-11",
        4800,
    )
    assert changement["shares"] == [
        {"seat_id": str(duo.place_sam), "amount_cents": 3200},
        {"seat_id": str(duo.place_lea), "amount_cents": 1700},
    ]
    accord = await foyer.lea.ecrit("POST", f"{PROPOSALS}/{proposition['id']}/answers", {"answer": "accept"})
    assert (accord.status_code, accord.json()) == (201, {"state": "accepted"})


async def test_prendre_sur_le_coussin_puis_valider_tire_le_coussin_une_fois(
    duo: Foyers, foyer: Foyer
) -> None:
    coussin(duo, 4800)
    decision = await foyer.lea.ecrit(
        "PUT", DECISION, {"choice": "cover_from_cushion"}, **{"If-Match": '"v1"'}
    )
    assert (decision.status_code, decision.json()["decision"]["proposal_id"]) == (200, None)

    validation = await foyer.sam.ecrit("POST", VALIDATIONS, **{"If-Match": '"v2"'})
    assert validation.status_code == 201
    point = validation.json()
    assert (point["state"], point["validated_by"]["is_me"], point["cushion"]) == ("done", True, euros(60))
    assert validation.headers["ETag"]

    rejeu = await foyer.lea.ecrit("POST", VALIDATIONS, **{"If-Match": '"v2"'})
    assert (rejeu.status_code, rejeu.json()["cushion"]) == (200, euros(60))
    assert refus(await foyer.lea.ecrit("PUT", DECISION, {"choice": "pay_more"}, **{"If-Match": '"v3"'})) == (
        409, "point_valide")  # fmt: skip


async def test_une_version_perimee_rend_412_avec_le_point_a_jour(foyer: Foyer) -> None:
    await foyer.sam.ecrit("PUT", DECISION, {"choice": "pay_more"}, **{"If-Match": '"v1"'})
    for reponse in (
        await foyer.lea.ecrit("PUT", DECISION, {"choice": "cover_from_cushion"}, **{"If-Match": '"v1"'}),
        await foyer.lea.ecrit("POST", VALIDATIONS, **{"If-Match": '"v1"'}),
    ):
        assert refus(reponse) == (412, "precondition_echouee")
        assert (reponse.json()["current"]["version"], reponse.json()["current"]["decision"]["choice"]) == (
            2, "pay_more")  # fmt: skip


async def test_sans_if_match_ou_avec_un_choix_inconnu_rien_ne_se_decide(foyer: Foyer) -> None:
    assert (await foyer.sam.ecrit("PUT", DECISION, {"choice": "pay_more"})).status_code == 428
    assert (await foyer.sam.ecrit("POST", VALIDATIONS)).status_code == 428
    inconnu = await foyer.sam.ecrit("PUT", DECISION, {"choice": "pay_less"}, **{"If-Match": '"v1"'})
    assert inconnu.status_code == 422
    assert (await foyer.sam.lit(NOVEMBRE)).json()["decision"] is None


@pytest.mark.parametrize(
    ("choix", "attendu"),
    [("cover_from_cushion", (409, "coussin_insuffisant")), ("pay_more", (409, "proposition_en_cours"))],
)
async def test_les_refus_de_la_decision_sont_des_409(
    duo: Foyers, foyer: Foyer, choix: str, attendu: tuple[int, str]
) -> None:
    duo.admin.execute(
        "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
        " values (%s, 'plan', %s, 1, '[]')",
        (duo.a, duo.place_lea),
    )
    assert refus(await foyer.sam.ecrit("PUT", DECISION, {"choice": choix}, **{"If-Match": '"v1"'})) == attendu


async def test_le_point_qui_attend_un_virement_ne_se_decide_ni_ne_se_valide(
    duo: Foyers, foyer: Foyer
) -> None:
    recoit(duo, 2, "2026-11-04", cents=0)
    version = {"If-Match": '"v1"'}
    decision = await foyer.sam.ecrit("PUT", DECISION, {"choice": "pay_more"}, **version)
    assert refus(decision) == (409, "virement_manquant")
    assert refus(await foyer.sam.ecrit("POST", VALIDATIONS, **version)) == (409, "virement_manquant")


async def test_une_hausse_ne_se_retire_plus_une_fois_le_point_valide(foyer: Foyer) -> None:
    decision = await foyer.sam.ecrit("PUT", DECISION, {"choice": "pay_more"}, **{"If-Match": '"v1"'})
    await foyer.lea.ecrit("POST", VALIDATIONS, **{"If-Match": '"v2"'})
    proposition = decision.json()["decision"]["proposal_id"]
    assert refus(await foyer.sam.ecrit("POST", f"{PROPOSALS}/{proposition}/withdrawals")) == (
        409,
        "point_valide",
    )


async def test_un_autre_foyer_ne_decide_ni_ne_valide_rien(duo: Foyers, foyer: Foyer) -> None:
    for reponse in (
        await foyer.ailleurs.ecrit("PUT", DECISION, {"choice": "pay_more"}, **{"If-Match": '"v1"'}),
        await foyer.ailleurs.ecrit("POST", VALIDATIONS, **{"If-Match": '"v1"'}),
    ):
        assert refus(reponse) == (409, "aucune_place")
        assert str(duo.place_sam) not in reponse.text
    assert (await foyer.sam.lit(NOVEMBRE)).json()["state"] == "due"
