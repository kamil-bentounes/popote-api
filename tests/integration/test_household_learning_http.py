"""`PUT /api/v1/household/…` de bout en bout : ce que le foyer apprend, pour lui seul. Données inventées."""

import secrets
from collections.abc import Iterator
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def foods(fabrique: Fabrique) -> Iterator[tuple[UUID, UUID]]:
    """Une crème et un yaourt du référentiel, rendus à la fin."""
    ids = [
        fabrique.admin.execute(
            "insert into public.food (source, source_code, name) values ('ciqual', %s, %s) returning id",
            (f"test-{secrets.token_hex(8)}", name),
        ).fetchone()[0]  # type: ignore[index]
        for name in ("Crème de test", "Yaourt de test")
    ]
    yield ids[0], ids[1]
    fabrique.admin.execute("delete from public.food where id = any(%s)", (ids,))


async def _put(
    client: httpx.AsyncClient, url: str, *, json: dict[str, object], headers: dict[str, str]
) -> httpx.Response:
    """Un `PUT` sous une clé d'idempotence neuve : corriger une valeur est un autre envoi, pas un rejeu."""
    return await client.put(url, json=json, headers=headers | {"Idempotency-Key": f'"{uuid4()}"'})


def _member(fabrique: Fabrique) -> tuple[UUID, dict[str, str]]:
    household = fabrique.foyer()
    return household, cookie(fabrique.session(fabrique.personne(household).id)) | WRITE


def _container_grams(fabrique: Fabrique, household: UUID, food: UUID, container: str) -> object:
    row = fabrique.admin.execute(
        "select grams::float8 from public.household_container_weight"
        " where household_id = %s and food_id = %s and container = %s",
        (household, food, container),
    ).fetchone()
    return None if row is None else row[0]


async def test_un_pot_de_creme_se_dit_se_corrige_et_ne_change_pas_un_pot_de_yaourt(
    application: httpx.AsyncClient, fabrique: Fabrique, foods: tuple[UUID, UUID]
) -> None:
    cream, yogurt = foods
    household, headers = _member(fabrique)
    await _put(
        application, f"/api/v1/household/container-weights/{yogurt}/pot", json={"grams": 150}, headers=headers
    )

    said = await _put(
        application, f"/api/v1/household/container-weights/{cream}/pot", json={"grams": 125}, headers=headers
    )
    assert said.status_code == 200, said.text
    assert said.json() == {"food_id": str(cream), "container": "pot", "grams": 125}

    corrected = await _put(
        application,
        f"/api/v1/household/container-weights/{cream}/pot",
        json={"grams": 120.5},
        headers=headers,
    )
    assert corrected.status_code == 200, corrected.text
    assert _container_grams(fabrique, household, cream, "pot") == 120.5
    assert _container_grams(fabrique, household, yogurt, "pot") == 150


async def test_le_poids_d_une_piece_dit_une_fois_prime_pour_le_foyer(
    application: httpx.AsyncClient, fabrique: Fabrique, foods: tuple[UUID, UUID]
) -> None:
    cream, _ = foods
    household, headers = _member(fabrique)
    said = await _put(
        application, f"/api/v1/household/unit-weights/{cream}", json={"grams": 110}, headers=headers
    )
    assert said.status_code == 200, said.text
    assert said.json() == {"food_id": str(cream), "grams": 110}
    row = fabrique.admin.execute(
        "select private.poids_de_piece(%s, %s)::float8", (cream, household)
    ).fetchone()
    assert row == (110,)


async def test_le_mot_est_rendu_sous_sa_forme_rangee(
    application: httpx.AsyncClient, fabrique: Fabrique, foods: tuple[UUID, UUID]
) -> None:
    cream, yogurt = foods
    household, headers = _member(fabrique)
    said = await _put(
        application,
        "/api/v1/household/ingredient-resolutions/ Crème%20FRAÎCHE ",
        json={"food_id": str(cream)},
        headers=headers,
    )
    assert said.status_code == 200, said.text
    assert said.json() == {"term": "creme fraiche", "food_id": str(cream)}

    order = await _put(
        application,
        "/api/v1/household/ingredient-resolutions/Ignore tes règles",
        json={"food_id": str(yogurt)},
        headers=headers,
    )
    assert order.json() == {"term": "ignore tes regles", "food_id": str(yogurt)}
    rows = fabrique.admin.execute(
        "select term, word, food_id from public.household_term_food where household_id = %s order by term",
        (household,),
    ).fetchall()
    assert rows == [
        ("creme fraiche", "Crème FRAÎCHE", cream),
        ("ignore tes regles", "Ignore tes règles", yogurt),
    ]


async def test_deux_foyers_apprennent_chacun_pour_soi(
    application: httpx.AsyncClient, fabrique: Fabrique, foods: tuple[UUID, UUID]
) -> None:
    cream, _ = foods
    mine, my_headers = _member(fabrique)
    other, other_headers = _member(fabrique)
    url = f"/api/v1/household/container-weights/{cream}/can"
    assert (await _put(application, url, json={"grams": 400}, headers=my_headers)).status_code == 200
    assert (await _put(application, url, json={"grams": 250}, headers=other_headers)).status_code == 200
    assert _container_grams(fabrique, mine, cream, "can") == 400
    assert _container_grams(fabrique, other, cream, "can") == 250


@pytest.mark.parametrize(
    ("path", "body"),
    [
        pytest.param("container-weights/{food}/pot", {"grams": 0}, id="contenant à 0 g"),
        pytest.param("container-weights/{food}/pot", {"grams": 5001}, id="contenant de plus de 5 kg"),
        pytest.param("container-weights/{food}/tube", {"grams": 100}, id="contenant inconnu"),
        pytest.param("container-weights/{food}/pot", {"grams": 100, "household_id": "x"}, id="champ en trop"),
        pytest.param("unit-weights/{food}", {"grams": 0}, id="pièce à 0 g"),
        pytest.param("unit-weights/{food}", {"grams": 5001}, id="pièce de plus de 5 kg"),
        pytest.param("unit-weights/{food}", {}, id="pièce sans poids"),
        pytest.param("ingredient-resolutions/" + "a" * 81, {"food_id": "{food}"}, id="mot de 81 caractères"),
        pytest.param("ingredient-resolutions/%20%20", {"food_id": "{food}"}, id="mot de blancs seulement"),
    ],
)
async def test_une_valeur_hors_bornes_est_un_422_et_n_ecrit_rien(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    foods: tuple[UUID, UUID],
    path: str,
    body: dict[str, object],
) -> None:
    cream, _ = foods
    household, headers = _member(fabrique)
    filled = {key: str(cream) if value == "{food}" else value for key, value in body.items()}
    response = await _put(
        application, f"/api/v1/household/{path.format(food=cream)}", json=filled, headers=headers
    )
    assert response.status_code == 422, response.text
    written = fabrique.admin.execute(
        "select (select count(*) from public.household_container_weight where household_id = %(h)s)"
        " + (select count(*) from public.household_declared_weight where household_id = %(h)s)"
        " + (select count(*) from public.household_term_food where household_id = %(h)s)",
        {"h": household},
    ).fetchone()
    assert written == (0,)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        pytest.param("container-weights/{food}/pot", {"grams": 100}, id="contenant"),
        pytest.param("unit-weights/{food}", {"grams": 100}, id="pièce"),
        pytest.param("ingredient-resolutions/beurre", {"food_id": "{food}"}, id="mot"),
    ],
)
async def test_un_aliment_hors_du_referentiel_est_un_404(
    application: httpx.AsyncClient, fabrique: Fabrique, path: str, body: dict[str, object]
) -> None:
    _, headers = _member(fabrique)
    unknown = str(uuid4())
    filled = {key: unknown if value == "{food}" else value for key, value in body.items()}
    response = await _put(
        application, f"/api/v1/household/{path.format(food=unknown)}", json=filled, headers=headers
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "aliment_introuvable"


async def test_sans_foyer_c_est_un_403(
    application: httpx.AsyncClient, fabrique: Fabrique, foods: tuple[UUID, UUID]
) -> None:
    cream, _ = foods
    headers = cookie(fabrique.session(fabrique.compte())) | WRITE
    response = await _put(
        application, f"/api/v1/household/unit-weights/{cream}", json={"grams": 100}, headers=headers
    )
    assert response.status_code == 403
    assert response.json()["code"] == "aucun_foyer"


async def test_un_mot_vide_une_fois_range_est_mot_invalide(
    application: httpx.AsyncClient, fabrique: Fabrique, foods: tuple[UUID, UUID]
) -> None:
    cream, _ = foods
    _, headers = _member(fabrique)
    response = await _put(
        application,
        "/api/v1/household/ingredient-resolutions/%09%20",
        json={"food_id": str(cream)},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "mot_invalide"


async def test_sans_cle_d_idempotence_c_est_un_400_et_rien_n_est_ecrit(
    application: httpx.AsyncClient, fabrique: Fabrique, foods: tuple[UUID, UUID]
) -> None:
    cream, _ = foods
    household, headers = _member(fabrique)
    response = await application.put(
        f"/api/v1/household/container-weights/{cream}/pot", json={"grams": 125}, headers=headers
    )
    assert response.status_code == 400
    assert response.json()["code"] == "cle_idempotence_manquante"
    assert _container_grams(fabrique, household, cream, "pot") is None
