"""Les fils de l'assistant, de bout en bout (plan socle 0.5 IA, I9a) : le fil de Sam n'est qu'à Sam. Léa, de
son foyer, et Eve, d'un autre, ne le lisent, ne le listent ni ne l'effacent, et ne savent pas qu'il existe
(`404`, jamais `403`) ; une personne sans foyer n'a pas de fil, mais la liste des écrans lui répond.

Données inventées.
"""

from dataclasses import dataclass
from uuid import UUID

import httpx
import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _ia import Settings

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

THREADS = "/api/v1/threads"


@dataclass
class Households:
    sam: Acteur
    lea: Acteur
    eve: Acteur
    orpheline: Acteur
    thread: UUID  # le fil de Sam
    fabrique: Fabrique

    def thread_exists(self) -> bool:
        row = self.fabrique.admin.execute(
            "select count(*) from public.ia_fil where id = %s", (self.thread,)
        ).fetchone()
        return row == (1,)


@pytest.fixture
def households(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, settings: Settings
) -> Households:
    del settings  # l'assistant est allumé
    client = client_de(application_de_test(base, monkeypatch))
    household = fabrique.foyer()
    sam, lea = fabrique.personne(household), fabrique.personne(household)
    eve = fabrique.personne(fabrique.foyer())
    row = fabrique.admin.execute("select private.ia_cree_le_fil(%s, %s)", (household, sam.id)).fetchone()
    assert row is not None

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return Households(
        actor(sam.id), actor(lea.id), actor(eve.id), actor(fabrique.compte()), UUID(str(row[0])), fabrique
    )


def problem(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def listed(actor: Acteur) -> list[str]:
    response = await actor.lit(THREADS)
    assert response.status_code == 200
    return [item["id"] for item in response.json()["items"]]


async def test_sam_lit_liste_et_efface_son_fil(households: Households) -> None:
    sam, thread = households.sam, households.thread

    assert (await sam.lit(f"{THREADS}/{thread}")).status_code == 200
    assert await listed(sam) == [str(thread)]
    assert (await sam.ecrit("DELETE", f"{THREADS}/{thread}")).status_code == 204
    assert not households.thread_exists()


@pytest.mark.parametrize("who", ["lea", "eve"])
async def test_le_fil_de_sam_est_introuvable_pour_les_autres(households: Households, who: str) -> None:
    other: Acteur = getattr(households, who)
    thread = households.thread

    assert problem(await other.lit(f"{THREADS}/{thread}")) == (404, "fil_introuvable")
    assert problem(await other.ecrit("DELETE", f"{THREADS}/{thread}")) == (404, "fil_introuvable")
    assert str(thread) not in await listed(other)
    assert households.thread_exists()


async def test_une_personne_sans_foyer_n_a_aucun_fil(households: Households) -> None:
    orpheline, thread = households.orpheline, households.thread

    for response in (
        await orpheline.ecrit("POST", THREADS),
        await orpheline.lit(THREADS),
        await orpheline.lit(f"{THREADS}/{thread}"),
        await orpheline.ecrit("DELETE", f"{THREADS}/{thread}"),
    ):
        assert problem(response) == (403, "aucun_foyer")
    assert households.thread_exists()


async def test_la_liste_des_ecrans_repond_a_une_personne_sans_foyer(households: Households) -> None:
    response = await households.orpheline.lit("/api/v1/assistant/ecrans")

    assert response.status_code == 200
    assert response.json()["screens"]
