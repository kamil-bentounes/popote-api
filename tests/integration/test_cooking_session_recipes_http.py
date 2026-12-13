"""Retenir, régler et retirer les recettes d'une session de bout en bout (spec Cuisiner § 4.2, K2).

Données inventées ; chaque cas a son foyer neuf, effacé à la fin avec ses sessions et ses recettes.
"""

from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

SESSIONS = "/api/v1/cooking-sessions"
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
MERGE_PATCH = {"Content-Type": "application/merge-patch+json"}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def _row(fabrique: Fabrique, sql: str, *parameters: Any) -> tuple[Any, ...]:
    row = fabrique.admin.execute(sql, parameters).fetchone()
    assert row is not None
    return row


def _session(fabrique: Fabrique, household: UUID, *, state: str = "menu") -> UUID:
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 4, current_date)",
        (session, household),
    )
    path = {"menu": [], "cooking": ["ready", "cooking"]}[state]
    _move(fabrique, session, *path)
    return session


def _move(fabrique: Fabrique, session: UUID, *states: str) -> None:
    """Fait suivre à la session ces états, un à un : la machine à états refuse les sauts."""
    for state in states:
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))


def _recipe(fabrique: Fabrique, household: UUID, *, servings: int | None = 4) -> UUID:
    recipe = fabrique.recette(household)
    fabrique.admin.execute("update public.recipe set yield_servings = %s where id = %s", (servings, recipe))
    return recipe


def _retain(fabrique: Fabrique, session: UUID, recipe: UUID, *, servings: int = 4, position: int = 1) -> None:
    fabrique.admin.execute(
        "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)"
        " values (%s, %s, 'copie', %s, %s)",
        (session, recipe, servings, position),
    )


def _version(fabrique: Fabrique, session: UUID) -> int:
    return int(_row(fabrique, "select version from public.cook_session where id = %s", session)[0])


def _epoch(fabrique: Fabrique, session: UUID) -> int:
    """Avance à chaque changement d'une entrée du plan : le plan d'avant est oublié."""
    return int(_row(fabrique, "select inputs_epoch from public.cook_session where id = %s", session)[0])


def _step(fabrique: Fabrique, session: UUID, recipe: UUID, *, state: str) -> None:
    """Une étape du plan lancé, `done` ou `todo`, pour une seule recette."""
    fabrique.admin.execute(
        "insert into public.cook_step_state (session_id, step_id, recipe_ids, origin_step_ids, rank, text,"
        " nature, duration_min, state, done_at)"
        " values (%s, %s, %s, '{o1}', 1, 'Couper', 'hands', 5, %s, case when %s = 'done' then now() end)",
        (session, f"step-{recipe}", [recipe], state, state),
    )


def _key() -> dict[str, str]:
    return {"Idempotency-Key": f'"{uuid4()}"'}


def _servings(response: httpx.Response) -> dict[str, int]:
    return {recipe["recipe_id"]: recipe["servings"] for recipe in response.json()["recipes"]}


class TestRetain:
    async def _retain(
        self,
        application: httpx.AsyncClient,
        fabrique: Fabrique,
        me: UUID,
        session: UUID,
        recipe: UUID,
        *,
        servings: Any = 2,
        key: dict[str, str] | None = None,
    ) -> httpx.Response:
        return await application.post(
            f"{SESSIONS}/{session}/recipes",
            json={"recipe_id": str(recipe), "servings": servings},
            headers=cookie(fabrique.session(me)) | WRITE | (key or _key()),
        )

    async def test_retains_a_recipe_at_the_end_of_the_menu(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, first = _session(fabrique, household), _recipe(fabrique, household)
        second = _recipe(fabrique, household, servings=6)
        _retain(fabrique, session, first, servings=4)
        version, epoch = _version(fabrique, session), _epoch(fabrique, session)
        response = await self._retain(application, fabrique, me, session, second, servings=3)
        assert response.status_code == 200
        assert response.headers["ETag"] == f'"v{version + 1}"'
        assert response.json()["version"] == version + 1
        assert response.json()["retained_servings"] == 7
        title = _row(fabrique, "select title from public.recipe where id = %s", second)[0]
        assert response.json()["recipes"][1] == {
            "recipe_id": str(second),
            "title": title,
            "image_id": None,
            "servings": 3,
            "recipe_servings": 6,
        }
        assert [recipe["recipe_id"] for recipe in response.json()["recipes"]] == [str(first), str(second)]
        assert _epoch(fabrique, session) == epoch + 1

    async def test_a_recipe_dropped_comes_back_at_the_end(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household)
        dropped, kept = _recipe(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, dropped, position=1)
        _retain(fabrique, session, kept, position=2)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = now() where recipe_id = %s", (dropped,)
        )
        response = await self._retain(application, fabrique, me, session, dropped, servings=5)
        assert response.status_code == 200
        assert [recipe["recipe_id"] for recipe in response.json()["recipes"]] == [str(kept), str(dropped)]
        assert _servings(response)[str(dropped)] == 5

    async def test_each_request_retains_its_recipe(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, first, second = (
            _session(fabrique, household),
            _recipe(fabrique, household),
            _recipe(fabrique, household),
        )
        assert (await self._retain(application, fabrique, me, session, first)).status_code == 200
        response = await self._retain(application, fabrique, me, session, second)
        assert response.status_code == 200
        assert _servings(response) == {str(first): 2, str(second): 2}

    async def test_the_same_key_replays_without_retaining_twice(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe, key = _session(fabrique, household), _recipe(fabrique, household), _key()
        first = await self._retain(application, fabrique, me, session, recipe, key=key)
        again = await self._retain(application, fabrique, me, session, recipe, key=key)
        assert (first.status_code, again.status_code) == (200, 200)
        assert again.json() == first.json()
        assert _version(fabrique, session) == first.json()["version"]

    async def test_a_recipe_already_retained_gives_its_servings(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe, servings=6)
        version = _version(fabrique, session)
        response = await self._retain(application, fabrique, me, session, recipe, servings=2)
        assert response.status_code == 409
        assert response.json()["code"] == "recette_deja_retenue"
        assert response.json()["servings"] == 6
        assert _version(fabrique, session) == version

    async def test_a_recipe_without_servings_asks_for_them(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household, servings=None)
        response = await self._retain(application, fabrique, me, session, recipe)
        assert response.status_code == 409
        assert response.json()["code"] == "recette_sans_parts"

    async def test_a_recipe_never_again_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        fabrique.admin.execute(
            "insert into public.recipe_preference (household_id, recipe_id, kind) values (%s, %s, 'never')",
            (household, recipe),
        )
        response = await self._retain(application, fabrique, me, session, recipe)
        assert response.status_code == 409
        assert response.json()["code"] == "recette_ecartee"

    async def test_a_ninth_recipe_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household)
        for position in range(1, 9):
            _retain(fabrique, session, _recipe(fabrique, household), position=position)
        response = await self._retain(application, fabrique, me, session, _recipe(fabrique, household))
        assert response.status_code == 409
        assert response.json()["code"] == "trop_de_recettes"
        assert response.json()["max"] == 8

    async def test_a_recipe_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, theirs = _session(fabrique, household), _recipe(fabrique, fabrique.foyer())
        for recipe in (theirs, uuid4()):
            response = await self._retain(application, fabrique, me, session, recipe)
            assert response.status_code == 404
            assert response.json()["code"] == "recette_introuvable"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        theirs = _session(fabrique, fabrique.foyer())
        response = await self._retain(application, fabrique, me, theirs, _recipe(fabrique, household))
        assert response.status_code == 404
        assert response.json()["code"] == "session_introuvable"
        assert (
            _row(fabrique, "select count(*) from public.cook_session_recipe where session_id = %s", theirs)[0]
            == 0
        )

    async def test_refuses_once_cooking_has_started(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household, state="cooking")
        response = await self._retain(application, fabrique, me, session, _recipe(fabrique, household))
        assert response.status_code == 409
        assert response.json()["code"] == "session_etat_incompatible"
        assert response.json()["state"] == "cooking"

    @pytest.mark.parametrize("servings", [0, 21, None])
    async def test_refuses_servings_out_of_bounds(
        self, application: httpx.AsyncClient, fabrique: Fabrique, servings: Any
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household)
        response = await self._retain(
            application, fabrique, me, session, _recipe(fabrique, household), servings=servings
        )
        assert response.status_code == 422
        assert response.json()["code"] == "donnees_invalides"


class TestServings:
    async def _patch(
        self,
        application: httpx.AsyncClient,
        fabrique: Fabrique,
        me: UUID,
        session: UUID,
        recipe: UUID,
        body: dict[str, Any],
        *,
        version: int | None,
    ) -> httpx.Response:
        condition = {} if version is None else {"If-Match": f'"v{version}"'}
        return await application.patch(
            f"{SESSIONS}/{session}/recipes/{recipe}",
            json=body,
            headers=cookie(fabrique.session(me)) | WRITE | MERGE_PATCH | condition | _key(),
        )

    async def test_sets_the_servings_and_forgets_the_plan(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe, servings=4)
        version, epoch = _version(fabrique, session), _epoch(fabrique, session)
        response = await self._patch(
            application, fabrique, me, session, recipe, {"servings": 10}, version=version
        )
        assert response.status_code == 200
        assert response.headers["ETag"] == f'"v{version + 1}"'
        assert _servings(response) == {str(recipe): 10}
        assert response.json()["retained_servings"] == 10
        assert _epoch(fabrique, session) == epoch + 1

    async def test_the_same_servings_write_nothing(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe, servings=4)
        version, epoch = _version(fabrique, session), _epoch(fabrique, session)
        response = await self._patch(
            application, fabrique, me, session, recipe, {"servings": 4}, version=version
        )
        assert response.status_code == 200
        assert response.headers["ETag"] == f'"v{version}"'
        assert (_version(fabrique, session), _epoch(fabrique, session)) == (version, epoch)

    async def test_requires_the_version_read(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe)
        response = await self._patch(
            application, fabrique, me, session, recipe, {"servings": 2}, version=None
        )
        assert response.status_code == 428

    @pytest.mark.parametrize("servings", [2, 4])
    async def test_a_stale_version_is_refused_with_the_current_one(
        self, application: httpx.AsyncClient, fabrique: Fabrique, servings: int
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe, servings=4)
        version = _version(fabrique, session)
        response = await self._patch(
            application, fabrique, me, session, recipe, {"servings": servings}, version=version + 3
        )
        assert response.status_code == 412
        assert response.headers["ETag"] == f'"v{version}"'

    async def test_a_recipe_not_on_the_menu_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, dropped = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, dropped)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = now() where recipe_id = %s", (dropped,)
        )
        version = _version(fabrique, session)
        for recipe in (dropped, uuid4()):
            response = await self._patch(
                application, fabrique, me, session, recipe, {"servings": 2}, version=version
            )
            assert response.status_code == 404
            assert response.json()["code"] == "recette_introuvable"

    async def test_refuses_once_cooking_has_started(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe)
        fabrique.admin.execute("update public.cook_session set state = 'ready' where id = %s", (session,))
        fabrique.admin.execute("update public.cook_session set state = 'cooking' where id = %s", (session,))
        response = await self._patch(
            application, fabrique, me, session, recipe, {"servings": 2}, version=_version(fabrique, session)
        )
        assert response.status_code == 409
        assert response.json()["code"] == "session_etat_incompatible"
        assert response.json()["state"] == "cooking"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        theirs_household = fabrique.foyer()
        theirs, recipe = _session(fabrique, theirs_household), _recipe(fabrique, theirs_household)
        _retain(fabrique, theirs, recipe, servings=4)
        me = fabrique.personne(fabrique.foyer()).id
        response = await self._patch(
            application, fabrique, me, theirs, recipe, {"servings": 2}, version=_version(fabrique, theirs)
        )
        assert response.status_code == 404
        assert response.json()["code"] == "session_introuvable"
        assert (
            _row(fabrique, "select servings from public.cook_session_recipe where session_id = %s", theirs)[0]
            == 4
        )

    async def test_the_same_servings_on_another_recipe_still_write(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, changed, other = (
            _session(fabrique, household),
            _recipe(fabrique, household),
            _recipe(fabrique, household),
        )
        _retain(fabrique, session, changed, servings=4, position=1)
        _retain(fabrique, session, other, servings=2, position=2)
        version = _version(fabrique, session)
        response = await self._patch(
            application, fabrique, me, session, changed, {"servings": 2}, version=version
        )
        assert response.status_code == 200
        assert response.headers["ETag"] == f'"v{version + 1}"'
        assert _servings(response) == {str(changed): 2, str(other): 2}

    @pytest.mark.parametrize("body", [{}, {"servings": None}, {"servings": 21}])
    async def test_refuses_servings_absent_or_out_of_bounds(
        self, application: httpx.AsyncClient, fabrique: Fabrique, body: dict[str, Any]
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe)
        response = await self._patch(
            application, fabrique, me, session, recipe, body, version=_version(fabrique, session)
        )
        assert response.status_code == 422
        assert response.json()["code"] == "donnees_invalides"


class TestDrop:
    async def _delete(
        self,
        application: httpx.AsyncClient,
        fabrique: Fabrique,
        me: UUID,
        session: UUID,
        recipe: UUID,
        *,
        version: int | None,
    ) -> httpx.Response:
        condition = {} if version is None else {"If-Match": f'"v{version}"'}
        return await application.delete(
            f"{SESSIONS}/{session}/recipes/{recipe}", headers=cookie(fabrique.session(me)) | WRITE | condition
        )

    async def test_drops_a_recipe_and_once_only(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, dropped, kept = (
            _session(fabrique, household),
            _recipe(fabrique, household),
            _recipe(fabrique, household),
        )
        _retain(fabrique, session, dropped, servings=4, position=1)
        _retain(fabrique, session, kept, servings=2, position=2)
        version, epoch = _version(fabrique, session), _epoch(fabrique, session)
        response = await self._delete(application, fabrique, me, session, dropped, version=version)
        assert response.status_code == 200
        assert response.headers["ETag"] == f'"v{version + 1}"'
        assert _servings(response) == {str(kept): 2}
        assert response.json()["retained_servings"] == 2
        assert _epoch(fabrique, session) == epoch + 1
        again = await self._delete(application, fabrique, me, session, dropped, version=version + 1)
        assert again.status_code == 404
        assert again.json()["code"] == "recette_introuvable"

    async def test_requires_the_version_read(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe)
        assert (
            await self._delete(application, fabrique, me, session, recipe, version=None)
        ).status_code == 428
        version = _version(fabrique, session)
        stale = await self._delete(application, fabrique, me, session, recipe, version=version + 1)
        assert stale.status_code == 412
        assert stale.headers["ETag"] == f'"v{version}"'

    async def test_drops_a_recipe_whose_steps_are_not_started_while_cooking(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, dropped, kept = (
            _session(fabrique, household),
            _recipe(fabrique, household),
            _recipe(fabrique, household),
        )
        _retain(fabrique, session, dropped, position=1)
        _retain(fabrique, session, kept, position=2)
        _move(fabrique, session, "ready", "cooking")
        _step(fabrique, session, dropped, state="todo")
        _step(fabrique, session, kept, state="todo")
        response = await self._delete(
            application, fabrique, me, session, dropped, version=_version(fabrique, session)
        )
        assert response.status_code == 200
        assert response.json()["state"] == "cooking"
        assert list(_servings(response)) == [str(kept)]

    async def test_refuses_a_recipe_whose_step_is_done(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe)
        _move(fabrique, session, "ready", "cooking")
        _step(fabrique, session, recipe, state="done")
        version = _version(fabrique, session)
        response = await self._delete(application, fabrique, me, session, recipe, version=version)
        assert response.status_code == 409
        assert response.json()["code"] == "recette_commencee"
        assert _version(fabrique, session) == version

    async def test_refuses_while_the_cooking_is_paused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session, recipe = _session(fabrique, household), _recipe(fabrique, household)
        _retain(fabrique, session, recipe)
        _move(fabrique, session, "ready", "cooking", "paused")
        response = await self._delete(
            application, fabrique, me, session, recipe, version=_version(fabrique, session)
        )
        assert response.status_code == 409
        assert response.json()["code"] == "session_etat_incompatible"
        assert response.json()["state"] == "paused"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        theirs_household = fabrique.foyer()
        theirs, recipe = _session(fabrique, theirs_household), _recipe(fabrique, theirs_household)
        _retain(fabrique, theirs, recipe)
        me = fabrique.personne(fabrique.foyer()).id
        response = await self._delete(
            application, fabrique, me, theirs, recipe, version=_version(fabrique, theirs)
        )
        assert response.status_code == 404
        assert response.json()["code"] == "session_introuvable"
        dropped_at = _row(
            fabrique, "select dropped_at from public.cook_session_recipe where session_id = %s", theirs
        )[0]
        assert dropped_at is None
