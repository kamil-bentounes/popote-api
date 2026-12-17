"""`GET /budget/leftovers/current` (C16a), `POST /budget/leftovers/{id}/proposals` (C16b) et
`POST /budget/settings/leftover-rule-proposals` (C16c) : la question du reste, lue à deux, proposée par l'un,
acceptée ou refusée par l'autre, la règle du reste proposée de même, et leurs refus.

Le reste naît à la validation du point de novembre, jouée à son heure ; la lecture et la proposition se font à
l'heure du serveur : seul le mois que « Le déduire » viserait en dépend, il n'est pas vérifié ici. Ce que
chaque réponse devient est éprouvé dans `test_budget_reste_decision.py`.
"""

from dataclasses import dataclass
from typing import Any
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
    operation,
    un_mois_avec_un_reste,
)
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

RESTE = "/api/v1/budget/leftovers/current"
BUDGET = "/api/v1/me/budget"
PROPOSALS = "/api/v1/budget/proposals"
REGLE = "/api/v1/budget/settings/leftover-rule-proposals"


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
    assert reponse.json() == {
        "leftover": None,
        "rule": "ask",
        "rule_proposal": None,
        "rule_refusal": None,
        "untaken_to_cushion": None,
    }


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
    assert (question["proposed_choice"], question["proposed_always"]) == (None, None)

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


def novembre_valide(duo: Foyers) -> None:
    un_mois_avec_un_reste(duo, 6000)
    appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE)


async def propose(
    acteur: Acteur,
    identifiant: str,
    version: int,
    choix: str = "take",
    *,
    toujours: bool = False,
    cle: str | None = None,
) -> httpx.Response:
    return await acteur.ecrit(
        "POST",
        f"/api/v1/budget/leftovers/{identifiant}/proposals",
        {"choice": choix, "always": toujours},
        cle=cle,
        **{"If-Match": f'"v{version}"'},
    )


async def la_question(acteur: Acteur) -> dict[str, Any]:
    question: dict[str, Any] = (await acteur.lit(RESTE)).json()["leftover"]
    return question


async def test_sam_propose_le_reprendre_et_lea_l_accepte(duo: Foyers, lecteurs: Lecteurs) -> None:
    novembre_valide(duo)
    question = await la_question(lecteurs.lea)
    proposee = await propose(lecteurs.sam, question["id"], question["version"])
    assert proposee.status_code == 201
    lue = proposee.json()["leftover"]
    assert (lue["state"], lue["version"], lue["proposer"]["is_me"]) == ("proposed", 2, True)
    assert (lue["proposed_choice"], lue["proposed_always"]) == ("take", False)
    assert await la_question(lecteurs.lea) == lue | {"proposer": lue["proposer"] | {"is_me": False}} | {
        "shares": [p | {"person": p["person"] | {"is_me": not p["person"]["is_me"]}} for p in lue["shares"]]
    }
    du_budget = (await lecteurs.lea.lit(BUDGET)).json()["leftover"]
    assert (du_budget["state"], du_budget["proposed_choice"], du_budget["proposed_always"]) == (
        "proposed", "take", False)  # fmt: skip

    accord = await lecteurs.lea.ecrit(
        "POST", f"{PROPOSALS}/{lue['proposal_id']}/answers", {"answer": "accept"}
    )
    assert accord.status_code in {200, 201}
    decidee = await la_question(lecteurs.sam)
    assert (decidee["state"], decidee["choice"], decidee["by_rule"], decidee["proposal_id"]) == (
        "decided", "take", False, None)  # fmt: skip
    assert (decidee["proposed_choice"], decidee["proposed_always"]) == (None, None)


async def test_un_non_se_lit_chez_celui_qui_a_propose(duo: Foyers, lecteurs: Lecteurs) -> None:
    novembre_valide(duo)
    question = await la_question(lecteurs.sam)
    lue = (await propose(lecteurs.sam, question["id"], 1, "deduct")).json()["leftover"]
    await lecteurs.lea.ecrit("POST", f"{PROPOSALS}/{lue['proposal_id']}/answers", {"answer": "refuse"})
    revenue = await la_question(lecteurs.sam)
    assert (revenue["state"], revenue["last_refusal"]["choice"], revenue["last_refusal"]["by"]["is_me"]) == (
        "to_decide", "deduct", False)  # fmt: skip
    assert revenue["last_refusal"]["id"] == lue["proposal_id"]
    assert (await lecteurs.sam.lit(RESTE)).json()["rule_refusal"] is None
    # § 10 : celui qui l'a faite lit le « non » dans sa bulle, puis la question revient pour les deux.
    bulle = (await lecteurs.sam.lit(BUDGET)).json()["bubble"]
    assert (bulle["situation"], bulle["proposal_id"]) == ("proposal_refused", lue["proposal_id"])
    assert (await lecteurs.lea.lit(BUDGET)).json()["bubble"]["situation"] != "proposal_refused"

    vu = await lecteurs.sam.ecrit("POST", f"{PROPOSALS}/{lue['proposal_id']}/acknowledgements")
    assert (vu.status_code, vu.json()) == (201, {"state": "refused"})
    assert (await lecteurs.sam.lit(BUDGET)).json()["bubble"]["situation"] != "proposal_refused"
    assert (await la_question(lecteurs.sam))["last_refusal"]["choice"] == "deduct"


async def test_seul_l_autre_repond_et_seul_l_auteur_retire(duo: Foyers, lecteurs: Lecteurs) -> None:
    novembre_valide(duo)
    question = await la_question(lecteurs.sam)
    proposition = (await propose(lecteurs.sam, question["id"], 1)).json()["leftover"]["proposal_id"]
    reponse = await lecteurs.sam.ecrit("POST", f"{PROPOSALS}/{proposition}/answers", {"answer": "accept"})
    assert refus(reponse) == (403, "auteur_ne_repond_pas")
    assert refus(await lecteurs.lea.ecrit("POST", f"{PROPOSALS}/{proposition}/withdrawals")) == (
        403, "seul_l_auteur_retire")  # fmt: skip
    assert (await lecteurs.sam.ecrit("POST", f"{PROPOSALS}/{proposition}/withdrawals")).status_code in {
        200,
        201,
    }
    assert (await la_question(lecteurs.lea))["state"] == "to_decide"


async def test_une_version_perimee_rend_412_avec_le_reste_a_jour(duo: Foyers, lecteurs: Lecteurs) -> None:
    novembre_valide(duo)
    question = await la_question(lecteurs.sam)
    await propose(lecteurs.sam, question["id"], 1, "cushion")
    await lecteurs.sam.ecrit(
        "POST", f"{PROPOSALS}/{(await la_question(lecteurs.sam))['proposal_id']}/withdrawals"
    )
    perimee = await propose(lecteurs.lea, question["id"], 2)
    assert refus(perimee) == (412, "precondition_echouee")
    assert (perimee.json()["current"]["leftover"]["version"], perimee.json()["current"]["rule"]) == (3, "ask")


async def test_rejouer_la_meme_proposition_rend_200(duo: Foyers, lecteurs: Lecteurs) -> None:
    novembre_valide(duo)
    question = await la_question(lecteurs.sam)
    premiere = await propose(lecteurs.sam, question["id"], 1, "cushion", toujours=True)
    rejeu = await propose(lecteurs.sam, question["id"], 1, "cushion", toujours=True)
    assert (premiere.status_code, rejeu.status_code) == (201, 200)
    assert rejeu.json() == premiere.json()


async def test_les_refus_de_la_proposition(duo: Foyers, lecteurs: Lecteurs) -> None:
    novembre_valide(duo)
    question = await la_question(lecteurs.sam)
    await propose(lecteurs.sam, question["id"], 1)
    assert refus(await propose(lecteurs.lea, question["id"], 2, "cushion")) == (409, "proposition_en_cours")
    assert refus(await propose(lecteurs.sam, "00000000-0000-0000-0000-000000000001", 1)) == (
        404, "reste_introuvable")  # fmt: skip
    assert refus(await propose(lecteurs.ailleurs, question["id"], 2)) == (409, "aucune_place")
    sans_version = await lecteurs.sam.ecrit(
        "POST", f"/api/v1/budget/leftovers/{question['id']}/proposals", {"choice": "take", "always": False}
    )
    assert sans_version.status_code == 428
    inconnu = await lecteurs.sam.ecrit(
        "POST",
        f"/api/v1/budget/leftovers/{question['id']}/proposals",
        {"choice": "split", "always": False},
        **{"If-Match": '"v2"'},
    )
    assert inconnu.status_code == 422


async def test_un_reste_decide_ne_se_repropose_pas(duo: Foyers, lecteurs: Lecteurs) -> None:
    novembre_valide(duo)
    question = await la_question(lecteurs.sam)
    proposition = (await propose(lecteurs.sam, question["id"], 1)).json()["leftover"]["proposal_id"]
    await lecteurs.lea.ecrit("POST", f"{PROPOSALS}/{proposition}/answers", {"answer": "accept"})
    assert refus(await propose(lecteurs.lea, question["id"], 3, "cushion")) == (409, "reste_decide")


async def test_changer_la_regle_se_propose_et_l_autre_l_accepte(lecteurs: Lecteurs) -> None:
    proposee = await lecteurs.sam.ecrit("POST", REGLE, {"rule": "cushion"}, cle="regle-1")
    assert proposee.status_code == 201
    assert proposee.headers["ETag"]
    lue = proposee.json()
    assert (lue["rule"], lue["rule_proposal"]["rule"], lue["rule_proposal"]["proposer"]["is_me"]) == (
        "ask", "cushion", True)  # fmt: skip
    rejouee = await lecteurs.sam.ecrit("POST", REGLE, {"rule": "cushion"})
    assert (rejouee.status_code, rejouee.json()) == (200, lue)

    de_lea = (await lecteurs.lea.lit(RESTE)).json()["rule_proposal"]
    assert de_lea["proposer"]["is_me"] is False
    accord = await lecteurs.lea.ecrit("POST", f"{PROPOSALS}/{de_lea['id']}/answers", {"answer": "accept"})
    assert accord.status_code == 201
    apres = (await lecteurs.sam.lit(RESTE)).json()
    assert (apres["rule"], apres["rule_proposal"]) == ("cushion", None)


async def test_le_non_a_la_regle_se_lit_chez_l_autrice_jusqu_a_l_avoir_vu(lecteurs: Lecteurs) -> None:
    proposee = (await lecteurs.lea.ecrit("POST", REGLE, {"rule": "cushion"})).json()["rule_proposal"]
    non = await lecteurs.sam.ecrit("POST", f"{PROPOSALS}/{proposee['id']}/answers", {"answer": "refuse"})
    assert non.status_code == 201

    assert (await lecteurs.lea.lit(RESTE)).json()["rule_refusal"] == {"id": proposee["id"], "rule": "cushion"}
    assert (await lecteurs.sam.lit(RESTE)).json()["rule_refusal"] is None
    bulle = (await lecteurs.lea.lit(BUDGET)).json()["bubble"]
    assert (bulle["situation"], bulle["proposal_id"]) == ("proposal_refused", proposee["id"])
    assert (await lecteurs.sam.lit(BUDGET)).json()["bubble"]["situation"] != "proposal_refused"

    vu = await lecteurs.lea.ecrit("POST", f"{PROPOSALS}/{proposee['id']}/acknowledgements")
    assert (vu.status_code, vu.json()) == (201, {"state": "refused"})
    assert (await lecteurs.lea.lit(RESTE)).json()["rule_refusal"] is None
    assert (await lecteurs.lea.lit(BUDGET)).json()["bubble"]["situation"] != "proposal_refused"


async def test_le_non_a_la_regle_se_tait_des_qu_une_autre_regle_est_proposee(lecteurs: Lecteurs) -> None:
    refusee = (await lecteurs.lea.ecrit("POST", REGLE, {"rule": "cushion"})).json()["rule_proposal"]
    await lecteurs.sam.ecrit("POST", f"{PROPOSALS}/{refusee['id']}/answers", {"answer": "refuse"})

    suivante = (await lecteurs.sam.ecrit("POST", REGLE, {"rule": "take"})).json()["rule_proposal"]
    assert (await lecteurs.lea.lit(RESTE)).json()["rule_refusal"] is None
    await lecteurs.sam.ecrit("POST", f"{PROPOSALS}/{suivante['id']}/withdrawals")
    assert (await lecteurs.lea.lit(RESTE)).json()["rule_refusal"] is None
    assert (await lecteurs.lea.lit(BUDGET)).json()["bubble"]["situation"] != "proposal_refused"


async def test_les_refus_de_la_regle(lecteurs: Lecteurs) -> None:
    assert refus(await lecteurs.sam.ecrit("POST", REGLE, {"rule": "ask"})) == (409, "regle_inchangee")
    await lecteurs.sam.ecrit("POST", REGLE, {"rule": "take"})
    assert refus(await lecteurs.lea.ecrit("POST", REGLE, {"rule": "deduct"})) == (409, "proposition_en_cours")
    assert refus(await lecteurs.ailleurs.ecrit("POST", REGLE, {"rule": "take"})) == (409, "aucune_place")
    assert (await lecteurs.sam.ecrit("POST", REGLE, {"rule": "split"})).status_code == 422
    assert (await lecteurs.sam.ecrit("POST", REGLE, {})).status_code == 422


async def test_un_debit_etiquete_reprise_du_reste_reprend_la_part(duo: Foyers, lecteurs: Lecteurs) -> None:
    novembre_valide(duo)
    question = await la_question(lecteurs.sam)
    proposition = (await propose(lecteurs.sam, question["id"], 1)).json()["leftover"]["proposal_id"]
    await lecteurs.lea.ecrit("POST", f"{PROPOSALS}/{proposition}/answers", {"answer": "accept"})
    reprise = operation(duo, -3900, "2026-12-04", etat="to_tell")
    deuxieme = operation(duo, -3900, "2026-12-05", etat="to_tell")

    choix = (await lecteurs.sam.lit(f"/api/v1/budget/label-choices?operation_id={reprise}")).json()
    assert "leftover_take" in [c["kind"] for c in choix["choices"]]
    etiquetee = await lecteurs.sam.ecrit(
        "PATCH",
        f"/api/v1/budget/operations/{reprise}",
        {"label": {"kind": "leftover_take"}, "remember_rule": False},
        **{"If-Match": '"v1"'},
    )
    assert etiquetee.status_code == 200
    reprises = [(p["person"]["is_me"], p["taken"]) for p in (await la_question(lecteurs.sam))["shares"]]
    assert reprises == [(True, euros(3900)), (False, euros(0))]

    doublon = await lecteurs.sam.ecrit(
        "PATCH",
        f"/api/v1/budget/operations/{deuxieme}",
        {"label": {"kind": "leftover_take"}, "remember_rule": False},
        **{"If-Match": '"v1"'},
    )
    assert refus(doublon) == (422, "donnees_invalides")
