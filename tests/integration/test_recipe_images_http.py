"""L'image d'une recette (R13a) : garder la photo du plat sur sa recette, la lire par le relais.

Base locale réelle (les gardes `tg_recipe_photo` et `tg_recipe_image_path` jouent), stockage simulé en mémoire
sous le vrai client. Données inventées.
"""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from io import BytesIO
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _fixtures import PROJET_LOCAL
from fake_storage import FakeStorage
from PIL import Image

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

PROJECT = PROJET_LOCAL
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
# Une trace qu'aucune photo gardée ne doit porter : le ré-encodage retire les métadonnées.
MARKER = "commentaire-a-ne-jamais-garder"


def photo(colour: str = "orange", image_format: str = "JPEG") -> bytes:
    output = BytesIO()
    Image.new("RGB", (64, 48), colour).save(output, format=image_format, comment=MARKER.encode())
    return output.getvalue()


@dataclass
class World:
    client: httpx.AsyncClient
    storage: FakeStorage
    fabrique: Fabrique
    household: UUID
    headers: dict[str, str]
    other_household: UUID
    other_headers: dict[str, str]
    catalogue: list[UUID] = field(default_factory=list)

    def catalogue_recipe(self, image_path: str | None = None) -> UUID:
        recipe = uuid4()
        with self.fabrique.admin.transaction():
            # La garde réserve `catalogue/` au rôle de service ; la fixture se passe des déclencheurs.
            self.fabrique.admin.execute("set local session_replication_role = replica")
            self.fabrique.admin.execute(
                "insert into public.recipe (id, title, origin, source_url, image_path)"
                " values (%s, 'Quiche du catalogue', 'importee', %s, %s)",
                (recipe, f"https://exemple.test/{recipe}", image_path),
            )
        self.catalogue.append(recipe)
        return recipe

    def image_of(self, recipe: UUID) -> tuple[str | None, str | None]:
        row = self.fabrique.admin.execute(
            "select image_path, image_url from public.recipe where id = %s", (recipe,)
        ).fetchone()
        assert row is not None
        return row  # type: ignore[return-value]

    async def put_photo(
        self,
        recipe: UUID,
        content: bytes,
        media_type: str = "image/jpeg",
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return await self.client.put(
            f"/api/v1/recipes/{recipe}/photo",
            content=content,
            headers=WRITE | (headers or self.headers) | {"Content-Type": media_type},
        )

    async def get_image(self, recipe: UUID, headers: dict[str, str] | None = None) -> httpx.Response:
        return await self.client.get(f"/api/v1/images/{recipe}", headers=headers or self.headers)


@pytest.fixture
async def world(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[World]:
    storage = FakeStorage()
    app = application_de_test(base, monkeypatch, supabase_url=PROJECT)
    app.state.storage = storage.client(PROJECT)
    household, other_household = fabrique.foyer(), fabrique.foyer()
    me, other = fabrique.personne(household), fabrique.personne(other_household)
    world = World(
        client_de(app),
        storage,
        fabrique,
        household,
        cookie(fabrique.session(me.id)),
        other_household,
        cookie(fabrique.session(other.id)),
    )
    try:
        yield world
    finally:
        fabrique.admin.execute("delete from public.recipe where id = any(%s)", (world.catalogue,))


async def test_the_photo_of_a_dish_is_kept_on_its_recipe_and_served_by_the_relay(world: World) -> None:
    recipe = world.fabrique.recette(world.household)

    response = await world.put_photo(recipe, photo())

    assert response.status_code == 204
    image_path, image_url = world.image_of(recipe)
    assert image_path is not None
    assert re.fullmatch(rf"{world.household}/{recipe}-[0-9a-f]{{16}}\.jpg", image_path)
    # L'ancienne appli charge encore l'adresse publique : les deux colonnes sont remplies.
    assert image_url == f"{PROJECT}/storage/v1/object/public/photos-des-plats/{image_path}"
    stored, media_type = world.storage.objects[f"photos-des-plats/{image_path}"]
    assert media_type == "image/jpeg"
    assert MARKER.encode() not in stored

    image = await world.get_image(recipe)
    assert image.status_code == 200
    assert (image.content, image.headers["content-type"]) == (stored, "image/jpeg")
    assert image.headers["cache-control"] == "private, no-cache"
    assert image.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert image.headers["x-content-type-options"] == "nosniff"
    sheet = await world.client.get(f"/api/v1/recipes/{recipe}", headers=world.headers)
    assert sheet.json()["image_id"] == str(recipe)


async def test_the_relay_answers_304_to_its_etag_without_reading_the_storage(world: World) -> None:
    recipe = world.fabrique.recette(world.household)
    await world.put_photo(recipe, photo())
    etag = (await world.get_image(recipe)).headers["etag"]
    reads = world.storage.calls.count(("GET", f"photos-des-plats/{world.image_of(recipe)[0]}"))

    again = await world.get_image(recipe, world.headers | {"If-None-Match": etag})

    assert (again.status_code, again.content) == (304, b"")
    assert (again.headers["etag"], again.headers["cache-control"]) == (etag, "private, no-cache")
    assert world.storage.calls.count(("GET", f"photos-des-plats/{world.image_of(recipe)[0]}")) == reads


async def test_a_new_photo_replaces_the_old_one_which_leaves_the_storage(world: World) -> None:
    recipe = world.fabrique.recette(world.household)
    await world.put_photo(recipe, photo("orange"))
    first_path, _ = world.image_of(recipe)
    first_etag = (await world.get_image(recipe)).headers["etag"]

    response = await world.put_photo(recipe, photo("green", "WEBP"), "image/webp")

    assert response.status_code == 204
    second_path, _ = world.image_of(recipe)
    assert second_path != first_path
    assert list(world.storage.objects) == [f"photos-des-plats/{second_path}"]
    replaced = await world.get_image(recipe, world.headers | {"If-None-Match": first_etag})
    assert (replaced.status_code, replaced.headers["content-type"]) == (200, "image/jpeg")


async def test_when_the_old_photo_cannot_leave_the_storage_the_new_one_is_kept_anyway(world: World) -> None:
    recipe = world.fabrique.recette(world.household)
    await world.put_photo(recipe, photo("orange"))
    world.storage.deletes_fail = True

    response = await world.put_photo(recipe, photo("green"))

    assert response.status_code == 204
    assert f"photos-des-plats/{world.image_of(recipe)[0]}" in world.storage.objects


async def test_a_site_image_replaced_by_a_photo_stays_for_the_other_recipes_that_show_it(world: World) -> None:
    recipe = world.fabrique.recette(world.household)
    with world.fabrique.admin.transaction():
        world.fabrique.admin.execute("set local session_replication_role = replica")
        world.fabrique.admin.execute(
            "update public.recipe set image_path = 'catalogue/quiche.webp' where id = %s", (recipe,)
        )
    world.storage.objects["images-des-sites/catalogue/quiche.webp"] = (b"RIFF-webp", "image/webp")

    response = await world.put_photo(recipe, photo())

    assert response.status_code == 204
    assert "images-des-sites/catalogue/quiche.webp" in world.storage.objects
    assert not [call for call in world.storage.calls if call[0] == "DELETE"]


async def test_a_catalogue_recipe_keeps_its_image(world: World) -> None:
    recipe = world.catalogue_recipe()

    response = await world.put_photo(recipe, photo())

    assert (response.status_code, response.json()["code"]) == (403, "recette_du_catalogue")
    assert world.image_of(recipe) == (None, None)
    assert world.storage.objects == {}


async def test_a_recipe_of_another_household_does_not_exist_for_its_photo_or_its_image(world: World) -> None:
    theirs = world.fabrique.recette(world.other_household)
    assert (await world.put_photo(theirs, photo(), headers=world.other_headers)).status_code == 204

    refused = await world.put_photo(theirs, photo("red"))
    hidden = await world.get_image(theirs)

    assert (refused.status_code, refused.json()["code"]) == (404, "recette_introuvable")
    assert (hidden.status_code, hidden.json()["code"]) == (404, "image_introuvable")
    assert len(world.storage.objects) == 1


async def test_an_unreadable_photo_is_refused_before_anything_is_stored(world: World) -> None:
    recipe = world.fabrique.recette(world.household)

    response = await world.put_photo(recipe, b"<svg onload='alert(1)'/>")

    assert (response.status_code, response.json()["code"]) == (422, "lecture_illisible")
    assert world.storage.calls == []
    assert world.image_of(recipe) == (None, None)


async def test_a_recipe_without_a_stored_image_has_none_to_serve(world: World) -> None:
    unknown = await world.get_image(uuid4())
    bare = await world.get_image(world.fabrique.recette(world.household))

    assert (unknown.status_code, unknown.json()["code"]) == (404, "image_introuvable")
    assert (bare.status_code, bare.json()["code"]) == (404, "image_introuvable")
    assert world.storage.calls == []


async def test_the_image_of_a_catalogue_recipe_is_read_from_the_private_bucket(world: World) -> None:
    recipe = world.catalogue_recipe("catalogue/quiche.webp")
    world.storage.objects["images-des-sites/catalogue/quiche.webp"] = (b"RIFF-webp", "image/webp")

    image = await world.get_image(recipe)

    assert (image.status_code, image.content, image.headers["content-type"]) == (
        200,
        b"RIFF-webp",
        "image/webp",
    )


async def test_an_object_missing_from_the_storage_is_not_found(world: World) -> None:
    recipe = world.catalogue_recipe("catalogue/disparue.jpg")

    image = await world.get_image(recipe)

    assert (image.status_code, image.json()["code"]) == (404, "image_introuvable")


async def test_a_storage_out_of_service_answers_503_and_changes_nothing(world: World) -> None:
    recipe = world.fabrique.recette(world.household)
    await world.put_photo(recipe, photo())
    before = world.image_of(recipe)
    world.storage.down = True

    put = await world.put_photo(recipe, photo("green"))
    get = await world.get_image(recipe)

    assert (put.status_code, put.json()["code"]) == (503, "stockage_indisponible")
    assert (get.status_code, get.json()["code"]) == (503, "stockage_indisponible")
    assert world.image_of(recipe) == before


async def test_a_photo_sent_while_its_recipe_is_deleted_leaves_the_storage(world: World) -> None:
    recipe = world.fabrique.recette(world.household)
    world.storage.after_put = lambda: world.fabrique.admin.execute(
        "delete from public.recipe where id = %s", (recipe,)
    )

    response = await world.put_photo(recipe, photo())

    assert (response.status_code, response.json()["code"]) == (404, "recette_introuvable")
    assert world.storage.objects == {}


async def test_a_person_without_a_household_has_no_recipe_photo(world: World) -> None:
    alone = cookie(world.fabrique.session(world.fabrique.compte()))

    put = await world.put_photo(world.fabrique.recette(world.household), photo(), headers=alone)
    get = await world.get_image(world.catalogue_recipe("catalogue/quiche.webp"), alone)

    assert (put.status_code, put.json()["code"]) == (403, "aucun_foyer")
    assert (get.status_code, get.json()["code"]) == (403, "aucun_foyer")
    assert world.storage.calls == []
