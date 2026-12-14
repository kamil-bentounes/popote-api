"""Ce que les preuves de charge posent se lit par l'API réelle, puis s'efface sans reste (`ops/_charge.py`).

Les courses des preuves (`ops/preuve_*.py`) partent ici ensemble par l'application en mémoire, comme k6 les
enverrait à l'essai, et se jugent par les mêmes réponses attendues et les mêmes relevés de la base. Chaque
test a sa propre marque : le balayage d'un test ne touche pas les foyers d'un autre qui tourne en même temps.
"""

import asyncio
import sys
from collections import Counter
from collections.abc import AsyncIterator, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _fabrique import Fabrique

from popote_api.infra.db import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import _charge
import mesure_frigo
import mesure_semaine
import preuve_aujourdhui
import preuve_budget
import preuve_courses_sous_charge
import preuve_recettes
import preuve_semaine_frigo

pytestmark = pytest.mark.integration


@pytest.fixture
def banc(fabrique: Fabrique) -> Iterator[_charge.Bench]:
    banc = _charge.Bench(fabrique.admin, mark=f"{_charge.MARK}-test-{uuid4().hex[:8]}")
    yield banc
    banc.sweep()


@pytest.fixture
async def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    async with client_de(application_de_test(base, monkeypatch)) as client:
        yield client


def cookie(personne: _charge.Person) -> dict[str, str]:
    return {"Cookie": f"__Host-popote_session={personne.token}"}


def assert_rien_ne_reste(banc: _charge.Bench) -> None:
    banc.sweep()
    assert banc.leftovers() == {"foyers": 0, "comptes": 0, "sessions": 0}


async def envoie(client: httpx.AsyncClient, ecriture: _charge.Write) -> httpx.Response:
    """Une écriture comme `ops/charge/front.js` l'envoie : ses en-têtes, et deux reprises après un 5xx."""
    en_tetes = {"Origin": _charge.LOCAL.origin, "X-Popote-Client": "web"} | cookie(
        _charge.Person(uuid4(), ecriture.token)
    )
    if ecriture.key is not None:
        en_tetes["Idempotency-Key"] = f'"{ecriture.key}"'
    if ecriture.if_match is not None:
        en_tetes["If-Match"] = ecriture.if_match
    reponse = await client.request(ecriture.method, ecriture.path, json=ecriture.body, headers=en_tetes)
    for reprise in range(2):
        if reponse.status_code not in {502, 503, 504}:
            break
        await asyncio.sleep(float(reponse.headers.get("Retry-After", 2**reprise)))
        reponse = await client.request(ecriture.method, ecriture.path, json=ecriture.body, headers=en_tetes)
    return reponse


def attendue(reponse: httpx.Response, attendues: Sequence[_charge.Outcome]) -> str | None:
    """La réponse attendue que `ops/charge/ensemble.js` reconnaîtrait, ou rien."""
    for attente in attendues:
        if reponse.status_code == attente.status and (
            attente.field is None or reponse.json().get(attente.field) in attente.values
        ):
            return attente.name
    return None


async def course(
    client: httpx.AsyncClient, ecritures: Sequence[_charge.Write], attendues: Sequence[_charge.Outcome]
) -> Counter[str | None]:
    reponses = await asyncio.gather(*(envoie(client, ecriture) for ecriture in ecritures))
    return Counter(attendue(reponse, attendues) for reponse in reponses)


async def relue_sans_changement(client: httpx.AsyncClient, personne: _charge.Person, chemin: str) -> None:
    """Lue, puis relue avec son `ETag` comme `ops/charge/lectures.js` : `304`, sans corps."""
    lue = await client.get(chemin, headers=cookie(personne))
    assert lue.status_code == 200, lue.text
    relue = await client.get(chemin, headers=cookie(personne) | {"If-None-Match": lue.headers["ETag"]})
    assert relue.status_code == 304, relue.text


async def test_vingt_cinq_mange_ensemble_ne_prennent_que_les_dix_parts(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    foyer, membres = preuve_aujourdhui.seed_portions_household(banc)
    personnes = [banc.open_session(membre) for membre in membres]
    appuis = preuve_aujourdhui.taps(personnes, preuve_aujourdhui.today(datetime.now(UTC)))

    comptes = await course(client, appuis, [preuve_aujourdhui.EATEN, preuve_aujourdhui.EXHAUSTED])

    assert comptes == {"manges": preuve_aujourdhui.PORTIONS, "refuses": 25 - preuve_aujourdhui.PORTIONS}
    assert preuve_aujourdhui.portions_left(banc, foyer) == (preuve_aujourdhui.PORTIONS, 0)
    assert_rien_ne_reste(banc)


async def test_les_foyers_d_un_an_se_lisent_puis_s_effacent(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    creation = banc.household_creation()
    membres = preuve_aujourdhui.seed_today_households(banc, 2, datetime.now(UTC))
    personnes = [banc.open_session(membre) for membre in membres]

    for personne in personnes:
        reponse = await client.get("/api/v1/me/today", headers=cookie(personne))
        assert reponse.status_code == 200, reponse.text

    assert len(personnes) == 4
    assert_rien_ne_reste(banc)
    banc.restore_household_creation(creation)
    assert banc.household_creation() == creation


async def test_un_an_de_budget_se_lit_par_les_deux_puis_s_efface(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    membres = preuve_budget.seed_budget_households(banc, 1)
    personnes = [banc.open_session(membre) for membre in membres]

    for personne in personnes:
        reponse = await client.get("/api/v1/me/budget", headers=cookie(personne))
        assert reponse.status_code == 200, reponse.text
        assert reponse.json()["my_share"] is not None, "le budget n'est pas posé : la charge ne lirait rien"

    assert_rien_ne_reste(banc)


def foyers_de(banc: _charge.Bench, personnes: Sequence[UUID]) -> list[UUID]:
    return [
        ligne[0]
        for ligne in banc.connection.execute(
            "select distinct household_id from public.user_profile where id = any(%s)", (list(personnes),)
        )
    ]


async def test_la_semaine_et_le_frigo_d_un_an_se_relisent_en_304_et_leurs_recettes_s_effacent(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    semaine = preuve_semaine_frigo.seed_loaded_households(banc, mesure_semaine.LOAD, 1)
    frigo = preuve_semaine_frigo.seed_loaded_households(banc, mesure_frigo.LOAD, 1)
    foyers = foyers_de(banc, semaine + frigo)
    recettes = banc.count("select count(*) from public.recipe where owner_household_id = any(%s)", (foyers,))

    await relue_sans_changement(client, banc.open_session(semaine[0]), preuve_semaine_frigo.WEEK_PATH)
    await relue_sans_changement(client, banc.open_session(frigo[0]), preuve_semaine_frigo.FRIDGE_PATH)

    assert recettes > 0, "les chargeurs ne posent plus de recette : le balayage ne prouverait rien"
    assert_rien_ne_reste(banc)
    # `recipe` n'a pas de clé vers le foyer : sans le balayage, elles resteraient sur l'essai.
    assert banc.count("select count(*) from public.recipe where owner_household_id = any(%s)", (foyers,)) == 0


async def test_vingt_cinq_jeter_ensemble_jettent_chaque_part_une_fois(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    parts, membres = preuve_semaine_frigo.seed_dish(banc)
    personnes = [banc.open_session(membre) for membre in membres]

    comptes = await course(
        client,
        preuve_semaine_frigo.discards(banc, personnes, parts),
        [preuve_semaine_frigo.DISCARDED, preuve_semaine_frigo.TOO_LATE],
    )

    assert comptes == {"jetes": 10, "refuses": 15}
    assert preuve_semaine_frigo.discarded_in_base(banc, parts) == (10, 10)
    assert_rien_ne_reste(banc)


@pytest.fixture
def foyers_de_courses(banc: _charge.Bench) -> list[preuve_courses_sous_charge.Household]:
    return preuve_courses_sous_charge.seed_households(banc, 2)


async def test_la_liste_chargee_se_relit_en_304_et_vingt_cinq_pris_ne_cochent_qu_une_fois(
    banc: _charge.Bench,
    client: httpx.AsyncClient,
    foyers_de_courses: list[preuve_courses_sous_charge.Household],
) -> None:
    (foyer, _) = foyers_de_courses
    personnes = [banc.open_session(membre) for membre in foyer.members]
    await relue_sans_changement(client, personnes[1], preuve_courses_sous_charge.SHOPPING_LIST_PATH)
    ligne, appuis = preuve_courses_sous_charge.checks(banc, foyer, personnes)

    comptes = await course(
        client, appuis, [preuve_courses_sous_charge.CHECKED, preuve_courses_sous_charge.ALREADY_CHECKED]
    )

    assert comptes == {"coches": 1, "deja_coches": 24}
    assert preuve_courses_sous_charge.stocked_from(banc, foyer, ligne) == 1
    assert_rien_ne_reste(banc)


# Cette course a trouvé le défaut : chaque requête tient sa personne et attend une seconde connexion du même
# pool ; à 7 ensemble sur les 5 connexions des tests, aucune n'avance avant le délai (`503`).
@pytest.mark.xfail(strict=True, reason="#1229 : des « Tout ranger » ensemble affament le pool de l'API")
async def test_vingt_cinq_tout_ranger_ensemble_ne_rangent_qu_une_fois(
    banc: _charge.Bench,
    client: httpx.AsyncClient,
    foyers_de_courses: list[preuve_courses_sous_charge.Household],
) -> None:
    (_, foyer) = foyers_de_courses
    sam, lea = (banc.open_session(membre) for membre in foyer.members)
    session = f"/api/v1/cooking-sessions/{foyer.to_store}"
    # Ce que `ops/charge/rangements.js` fait : une lecture de la proposition, puis chacun son appui.
    lue = await client.get(f"{session}/storage-preview", headers=cookie(sam))
    assert lue.status_code == 200, lue.text
    proposition = lue.json()
    rangement = {
        "dressing_version": proposition["version"],
        "cooked_on": proposition["cooked_on"],
        "placements": proposition["placements"],
        "touch_pantry": True,
        "pantry_corrections": [],
    }
    appuis = []
    for rang in range(preuve_courses_sous_charge.PRESSES):
        cle = str(uuid4())
        appuis.append(
            _charge.Write(
                "POST", f"{session}/storages", (sam, lea)[rang % 2].token, {"key": cle} | rangement, key=cle
            )
        )

    reponses = await asyncio.gather(*(envoie(client, appui) for appui in appuis))

    assert [reponse.status_code for reponse in reponses] == [200] * preuve_courses_sous_charge.PRESSES
    assert len({tuple(reponse.json()["portion_ids"]) for reponse in reponses}) == 1
    rangee = preuve_courses_sous_charge.read_storage(banc, foyer.to_store)
    assert preuve_courses_sous_charge.storage_discrepancy(preuve_courses_sous_charge.PRESSES, rangee) is None
    assert_rien_ne_reste(banc)


async def test_les_recettes_d_un_foyer_se_relisent_en_304_puis_s_effacent(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    (membre,) = preuve_recettes.seed_recipe_households(banc, 1)
    personne = banc.open_session(membre)

    await relue_sans_changement(client, personne, preuve_recettes.RECIPES_PATH)
    siennes = await client.get(f"{preuve_recettes.RECIPES_PATH}?filters=mine", headers=cookie(personne))

    assert siennes.status_code == 200, siennes.text
    assert [recette["title"][:5] for recette in siennes.json()["items"]] == ["Plat "] * 10
    foyers = foyers_de(banc, [membre])
    assert_rien_ne_reste(banc)
    assert banc.count("select count(*) from public.recipe where owner_household_id = any(%s)", (foyers,)) == 0
