"""Le compteur de « Popote et moi » (R7, spec foyer-réglages § 9.1) : `GET /api/v1/me/popote-usage`.

Contre la base réelle : la chaîne de `repondre_directe` n'a que les maillons que le test y pose, un payant et,
au besoin, un gratuit plus léger ; les plafonds viennent de la fixture `settings`. Les verdicts eux-mêmes sont
éprouvés par `tests/db/ia-disponibilite.test.ts` ; ici, ce que l'écran en lit. Données inventées.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _ia import DAY_CAP, Settings

from popote_api.formats import PARIS, jour_a_paris
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

USAGE = "/api/v1/me/popote-usage"
WORST_CASE_MICROUSD = 1_000


@dataclass
class World:
    sam: Acteur
    lea: Acteur
    orpheline: Acteur
    household: UUID
    admin: psycopg.Connection[tuple[Any, ...]]

    def link(self, *, paid: bool) -> None:
        """Un maillon de `repondre_directe` : payant à son niveau, ou gratuit et plus léger."""
        self.admin.execute(
            "insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, pire_cas_microusd,"
            " selectionnable, reduit, pire_cas_unites, lignes_requises, lignes_sante)"
            " values ('repondre_directe', %s, %s, 'equivalent', %s, true, %s,"
            " '{\"requests\": 1}', '{}', '{}')",
            (
                1 if paid else 2,
                f"groq/essai-{uuid4().hex[:12]}",
                WORST_CASE_MICROUSD if paid else 0,
                not paid,
            ),
        )

    def spent(self, scope: str, microusd: int) -> None:
        """Une dépense déjà réglée du foyer, sur le jour ou le mois en cours."""
        self.admin.execute(
            "insert into public.ia_quota (portee, household_id, debut, consomme_microusd)"
            " select %(scope)s, %(household)s,"
            " case %(scope)s when 'foyer_jour' then f.debut_jour else f.debut_mois end, %(microusd)s"
            " from private.ia_fenetres(public.maintenant()) f",
            {"scope": scope, "household": self.household, "microusd": microusd},
        )


@pytest.fixture
def world(
    base: Base,
    monkeypatch: pytest.MonkeyPatch,
    fabrique: Fabrique,
    settings: Settings,
    mirror: psycopg.Connection[tuple[Any, ...]],
) -> World:
    del settings  # l'assistant allumé, des plafonds connus, remis après le test
    client = client_de(application_de_test(base, monkeypatch))
    household = fabrique.foyer()

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return World(
        actor(fabrique.personne(household).id),
        actor(fabrique.personne(household).id),
        actor(fabrique.compte()),
        household,
        mirror,
    )


async def usage(actor: Acteur) -> dict[str, Any]:
    response = await actor.lit(USAGE)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_rien_de_depense_laisse_tout_le_jour_et_tout_le_mois(world: World) -> None:
    world.link(paid=True)

    body = await usage(world.sam)

    assert body.keys() == {"today", "month", "blocking", "warn_threshold"}
    assert body["today"].keys() == {"remaining", "unit", "resets_at"}
    assert body["month"].keys() == {"remaining", "unit", "resets_on"}
    assert (body["today"]["remaining"], body["today"]["unit"]) == (100, "percent")
    assert (body["month"]["remaining"], body["month"]["unit"]) == (100, "percent")
    assert body["blocking"] is None


async def test_le_jour_repart_a_6_h_de_paris_et_le_mois_le_1er(world: World) -> None:
    world.link(paid=True)
    windows = world.admin.execute(
        "select fin_jour, fin_mois from private.ia_fenetres(public.maintenant())"
    ).fetchone()
    assert windows is not None

    body = await usage(world.sam)

    resets_at = datetime.fromisoformat(body["today"]["resets_at"])
    resets_on = date.fromisoformat(body["month"]["resets_on"])
    assert resets_at == windows[0]
    assert (resets_at.astimezone(PARIS).hour, resets_at.minute) == (6, 0)
    assert resets_on == jour_a_paris(windows[1])
    assert resets_on.day == 1


async def test_le_reste_du_jour_suit_ce_que_le_foyer_a_depense(world: World) -> None:
    world.link(paid=True)
    world.spent("foyer_jour", DAY_CAP * 3 // 10)

    body = await usage(world.sam)

    assert (body["today"]["remaining"], body["month"]["remaining"]) == (70, 100)
    assert body["blocking"] is None


async def test_le_jour_atteint_bloque_aujourd_hui_quand_rien_d_autre_ne_repond(world: World) -> None:
    world.link(paid=True)
    world.spent("foyer_jour", DAY_CAP)

    body = await usage(world.sam)

    assert (body["today"]["remaining"], body["blocking"]) == (0, "today")
    assert body["month"]["remaining"] > 0


async def test_le_mois_atteint_bloque_le_mois(world: World) -> None:
    world.link(paid=True)
    world.spent("foyer_mois", 10**12)

    body = await usage(world.sam)

    assert (body["month"]["remaining"], body["blocking"]) == (0, "month")


async def test_le_plafond_global_atteint_bloque_le_mois_qu_il_partage(
    world: World, settings: Settings
) -> None:
    world.link(paid=True)
    settings.set("llm_global_monthly_cap_eur", {"amount": 0})

    body = await usage(world.sam)

    assert body["blocking"] == "month"


async def test_un_maillon_plus_leger_qui_repond_encore_ne_bloque_rien(world: World) -> None:
    world.link(paid=True)
    world.link(paid=False)
    world.spent("foyer_jour", DAY_CAP)

    body = await usage(world.sam)

    assert (body["today"]["remaining"], body["blocking"]) == (0, None)


async def test_l_assistant_coupe_n_est_pas_une_limite_atteinte(world: World, settings: Settings) -> None:
    world.link(paid=True)
    settings.set("assistant_actif", {"enabled": False})

    body = await usage(world.sam)

    assert body["blocking"] is None
    assert body["today"]["remaining"] == 100


async def test_un_compte_impossible_ne_rend_aucun_chiffre(world: World) -> None:
    world.link(paid=True)
    world.admin.execute("delete from public.instance_setting where key = 'ia_plafond_jour_microusd'")

    body = await usage(world.sam)

    assert body == {"today": None, "month": None, "blocking": None, "warn_threshold": None}


async def test_le_seuil_jaune_est_celui_du_proprietaire_ou_aucun(world: World, settings: Settings) -> None:
    world.link(paid=True)
    settings.set("ia_seuil_jaune_pct", {"percent": None})
    unset = await usage(world.sam)
    settings.set("ia_seuil_jaune_pct", {"percent": 20})

    body = await usage(world.sam)

    assert (unset["warn_threshold"], body["warn_threshold"]) == (None, 20)


async def test_le_compteur_est_celui_du_foyer_et_se_relit_par_son_etag(world: World) -> None:
    world.link(paid=True)
    first = await world.sam.lit(USAGE)

    unchanged = await world.lea.client.get(
        USAGE, headers=world.lea.cookies | {"If-None-Match": first.headers["ETag"]}
    )
    world.spent("foyer_jour", DAY_CAP // 2)
    changed = await world.sam.client.get(
        USAGE, headers=world.sam.cookies | {"If-None-Match": first.headers["ETag"]}
    )

    assert unchanged.status_code == 304
    assert changed.status_code == 200
    assert changed.json()["today"]["remaining"] == 50


async def test_une_personne_sans_foyer_n_a_pas_de_compteur(world: World) -> None:
    response = await world.orpheline.lit(USAGE)

    assert (response.status_code, response.json()["code"]) == (403, "aucun_foyer")


async def test_sans_session_le_compteur_ne_se_lit_pas(world: World) -> None:
    response = await world.sam.client.get(USAGE)

    assert response.status_code == 401
