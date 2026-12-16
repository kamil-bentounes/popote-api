"""`POST /api/v1/cooking-sessions/{id}/gestures`, `…/gesture-cancellations` et `…/steps/{step_id}/claims` de
bout en bout : « Fait », son annulation et prendre une étape de l'autre (spec § 11.2, K11, A14).

Le geste rend un accusé et l'écran relit sa cuisine ; un refus porte la cuisine à jour. Données inventées ;
chaque cas a son foyer neuf.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from test_kitchen_cards import cook_ids, step
from test_kitchen_http import crew, read_kitchen
from test_plan_current_http import household_of
from test_plan_jobs_http import WRITE

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def press(
    application: httpx.AsyncClient,
    headers: dict[str, str],
    session: UUID,
    target_id: str,
    *,
    key: UUID | None = None,
    **fields: Any,
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/gestures",
        json={"key": str(key or uuid4()), "kind": "done", "target_id": target_id} | fields,
        headers=headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )


async def cancel(
    application: httpx.AsyncClient, headers: dict[str, str], session: UUID, body: dict[str, Any]
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/gesture-cancellations",
        json=body,
        headers=headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )


async def claim(
    application: httpx.AsyncClient, headers: dict[str, str], session: UUID, step_id: str, body: dict[str, Any]
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/steps/{step_id}/claims",
        json=body,
        headers=headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )


async def pressed(
    application: httpx.AsyncClient, headers: dict[str, str], session: UUID, **fields: Any
) -> UUID:
    key = uuid4()
    response = await press(application, headers, session, fields.pop("target_id", "mine"), key=key, **fields)
    assert response.status_code == 200, response.text
    return key


def step_state(fabrique: Fabrique, session: UUID, step_id: str) -> tuple[str, UUID | None]:
    row = fabrique.admin.execute(
        "select state, done_by from public.cook_step_state where session_id = %s and step_id = %s",
        (session, step_id),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


class TestDone:
    async def test_the_current_card_is_done_at_the_server_time(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, headers, _ = crew(fabrique)
        before = datetime.now(UTC)

        response = await press(application, headers, session, "mine")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["step_id"] == "mine"
        assert before - timedelta(seconds=5) <= datetime.fromisoformat(body["done_at"]) <= datetime.now(UTC)
        assert step_state(fabrique, session, "mine") == ("done", member)

    async def test_the_screen_shared_with_a_guest_does_the_guest_s_card(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, headers, guest = crew(fabrique)

        response = await press(application, headers, session, "guest", cook_id=str(guest))

        assert response.status_code == 200, response.text
        assert step_state(fabrique, session, "guest") == ("done", member)

    async def test_the_screen_shared_with_another_member_does_his_card(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """« Chacune avec son Fait » (§ 11.1) : l'étape est faite par qui a appuyé, et lui seul l'annule."""
        session, member, headers, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        fabrique.admin.execute(
            "update public.cook_session_cook set person_id = %s, display_name = null where session_id = %s"
            " and rank = 2",
            (other, session),
        )
        cook = cook_ids(fabrique, session)[2]
        key = uuid4()

        response = await press(application, headers, session, "guest", key=key, cook_id=cook)
        refused = await cancel(application, cookie(fabrique.session(other)), session, {"key": str(key)})

        assert response.status_code == 200, response.text
        assert step_state(fabrique, session, "guest") == ("done", member)
        assert refused.status_code == 403, refused.text
        assert refused.json()["code"] == "geste_d_un_autre_compte"

    async def test_the_same_key_sent_again_answers_the_same_acknowledgement(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        # Une nouvelle `Idempotency-Key` : c'est la clé du geste qui le reconnaît.
        session, _, headers, _ = crew(fabrique)
        key = uuid4()
        first = await press(application, headers, session, "mine", key=key)

        again = await press(application, headers, session, "mine", key=key)

        assert again.status_code == 200, again.text
        assert again.json() == first.json()

    async def test_the_last_done_answers_the_bilan_of_the_cooking(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)
        first = await press(application, headers, session, "guest", cook_id=str(guest))

        last = await press(application, headers, session, "mine")

        assert first.json()["finished"] is None
        assert last.status_code == 200, last.text
        finished = last.json()["finished"]
        assert finished["real_min"] > 0
        assert finished["delta_min"] == finished["real_min"] - finished["planned_min"]
        kitchen = await application.get(f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers)
        assert (kitchen.json()["session_state"], kitchen.json()["finished"]) == ("to_store", finished)


class TestConflicts:
    async def test_the_card_of_another_cook_is_refused_with_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)

        response = await press(application, headers, session, "guest")

        assert response.status_code == 409, response.text
        problem = response.json()
        assert problem["code"] == "etape_deja_prise"
        assert problem["kitchen"]["current"]["step_id"] == "mine"
        assert step_state(fabrique, session, "guest") == ("todo", None)

    async def test_a_step_that_is_not_the_card_is_refused_with_the_kitchen_of_the_cook(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)

        response = await press(application, headers, session, "gone", cook_id=str(guest))

        assert response.status_code == 409, response.text
        problem = response.json()
        assert (problem["code"], problem["detail"]) == (
            "plan_perime",
            "Le plan a changé. Regarde ta nouvelle carte.",
        )
        assert problem["kitchen"]["current"]["step_id"] == "guest"

    async def test_a_paused_session_is_refused_with_its_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        response = await press(application, headers, session, "mine")

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "paused")

    async def test_a_key_of_another_gesture_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)
        key = uuid4()
        await press(application, headers, session, "mine", key=key)

        response = await press(application, headers, session, "guest", key=key, cook_id=str(guest))

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "identifiant_pris"


class TestRefusals:
    async def test_a_guest_another_member_added_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, _, guest = crew(fabrique)
        other = cookie(fabrique.session(fabrique.personne(household_of(fabrique, session)).id))

        response = await press(application, other, session, "guest", cook_id=str(guest))

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"
        assert step_state(fabrique, session, "guest") == ("todo", None)

    async def test_the_gesture_of_another_member_is_not_replayed(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        key = uuid4()
        await press(application, headers, session, "mine", key=key)
        other = cookie(fabrique.session(fabrique.personne(household_of(fabrique, session)).id))

        response = await press(application, other, session, "mine", key=key)

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, _, _ = crew(fabrique)
        stranger = cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))

        response = await press(application, stranger, session, "mine")

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "session_introuvable"

    @pytest.mark.parametrize(
        ("target_id", "fields"),
        [("mine", {"kind": "out"}), ("mine", {"at": "2026-11-12T18:00:00Z"}), ("", {}), ("x" * 201, {})],
        ids=["another_kind", "an_instant", "no_step", "a_step_too_long"],
    )
    async def test_a_malformed_gesture_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique, target_id: str, fields: dict[str, str]
    ) -> None:
        # Le client ne fournit jamais l'heure d'un geste : un champ `at` est refusé.
        session, _, headers, _ = crew(fabrique)

        response = await press(application, headers, session, target_id, **fields)

        assert response.status_code == 422, response.text
        assert step_state(fabrique, session, "mine") == ("todo", None)

    async def test_a_gesture_without_an_idempotency_key_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)

        response = await application.post(
            f"/api/v1/cooking-sessions/{session}/gestures",
            json={"key": str(uuid4()), "kind": "done", "target_id": "mine"},
            headers=headers | WRITE,
        )

        assert response.status_code == 400, response.text
        assert step_state(fabrique, session, "mine") == ("todo", None)


class TestCancellation:
    async def test_the_step_is_to_do_again_and_the_same_cancellation_answers_the_same(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        key = await pressed(application, headers, session)
        before = datetime.now(UTC)

        response = await cancel(application, headers, session, {"key": str(key)})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["step_id"] == "mine"
        assert (
            before - timedelta(seconds=5) <= datetime.fromisoformat(body["cancelled_at"]) <= datetime.now(UTC)
        )
        assert step_state(fabrique, session, "mine") == ("todo", None)
        again = await cancel(application, headers, session, {"key": str(key)})
        assert (again.status_code, again.json()) == (200, body)

    async def test_too_late_it_is_refused_with_the_kitchen_of_the_cook_of_the_step(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        # « après » attend la carte du cuisinier sans compte et devient la carte du membre.
        session, _, headers, guest = crew(fabrique)
        step(fabrique, session, "after", 0, 1, depends_on=("guest",))
        step(fabrique, session, "guest_later", 4, 2)
        key = await pressed(application, headers, session, target_id="guest", cook_id=str(guest))

        response = await cancel(application, headers, session, {"key": str(key)})

        assert response.status_code == 409, response.text
        problem = response.json()
        assert (problem["code"], problem["detail"]) == (
            "annulation_impossible",
            "La suite a déjà été donnée : ce « Fait » ne s'annule plus.",
        )
        assert problem["kitchen"]["current"]["step_id"] == "guest_later"
        assert step_state(fabrique, session, "guest")[0] == "done"

    async def test_the_kitchen_offers_to_undo_only_the_dones_that_still_can_be(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        # « après » attend la carte du cuisinier sans compte : une fois donnée, ce « Fait » ne s'annule plus.
        session, _, headers, guest = crew(fabrique)
        step(fabrique, session, "after", 0, 1, depends_on=("guest",))
        too_late = await pressed(application, headers, session, target_id="guest", cook_id=str(guest))
        in_time = await pressed(application, headers, session, target_id="after")

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        assert response.json()["undoable_dones"] == [str(in_time)]
        assert (await cancel(application, headers, session, {"key": str(too_late)})).status_code == 409

    async def test_a_paused_session_is_refused_with_its_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        key = await pressed(application, headers, session)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        response = await cancel(application, headers, session, {"key": str(key)})

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "paused")

    async def test_the_gesture_of_another_member_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        key = await pressed(application, headers, session)
        other = cookie(fabrique.session(fabrique.personne(household_of(fabrique, session)).id))

        response = await cancel(application, other, session, {"key": str(key)})

        assert response.status_code == 403, response.text
        assert (response.json()["code"], response.json()["detail"]) == (
            "geste_d_un_autre_compte",
            "Ce « Fait » a été envoyé par une autre personne.",
        )
        assert step_state(fabrique, session, "mine")[0] == "done"

    async def test_an_unknown_key_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)

        response = await cancel(application, headers, session, {"key": str(uuid4())})

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "geste_introuvable"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, _ = crew(fabrique)
        key = await pressed(application, headers, session)
        stranger = cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))

        response = await cancel(application, stranger, session, {"key": str(key)})

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "session_introuvable"

    @pytest.mark.parametrize("body", [{}, {"key": str(uuid4()), "at": "2026-11-12T18:00:00Z"}])
    async def test_a_malformed_cancellation_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique, body: dict[str, str]
    ) -> None:
        session, _, headers, _ = crew(fabrique)

        response = await cancel(application, headers, session, body)

        assert response.status_code == 422, response.text


def owner(fabrique: Fabrique, session: UUID, step_id: str) -> int:
    row = fabrique.admin.execute(
        "select cook_index from public.cook_step_state where session_id = %s and step_id = %s",
        (session, step_id),
    ).fetchone()
    assert row is not None
    cook_index: int = row[0]
    return cook_index


class TestClaim:
    async def test_the_kitchen_offers_the_step_and_it_passes_to_the_cook_of_the_person(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)
        step(fabrique, session, "guest_later", 4, 2)
        kitchen = await application.get(f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers)
        assert kitchen.json()["others_todo"] == [
            {"cook_id": str(guest), "step_id": "guest_later", "label_code": None, "text": "Étape guest_later"}
        ]

        response = await claim(application, headers, session, "guest_later", {"helped_cook_id": str(guest)})

        assert (response.status_code, response.json()) == (200, {"step_id": "guest_later"})
        assert owner(fabrique, session, "guest_later") == 1

    async def test_the_card_of_the_other_is_refused_with_the_kitchen_of_the_helper(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        # L'écran partagé du cuisinier sans compte veut prendre la carte en cours du membre.
        session, _, headers, guest = crew(fabrique)
        member_cook = cook_ids(fabrique, session)[1]

        response = await claim(
            application, headers, session, "mine", {"cook_id": str(guest), "helped_cook_id": member_cook}
        )

        assert response.status_code == 409, response.text
        problem = response.json()
        assert (problem["code"], problem["detail"]) == ("etape_deja_prise", "Cette étape est déjà prise.")
        assert problem["kitchen"]["current"]["step_id"] == "guest"
        assert owner(fabrique, session, "mine") == 1

    async def test_a_step_not_to_take_is_refused_with_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)

        response = await claim(application, headers, session, "unknown", {"helped_cook_id": str(guest)})

        assert response.status_code == 409, response.text
        problem = response.json()
        assert (problem["code"], problem["detail"]) == (
            "plan_perime",
            "Le plan a changé : cette étape n'est plus à prendre.",
        )
        assert problem["kitchen"]["current"]["step_id"] == "mine"

    async def test_a_paused_session_is_refused_with_its_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        response = await claim(application, headers, session, "guest", {"helped_cook_id": str(guest)})

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "paused")

    async def test_a_cook_of_someone_else_does_not_take(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, headers, guest = crew(fabrique)

        response = await claim(
            application, headers, session, "guest", {"cook_id": str(uuid4()), "helped_cook_id": str(guest)}
        )

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"

    @pytest.mark.parametrize(
        ("step_id", "body"),
        [
            ("guest", {}),
            ("guest", {"helped_cook_id": str(uuid4()), "at": "2026-11-12T18:00:00Z"}),
            ("x" * 201, {"helped_cook_id": str(uuid4())}),
        ],
    )
    async def test_a_malformed_claim_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique, step_id: str, body: dict[str, str]
    ) -> None:
        session, _, headers, _ = crew(fabrique)

        response = await claim(application, headers, session, step_id, body)

        assert response.status_code == 422, response.text
