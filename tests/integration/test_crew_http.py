"""`GET` et `PUT /api/v1/cooking-sessions/{id}/crew` de bout en bout : qui cuisine, avec quoi (spec § 10.1).

Données inventées ; chaque cas a son foyer neuf, effacé à la fin avec ses sessions.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _plan import one

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

STRANGER = str(uuid4())
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
CATALOGUE = [
    ("air_fryer", 1),
    ("autocuiseur", 1),
    ("batteur", 1),
    ("blender", 1),
    ("four", 2),
    ("micro_ondes", 1),
    ("plaques", 4),
    ("robot_cuiseur", 1),
]


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def _session(fabrique: Fabrique, household: UUID, *, days_ago: int = 0, state: str = "menu") -> UUID:
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on, created_at)"
        " values (%s, %s, 4, current_date, %s)",
        (session, household, datetime.now(UTC) - timedelta(days=days_ago)),
    )
    path = {"menu": [], "ready": ["ready"], "cooking": ["ready", "cooking"]}[state]
    for step in path:
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (step, session))
    return session


def _cook(
    fabrique: Fabrique, session: UUID, rank: int, *, person: UUID | None = None, name: str | None = None
) -> None:
    fabrique.admin.execute(
        "insert into public.cook_session_cook (session_id, person_id, display_name, rank)"
        " values (%s, %s, %s, %s)",
        (session, person, name, rank),
    )


def _appliance(fabrique: Fabrique, session: UUID, code: str, places: int, *, available: bool) -> None:
    fabrique.admin.execute(
        "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
        " values (%s, %s, %s, %s)",
        (session, code, places, available),
    )


def _taken(fabrique: Fabrique, session: UUID, code: str) -> None:
    """« Le four est pris » en cuisine : l'appareil allumé au plan s'éteint, avec l'heure de la panne."""
    fabrique.admin.execute(
        "update public.cook_session_appliance set available = false, out_since = now()"
        " where session_id = %s and appliance_code = %s",
        (session, code),
    )


def _version(fabrique: Fabrique, session: UUID) -> int:
    return int(one(fabrique, "select version from public.cook_session where id = %s", session)["version"])


def _catalogue(**chosen: tuple[int, bool]) -> list[dict[str, Any]]:
    """Le catalogue entier, éteint à sa capacité par défaut, sauf les appareils choisis (places, allumé)."""
    appliances = []
    for code, default in CATALOGUE:
        places, available = chosen.get(code, (default, False))
        appliances.append({"code": code, "places": places, "available": available})
    return appliances


async def _put(
    application: httpx.AsyncClient,
    headers: dict[str, str],
    session: UUID,
    body: dict[str, Any],
    if_match: str | None,
) -> httpx.Response:
    conditions = {} if if_match is None else {"If-Match": if_match}
    return await application.put(
        f"/api/v1/cooking-sessions/{session}/crew",
        json=body,
        headers=headers | WRITE | conditions | {"Idempotency-Key": f'"{uuid4()}"'},
    )


async def test_a_first_session_opens_on_me_with_the_oven_and_the_hobs(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    session = _session(fabrique, household)

    response = await application.get(
        f"/api/v1/cooking-sessions/{session}/crew", headers=cookie(fabrique.session(me))
    )

    assert response.status_code == 200, response.text
    assert response.headers["ETag"] == f'"v{_version(fabrique, session)}"'
    assert response.json() == {
        "version": _version(fabrique, session),
        "source": "default",
        "cooks": [{"person_id": str(me), "name": None}],
        "appliances": _catalogue(four=(2, True), plaques=(4, True)),
    }


async def test_a_new_session_opens_on_the_choices_of_the_last_one_still_in_the_household(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    partner = fabrique.personne(household).id
    gone = fabrique.personne(household).id
    older = _session(fabrique, household, days_ago=9)
    _cook(fabrique, older, 1, name="Ancien")
    last = _session(fabrique, household, days_ago=3)
    _cook(fabrique, last, 1, person=gone)
    _cook(fabrique, last, 2, name="Max")
    _cook(fabrique, last, 3, person=partner)
    _appliance(fabrique, last, "four", 1, available=False)
    _appliance(fabrique, last, "autocuiseur", 1, available=True)
    _session(fabrique, household, days_ago=1)
    elsewhere = _session(fabrique, fabrique.foyer())
    _cook(fabrique, elsewhere, 1, name="Voisin")
    fabrique.admin.execute(
        "update public.user_profile set household_id = %s where id = %s", (fabrique.foyer(), gone)
    )
    session = _session(fabrique, household)

    response = await application.get(
        f"/api/v1/cooking-sessions/{session}/crew", headers=cookie(fabrique.session(me))
    )

    assert response.status_code == 200, response.text
    assert response.json()["source"] == "last_session"
    assert response.json()["cooks"] == [
        {"person_id": None, "name": "Max"},
        {"person_id": str(partner), "name": None},
    ]
    assert response.json()["appliances"] == _catalogue(four=(1, False), autocuiseur=(1, True))


async def test_the_last_session_is_the_one_launched_last_not_the_one_created_last(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    partner = fabrique.personne(household).id
    launched_last = _session(fabrique, household, days_ago=3)
    _cook(fabrique, launched_last, 1, person=me)
    _cook(fabrique, launched_last, 2, person=partner)
    created_last = _session(fabrique, household, days_ago=2)
    _cook(fabrique, created_last, 1, name="Marie-Christine")
    for session, hours_ago in ((created_last, 30), (launched_last, 1)):
        fabrique.admin.execute(
            "update public.cook_session set started_at = %s where id = %s",
            (datetime.now(UTC) - timedelta(hours=hours_ago), session),
        )
    session = _session(fabrique, household)

    response = await application.get(
        f"/api/v1/cooking-sessions/{session}/crew", headers=cookie(fabrique.session(me))
    )

    assert response.json()["source"] == "last_session"
    assert response.json()["cooks"] == [
        {"person_id": str(me), "name": None},
        {"person_id": str(partner), "name": None},
    ]


async def test_an_appliance_taken_while_cooking_last_time_is_on_again(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    last = _session(fabrique, household, days_ago=3, state="cooking")
    _cook(fabrique, last, 1, person=me)
    _appliance(fabrique, last, "four", 1, available=True)
    _appliance(fabrique, last, "plaques", 3, available=True)
    _appliance(fabrique, last, "autocuiseur", 1, available=False)
    _taken(fabrique, last, "four")
    session = _session(fabrique, household)

    response = await application.get(
        f"/api/v1/cooking-sessions/{session}/crew", headers=cookie(fabrique.session(me))
    )

    assert response.json()["source"] == "last_session"
    assert response.json()["appliances"] == _catalogue(four=(1, True), plaques=(3, True))


async def test_the_session_taking_the_appliance_reads_it_off(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    session = _session(fabrique, household, state="cooking")
    _cook(fabrique, session, 1, person=me)
    _appliance(fabrique, session, "four", 1, available=True)
    _taken(fabrique, session, "four")

    response = await application.get(
        f"/api/v1/cooking-sessions/{session}/crew", headers=cookie(fabrique.session(me))
    )

    assert response.json()["source"] == "session"
    assert response.json()["appliances"] == _catalogue(four=(1, False))


async def test_a_last_session_whose_cooks_all_left_is_passed_over(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    gone = fabrique.personne(household).id
    older = _session(fabrique, household, days_ago=9)
    _cook(fabrique, older, 1, name="Max")
    last = _session(fabrique, household, days_ago=3)
    _cook(fabrique, last, 1, person=gone)
    fabrique.admin.execute(
        "update public.user_profile set household_id = %s where id = %s", (fabrique.foyer(), gone)
    )
    session = _session(fabrique, household)

    response = await application.get(
        f"/api/v1/cooking-sessions/{session}/crew", headers=cookie(fabrique.session(me))
    )

    assert response.json()["source"] == "last_session"
    assert response.json()["cooks"] == [{"person_id": None, "name": "Max"}]


async def test_putting_the_crew_answers_it_with_the_new_version_and_the_session_keeps_it(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    partner = fabrique.personne(household).id
    headers = cookie(fabrique.session(me))
    session = _session(fabrique, household, state="ready")
    version = _version(fabrique, session)
    body = {
        "cooks": [{"name": "Max"}, {"person_id": str(partner)}],
        "appliances": [{"code": "four", "places": 1, "available": True}],
    }

    put = await _put(application, headers, session, body, f'"v{version}"')
    get = await application.get(f"/api/v1/cooking-sessions/{session}/crew", headers=headers)

    expected = {
        "version": version + 1,
        "source": "session",
        "cooks": [{"person_id": None, "name": "Max"}, {"person_id": str(partner), "name": None}],
        "appliances": _catalogue(four=(1, True)),
    }
    assert (put.status_code, put.json()) == (200, expected), put.text
    assert put.headers["ETag"] == f'"v{version + 1}"'
    assert (get.json(), get.headers["ETag"]) == (expected, f'"v{version + 1}"')


async def test_a_stale_version_is_refused_but_the_same_crew_is_replayed(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    headers = cookie(fabrique.session(me))
    session = _session(fabrique, household)
    version = _version(fabrique, session)
    body = {"cooks": [{"person_id": str(me)}], "appliances": []}
    await _put(application, headers, session, body, f'"v{version}"')

    stale = await _put(application, headers, session, {**body, "cooks": [{"name": "Max"}]}, f'"v{version}"')
    replay = await _put(application, headers, session, body, f'"v{version}"')
    missing = await _put(application, headers, session, body, None)

    assert (stale.status_code, stale.json()["code"]) == (412, "precondition_echouee"), stale.text
    assert stale.headers["ETag"] == f'"v{version + 1}"'
    assert (replay.status_code, replay.json()["version"]) == (200, version + 1), replay.text
    assert (missing.status_code, missing.json()["code"]) == (428, "precondition_requise")


async def test_a_crew_resent_under_its_key_replays_its_answer_and_changes_nothing(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    headers = cookie(fabrique.session(me))
    session = _session(fabrique, household)
    version = _version(fabrique, session)
    url = f"/api/v1/cooking-sessions/{session}/crew"
    sent = headers | WRITE | {"If-Match": f'"v{version}"', "Idempotency-Key": f'"{uuid4()}"'}
    first_body = {"cooks": [{"person_id": str(me)}], "appliances": []}

    first = await application.put(url, json=first_body, headers=sent)
    await _put(
        application, headers, session, {"cooks": [{"name": "Max"}], "appliances": []}, first.headers["ETag"]
    )
    replayed = await application.put(url, json=first_body, headers=sent)

    assert (replayed.status_code, replayed.json()) == (200, first.json())
    assert replayed.headers["ETag"] == first.headers["ETag"]
    current = await application.get(url, headers=headers)
    assert [cook["name"] for cook in current.json()["cooks"]] == ["Max"]


async def test_the_crew_no_longer_changes_once_cooking(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    session = _session(fabrique, household, state="cooking")
    body = {"cooks": [{"person_id": str(me)}], "appliances": []}

    response = await _put(
        application, cookie(fabrique.session(me)), session, body, f'"v{_version(fabrique, session)}"'
    )

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "session_etat_incompatible"
    assert response.json()["state"] == "cooking"


async def test_a_cook_outside_the_household_is_refused(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    neighbour = fabrique.personne(fabrique.foyer()).id
    session = _session(fabrique, household)
    body = {"cooks": [{"person_id": str(me)}, {"person_id": str(neighbour)}], "appliances": []}

    response = await _put(
        application, cookie(fabrique.session(me)), session, body, f'"v{_version(fabrique, session)}"'
    )

    assert (response.status_code, response.json()["code"]) == (409, "cuisinier_hors_du_foyer"), response.text


async def test_a_guest_named_like_a_cook_of_the_crew_is_refused(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    fabrique.admin.execute("update public.user_profile set display_name = 'Sam' where id = %s", (me,))
    session = _session(fabrique, household)
    version = _version(fabrique, session)
    body = {"cooks": [{"person_id": str(me)}, {"name": "sam"}], "appliances": []}

    response = await _put(application, cookie(fabrique.session(me)), session, body, f'"v{version}"')

    assert (response.status_code, response.json()["code"]) == (422, "prenom_deja_la"), response.text
    assert response.json()["detail"] == "Ce prénom est déjà là : donne à l'invité un prénom à lui."
    assert _version(fabrique, session) == version


@pytest.mark.parametrize(
    ("cooks", "appliances", "code"),
    [
        ([], [], "donnees_invalides"),
        ([{"name": n} for n in "ABCDE"], [], "donnees_invalides"),
        ([{"name": "Max", "person_id": str(uuid4())}], [], "donnees_invalides"),
        ([{"name": "x" * 41}], [], "donnees_invalides"),
        ([{"name": "Max"}], [{"code": "four", "places": 9, "available": True}], "donnees_invalides"),
        ([{"name": "   "}], [], "equipage_invalide"),
        ([{"name": "Max"}], [{"code": "barbecue", "places": 1, "available": True}], "equipage_invalide"),
        ([{"person_id": STRANGER}, {"person_id": STRANGER}], [], "equipage_invalide"),
    ],
)
async def test_a_malformed_crew_is_refused(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    cooks: list[dict[str, str]],
    appliances: list[dict[str, Any]],
    code: str,
) -> None:
    household = fabrique.foyer()
    me = fabrique.personne(household).id
    session = _session(fabrique, household)
    version = _version(fabrique, session)
    body = {"cooks": cooks, "appliances": appliances}

    response = await _put(application, cookie(fabrique.session(me)), session, body, f'"v{version}"')

    assert (response.status_code, response.json()["code"]) == (422, code), response.text
    assert _version(fabrique, session) == version


async def test_a_session_of_another_household_is_not_found(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    me = fabrique.personne(fabrique.foyer()).id
    headers = cookie(fabrique.session(me))
    elsewhere = _session(fabrique, fabrique.foyer())
    body = {"cooks": [{"person_id": str(me)}], "appliances": []}

    for session in (elsewhere, uuid4()):
        get = await application.get(f"/api/v1/cooking-sessions/{session}/crew", headers=headers)
        put = await _put(application, headers, session, body, '"v1"')
        assert (get.status_code, get.json()["code"]) == (404, "session_introuvable"), get.text
        assert (put.status_code, put.json()["code"]) == (404, "session_introuvable"), put.text
