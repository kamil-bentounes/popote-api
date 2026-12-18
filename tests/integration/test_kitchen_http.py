"""`GET /api/v1/cooking-sessions/{id}/kitchen` de bout en bout (spec § 11.1, § 11.2, K11, A14).

L'écran relit sa cuisine toutes les 3 s : le cuisinier lu est celui de la personne, ou un cuisinier sans
compte qu'elle a ajouté. Données inventées ; chaque cas a son foyer neuf.
"""

from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _plan import ready_session
from test_kitchen_cards import NOW, cook_ids, launched, step
from test_plan_current_http import household_of

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def read_kitchen(
    application: httpx.AsyncClient, headers: dict[str, str], session: UUID, **parameters: Any
) -> httpx.Response:
    return await application.get(
        f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers, params=parameters
    )


def crew(fabrique: Fabrique) -> tuple[UUID, UUID, dict[str, str], UUID]:
    """Une session lancée : le cuisinier 1 est un membre ; le 2, un cuisinier sans compte qu'il a ajouté."""
    session = launched(fabrique)
    member = fabrique.personne(household_of(fabrique, session)).id
    fabrique.admin.execute(
        "update public.cook_session_cook set person_id = %s, display_name = null"
        " where session_id = %s and rank = 1",
        (member, session),
    )
    fabrique.admin.execute(
        "update public.cook_session_cook set added_by = %s where session_id = %s and rank = 2",
        (member, session),
    )
    step(fabrique, session, "mine", 1, 1)
    step(fabrique, session, "guest", 2, 2)
    return session, member, cookie(fabrique.session(member)), UUID(cook_ids(fabrique, session)[2])


def earlier_session_cook(fabrique: Fabrique, session: UUID, **columns: UUID) -> UUID:
    """Le cuisinier 2 d'une autre session du même foyer, que rien ne lance."""
    other = ready_session(fabrique, household_of(fabrique, session))
    cook_id = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session_cook"
        " (id, session_id, person_id, display_name, added_by, rank, present)"
        " values (%s, %s, %s, %s, %s, 2, true)",
        (
            cook_id,
            other,
            columns.get("person_id"),
            None if "person_id" in columns else "Invité d'avant",
            columns.get("added_by"),
        ),
    )
    return cook_id


class TestReading:
    async def test_a_cook_reads_his_card_and_the_others_at_the_server_time(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        kitchen = response.json()
        assert kitchen["session_state"] == "cooking"
        assert (kitchen["current"]["step_id"], kitchen["current"]["given_at"]) == (
            "mine",
            "2026-11-12T18:00:00Z",
        )
        assert kitchen["others"] == [
            {
                "cook_id": str(guest),
                "person_id": None,
                "display_name": "Invité 2",
                "name": "Invité 2",
                "current": {"step_id": "guest", "label_code": None, "text": "Étape guest"},
            }
        ]
        assert kitchen["server_now"] > kitchen["current"]["given_at"]

    async def test_a_step_text_with_html_comes_back_as_written(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        # L'écran l'affiche en texte : l'échapper ici le ferait voir deux fois échappé.
        session, _, headers, _ = crew(fabrique)
        written = '<b>Saisir</b> & <script>alert("plat")</script>'
        fabrique.admin.execute(
            "update public.cook_step_state set text = %s where session_id = %s", (written, session)
        )

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        assert response.headers["Content-Type"] == "application/json"
        kitchen = response.json()
        assert kitchen["current"]["text"] == written
        assert kitchen["others"][0]["current"]["text"] == written

    async def test_the_screen_shared_with_a_guest_reads_the_guest_s_card(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, headers, guest = crew(fabrique)

        response = await read_kitchen(application, headers, session, cook_id=guest)

        assert response.status_code == 200, response.text
        kitchen = response.json()
        assert kitchen["current"]["step_id"] == "guest"
        assert [(other["person_id"], other["current"]["step_id"]) for other in kitchen["others"]] == [
            (str(member), "mine")
        ]

    async def test_a_member_outside_the_crew_reads_the_session_without_a_card(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, _, _ = crew(fabrique)
        outsider = fabrique.personne(household_of(fabrique, session)).id
        earlier_session_cook(fabrique, session, person_id=outsider)

        response = await read_kitchen(application, cookie(fabrique.session(outsider)), session)

        assert response.status_code == 200, response.text
        kitchen = response.json()
        assert (kitchen["current"], kitchen["ahead"]) == (None, [])
        assert [other["display_name"] for other in kitchen["others"]] == [None, None]


class TestMyCook:
    """`my_cook_id` : le cuisinier que le téléphone fait agir (« Je m'en vais »), nul hors de la cuisine ;
    `my_absent_cook_id` : le même hors de la cuisine, qui dit « Je suis là ! » depuis son téléphone."""

    async def test_a_member_reads_his_own_cook(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        assert response.json()["my_cook_id"] == cook_ids(fabrique, session)[1]
        assert response.json()["my_absent_cook_id"] is None

    async def test_the_screen_shared_with_a_guest_reads_the_guest(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)

        response = await read_kitchen(application, headers, session, cook_id=guest)

        assert response.status_code == 200, response.text
        assert response.json()["my_cook_id"] == str(guest)

    async def test_a_member_outside_the_crew_has_none(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, _, _ = crew(fabrique)
        outsider = fabrique.personne(household_of(fabrique, session)).id
        earlier_session_cook(fabrique, session, person_id=outsider)

        response = await read_kitchen(application, cookie(fabrique.session(outsider)), session)

        assert response.status_code == 200, response.text
        assert (response.json()["my_cook_id"], response.json()["my_absent_cook_id"]) == (None, None)

    @pytest.mark.parametrize(
        ("read", "absence"),
        [("his_own", "departed"), ("the_guest", "departed"), ("his_own", "unchecked_at_the_start")],
    )
    async def test_a_cook_out_of_the_kitchen_reads_himself_as_absent(
        self, application: httpx.AsyncClient, fabrique: Fabrique, read: str, absence: str
    ) -> None:
        session, _, headers, guest = crew(fabrique)
        parameters = {"cook_id": guest} if read == "the_guest" else {}
        rank = 2 if parameters else 1
        fabrique.admin.execute(
            "update public.cook_session_cook set present = false, departed_at = %s"
            " where session_id = %s and rank = %s",
            (NOW if absence == "departed" else None, session, rank),
        )

        response = await read_kitchen(application, headers, session, **parameters)

        assert response.status_code == 200, response.text
        assert response.json()["my_cook_id"] is None
        assert response.json()["my_absent_cook_id"] == cook_ids(fabrique, session)[rank]

    async def test_the_screen_shared_with_another_member_reads_his_card(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """« On partage cet écran » (§ 11.1) : la carte de l'autre membre, sur l'écran de l'un."""
        session, _, headers, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        fabrique.admin.execute(
            "update public.cook_session_cook set person_id = %s, display_name = null where session_id = %s"
            " and rank = 2",
            (other, session),
        )
        cook = UUID(cook_ids(fabrique, session)[2])

        response = await read_kitchen(application, headers, session, cook_id=cook)

        assert response.status_code == 200, response.text
        assert response.json()["current"]["step_id"] == "guest"
        assert response.json()["my_cook_id"] == str(cook)


class TestRefusals:
    async def test_a_guest_another_member_added_is_not_his_to_read(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, _, guest = crew(fabrique)
        other = cookie(fabrique.session(fabrique.personne(household_of(fabrique, session)).id))

        response = await read_kitchen(application, other, session, cook_id=guest)

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"

    async def test_an_unknown_cook_is_refused_like_a_guest_of_another(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)

        response = await read_kitchen(application, headers, session, cook_id=uuid4())

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"

    async def test_a_member_s_cook_of_another_session_is_not_read_in_this_one(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        cook = earlier_session_cook(fabrique, session, person_id=other)

        response = await read_kitchen(application, headers, session, cook_id=cook)

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"

    async def test_a_guest_he_added_to_another_session_is_not_read_in_this_one(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, headers, _ = crew(fabrique)
        guest = earlier_session_cook(fabrique, session, added_by=member)

        response = await read_kitchen(application, headers, session, cook_id=guest)

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, _, guest = crew(fabrique)
        stranger = fabrique.foyer()
        headers = cookie(fabrique.session(fabrique.personne(stranger).id))

        for parameters in ({}, {"cook_id": guest}):
            response = await read_kitchen(application, headers, session, **parameters)
            assert response.status_code == 404, response.text
            assert response.json()["code"] == "session_introuvable"


class TestRereading:
    async def test_an_unchanged_kitchen_answers_304_although_the_server_time_moved(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        first = await read_kitchen(application, headers, session)
        second = await read_kitchen(application, headers, session)
        etag = first.headers["ETag"]
        assert second.headers["ETag"] == etag
        assert second.json()["server_now"] != first.json()["server_now"]

        again = await read_kitchen(application, headers | {"If-None-Match": etag}, session)

        assert again.status_code == 304, again.text
        assert (again.headers["ETag"], again.headers["Cache-Control"]) == (etag, "no-store")

    async def test_a_step_done_changes_the_etag(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        etag = (await read_kitchen(application, headers, session)).headers["ETag"]
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'done', done_at = %s"
            " where session_id = %s and step_id = 'mine'",
            (NOW, session),
        )

        response = await read_kitchen(application, headers | {"If-None-Match": etag}, session)

        assert response.status_code == 200, response.text
        assert response.headers["ETag"] != etag
        assert response.json()["current"] is None
        assert response.json()["progress"] == {"done": 1, "total": 2}


class TestDoingWithout:
    async def test_the_kitchen_names_the_foods_this_session_does_without(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        # Le dos d'une carte sans ligne liée lit la fiche de la recette, qui ne connaît pas la session : la
        # cuisine dit de quoi la session fait sans, que l'écran retire de la fiche (spec Cuisiner § 9.4).
        session, _, headers, _ = crew(fabrique)
        other_session = ready_session(fabrique, household_of(fabrique, session))
        emmental, milk, cream, elsewhere = uuid4(), uuid4(), uuid4(), uuid4()
        before = await read_kitchen(application, headers, session)
        for overridden, food, mode in (
            (session, emmental, "without"),
            (session, milk, "have"),
            (session, cream, "without"),
            (other_session, elsewhere, "without"),
        ):
            fabrique.admin.execute(
                "insert into public.cook_need_override (session_id, food_id, mode) values (%s, %s, %s)",
                (overridden, food, mode),
            )

        response = await read_kitchen(
            application, headers | {"If-None-Match": before.headers["ETag"]}, session
        )

        assert before.json()["without_food_ids"] == []
        assert response.status_code == 200, response.text
        assert response.json()["without_food_ids"] == sorted([str(emmental), str(cream)])
