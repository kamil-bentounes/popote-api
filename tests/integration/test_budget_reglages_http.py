"""`GET /budget/settings` (C10) : les réglages du budget, lus à deux ; aucune durée de mémoire à régler (D50).

Ce que la lecture dit est éprouvé dans `test_budget_reglages.py` ; ici, la route : le corps validé, l'ETag,
les refus et l'absence de route de durée.
"""

from dataclasses import dataclass
from uuid import UUID

import pytest
from _budget_foyers import Foyers
from _budget_http import Acteur
from _budget_point import commence_avec_les_courses, euros
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

REGLAGES = "/api/v1/budget/settings"


@dataclass
class Lecteurs:
    sam: Acteur
    lea: Acteur
    sans_place: Acteur
    sans_foyer: Acteur


@pytest.fixture
def lecteurs(duo: Foyers, base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> Lecteurs:
    client = client_de(application_de_test(base, monkeypatch))

    def acteur(identifiant: UUID) -> Acteur:
        return Acteur(identifiant, client, cookie(fabrique.session(identifiant)))

    commence_avec_les_courses(duo)
    return Lecteurs(
        acteur(duo.sam),
        acteur(duo.lea),
        acteur(fabrique.personne(fabrique.foyer()).id),
        acteur(fabrique.compte()),
    )


async def test_les_deux_lisent_les_memes_reglages_depuis_leur_place(lecteurs: Lecteurs) -> None:
    de_sam, de_lea = await lecteurs.sam.lit(REGLAGES), await lecteurs.lea.lit(REGLAGES)
    assert (de_sam.status_code, de_lea.status_code) == (200, 200)
    lu = de_sam.json()
    assert (lu["plan"]["state"], lu["memory"], lu["leftover_rule"], lu["bank"], lu["personal_accounts"]) == (
        "posed",
        "one_year",
        "ask",
        None,
        [],
    )
    assert lu["shared_charges"] == {"count": 9, "monthly": euros(146240)}
    assert [(p["slot"], p["person"]["is_me"], p["income_editable"]) for p in lu["seats"]] == [
        (1, True, True),
        (2, False, False),
    ]
    assert de_lea.json() | {"seats": lu["seats"]} == lu


async def test_une_lecture_inchangee_rend_304(lecteurs: Lecteurs) -> None:
    premiere = await lecteurs.lea.lit(REGLAGES)
    inchangee = await lecteurs.lea.client.get(
        REGLAGES, headers=lecteurs.lea.cookies | {"If-None-Match": premiere.headers["ETag"]}
    )
    assert (inchangee.status_code, inchangee.content) == (304, b"")


async def test_sans_place_ou_sans_foyer_les_reglages_se_refusent(lecteurs: Lecteurs) -> None:
    sans_place = await lecteurs.sans_place.lit(REGLAGES)
    sans_foyer = await lecteurs.sans_foyer.lit(REGLAGES)
    assert (sans_place.status_code, sans_place.json()["code"]) == (409, "aucune_place")
    assert (sans_foyer.status_code, sans_foyer.json()["code"]) == (403, "aucun_foyer")


async def test_la_memoire_ne_se_regle_pas(lecteurs: Lecteurs) -> None:
    # Sous `/api/v1/`, une adresse inconnue répond comme une session absente : elle ne dit pas qu'elle manque.
    reponse = await lecteurs.sam.ecrit("PUT", f"{REGLAGES}/retention", {"months": 24})
    assert (reponse.status_code, reponse.json()["code"]) == (401, "pas_de_session")
    assert (await lecteurs.sam.lit(REGLAGES)).status_code == 200
