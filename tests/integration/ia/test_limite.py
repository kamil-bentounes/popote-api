"""La limite de l'assistant (plan socle 0.5 IA, I4b) : `GET /api/v1/assistant/limite` (P9).

Contre la base réelle : la chaîne de `repondre_directe` n'a qu'un maillon à soi (`popote_available`), qu'un
test met au repos. Les verdicts eux-mêmes sont éprouvés par `tests/db/ia-disponibilite.test.ts`, le refus d'un
tour par `test_sse_base.py` ; ici, ce que la route rend. Données inventées.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _ia import Settings

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

LIMIT = "/api/v1/assistant/limite"


@dataclass
class World:
    sam: Acteur
    lea: Acteur
    orpheline: Acteur
    link: str
    fabrique: Fabrique

    def rest(self) -> None:
        """Le seul maillon de la chaîne au repos pour une heure."""
        self.fabrique.admin.execute(
            "insert into public.ia_maillon_etat (maillon, etat, jusqu_a, motif, depuis)"
            " values (%s, 'repos', public.maintenant() + interval '1 hour', 'essai', public.maintenant())",
            (self.link,),
        )


@pytest.fixture
def world(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, popote_available: str) -> World:
    client = client_de(application_de_test(base, monkeypatch))
    household = fabrique.foyer()

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return World(
        actor(fabrique.personne(household).id),
        actor(fabrique.personne(household).id),
        actor(fabrique.compte()),
        popote_available,
        fabrique,
    )


async def limit(actor: Acteur) -> dict[str, Any]:
    response = await actor.lit(LIMIT)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_popote_disponible_se_lit_normale_avec_ses_restes(world: World) -> None:
    body = await limit(world.sam)

    assert body.keys() == {
        "available",
        "mode",
        "cause",
        "back_at",
        "remaining_day_pct",
        "remaining_month_pct",
        "day_back_at",
        "month_back_at",
        "warn_below_pct",
    }
    assert (body["available"], body["mode"], body["cause"], body["back_at"]) == (True, "normal", None, None)
    assert (body["remaining_day_pct"], body["remaining_month_pct"]) == (100, 100)
    assert datetime.fromisoformat(body["day_back_at"]) < datetime.fromisoformat(body["month_back_at"])


async def test_la_limite_est_celle_du_foyer_et_se_relit_par_son_etag(world: World) -> None:
    first = await world.sam.lit(LIMIT)

    unchanged = await world.lea.client.get(
        LIMIT, headers=world.lea.cookies | {"If-None-Match": first.headers["ETag"]}
    )
    world.rest()
    changed = await world.sam.client.get(
        LIMIT, headers=world.sam.cookies | {"If-None-Match": first.headers["ETag"]}
    )

    assert unchanged.status_code == 304
    assert changed.status_code == 200
    assert changed.json()["mode"] == "rest"


async def test_une_personne_sans_foyer_n_a_pas_de_limite_a_lire(world: World) -> None:
    response = await world.orpheline.lit(LIMIT)

    assert (response.status_code, response.json()["code"]) == (403, "aucun_foyer")


async def test_l_assistant_coupe_se_lit_au_repos_sans_heure(world: World, settings: Settings) -> None:
    settings.set("assistant_actif", {"enabled": False})

    body = await limit(world.sam)

    assert (body["available"], body["mode"], body["cause"], body["back_at"]) == (False, "rest", "off", None)
