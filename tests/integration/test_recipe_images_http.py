"""L'image d'une recette (R13a, R13b) : garder la photo du plat sur sa recette, la lire par le relais.

Base locale réelle (les gardes `tg_recipe_photo` et `tg_recipe_image_path` jouent), stockage simulé en mémoire
sous le vrai client. Données inventées.
"""

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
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
from popote_api.infra.link_reading import LinkRefused, Reason, SiteImage

pytestmark = pytest.mark.integration

PROJECT = PROJET_LOCAL
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
# Une trace qu'aucune photo gardée ne doit porter : le ré-encodage retire les métadonnées.
MARKER = "commentaire-a-ne-jamais-garder"
SITE = "images.exemple.test"


def photo(colour: str = "orange", image_format: str = "JPEG") -> bytes:
    output = BytesIO()
    Image.new("RGB", (64, 48), colour).save(output, format=image_format, comment=MARKER.encode())
    return output.getvalue()


@dataclass
class FakeSite:
    """Les images des sites, rendues sans réseau ; une adresse inconnue est refusée comme par `read_image`."""

    images: dict[str, SiteImage] = field(default_factory=dict)
    calls: list[tuple[str, frozenset[str]]] = field(default_factory=list)
    # Attendue par chaque lecture avant de rendre : deux premiers accès se croisent.
    gate: asyncio.Barrier | None = None

    async def read(self, url: str, hosts: frozenset[str]) -> SiteImage:
        self.calls.append((url, hosts))
        if self.gate is not None:
            await self.gate.wait()
        if url not in self.images:
            raise LinkRefused(Reason.STATUS)
        return self.images[url]


@dataclass
class World:
    client: httpx.AsyncClient
    storage: FakeStorage
    fabrique: Fabrique
    household: UUID
    headers: dict[str, str]
    other_household: UUID
    other_headers: dict[str, str]
    site: FakeSite
    catalogue: list[UUID] = field(default_factory=list)

    def catalogue_recipe(self, image_path: str | None = None, image_url: str | None = None) -> UUID:
        recipe = uuid4()
        with self.fabrique.admin.transaction():
            # La garde réserve `catalogue/` au rôle de service ; la fixture se passe des déclencheurs.
            self.fabrique.admin.execute("set local session_replication_role = replica")
            self.fabrique.admin.execute(
                "insert into public.recipe (id, title, origin, source_url, image_path, image_url)"
                " values (%s, 'Quiche du catalogue', 'importee', %s, %s, %s)",
                (recipe, f"https://exemple.test/{recipe}", image_path, image_url),
            )
        self.catalogue.append(recipe)
        return recipe

    def household_recipe_shown_by(self, image_url: str) -> UUID:
        recipe = self.fabrique.recette(self.household)
        self.show(recipe, image_url)
        return recipe

    def show(self, recipe: UUID, image_url: str) -> None:
        with self.fabrique.admin.transaction():
            # Comme l'ancienne appli ou l'ingestion l'ont écrite : leurs gardes ne sont pas testées ici.
            self.fabrique.admin.execute("set local session_replication_role = replica")
            self.fabrique.admin.execute(
                "update public.recipe set image_url = %s where id = %s", (image_url, recipe)
            )

    def site_copies(self) -> dict[str, tuple[bytes, str]]:
        return {
            key: stored for key, stored in self.storage.objects.items() if key.startswith("images-des-sites/")
        }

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
    storage, site = FakeStorage(), FakeSite()
    app = application_de_test(base, monkeypatch, supabase_url=PROJECT, hotes_des_images=SITE)
    app.state.storage = storage.client(PROJECT)
    # La liste blanche est celle des réglages ; seule la lecture du site est simulée.
    app.state.site_images = replace(app.state.site_images, read_image=site.read)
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
        site,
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


async def test_a_site_image_replaced_by_a_photo_stays_for_the_recipes_that_show_it(world: World) -> None:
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


def dish_photo_url(path: str) -> str:
    return f"{PROJECT}/storage/v1/object/public/photos-des-plats/{path}"


async def test_a_catalogue_image_is_copied_from_its_site_on_first_sight_then_served_from_the_storage(
    world: World,
) -> None:
    url = f"https://{SITE}/quiche.webp"
    world.site.images[url] = SiteImage(b"RIFF\x00\x00\x00\x00WEBP-quiche", "image/webp")
    recipe = world.catalogue_recipe(image_url=url)

    first = await world.get_image(recipe)
    second = await world.get_image(recipe)

    image_path, image_url = world.image_of(recipe)
    assert image_url == url
    assert image_path is not None
    assert re.fullmatch(rf"catalogue/{recipe}-[0-9a-f]{{16}}\.webp", image_path)
    assert world.site_copies() == {
        f"images-des-sites/{image_path}": (world.site.images[url].content, "image/webp")
    }
    assert world.site.calls == [(url, frozenset({SITE}))]
    for response in (first, second):
        assert response.status_code == 200
        assert (response.content, response.headers["content-type"]) == (
            world.site.images[url].content,
            "image/webp",
        )
        assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert first.headers["etag"] == second.headers["etag"]


async def test_two_first_sights_at_once_keep_one_copy_and_remove_the_other(world: World) -> None:
    url = f"https://{SITE}/quiche.jpg"
    world.site.images[url] = SiteImage(b"\xff\xd8\xff-quiche", "image/jpeg")
    world.site.gate = asyncio.Barrier(2)
    recipe = world.catalogue_recipe(image_url=url)

    responses = await asyncio.gather(world.get_image(recipe), world.get_image(recipe))

    image_path, _ = world.image_of(recipe)
    assert [response.status_code for response in responses] == [200, 200]
    assert {response.content for response in responses} == {b"\xff\xd8\xff-quiche"}
    assert list(world.site_copies()) == [f"images-des-sites/{image_path}"]
    assert len(world.site.calls) == 2


async def test_a_site_that_gives_no_image_leaves_the_recipe_without_one_and_is_not_asked_again(
    world: World,
) -> None:
    recipe = world.catalogue_recipe(image_url=f"https://{SITE}/absente.jpg")

    first = await world.get_image(recipe)
    second = await world.get_image(recipe)

    assert (first.status_code, first.json()["code"]) == (404, "image_introuvable")
    assert (second.status_code, second.json()["code"]) == (404, "image_introuvable")
    assert len(world.site.calls) == 1
    assert world.image_of(recipe) == (None, f"https://{SITE}/absente.jpg")
    assert world.storage.calls == []


async def test_a_copy_whose_recipe_changed_image_meanwhile_leaves_the_storage(world: World) -> None:
    url = f"https://{SITE}/quiche.jpg"
    world.site.images[url] = SiteImage(b"\xff\xd8\xff-quiche", "image/jpeg")
    recipe = world.catalogue_recipe(image_url=url)
    world.storage.after_put = lambda: world.show(recipe, f"https://{SITE}/tarte.jpg")

    response = await world.get_image(recipe)

    assert (response.status_code, response.json()["code"]) == (404, "image_introuvable")
    assert world.image_of(recipe) == (None, f"https://{SITE}/tarte.jpg")
    assert world.site_copies() == {}


async def test_a_copy_that_the_storage_cannot_keep_answers_503_and_changes_nothing(world: World) -> None:
    url = f"https://{SITE}/quiche.jpg"
    world.site.images[url] = SiteImage(b"\xff\xd8\xff-quiche", "image/jpeg")
    recipe = world.catalogue_recipe(image_url=url)
    world.storage.down = True

    response = await world.get_image(recipe)

    assert (response.status_code, response.json()["code"]) == (503, "stockage_indisponible")
    assert world.image_of(recipe) == (None, url)


async def test_the_dish_photo_of_the_old_app_is_served_from_its_address_without_any_copy(
    world: World,
) -> None:
    path = f"{world.household}/ancienne-photo.jpg"
    world.storage.objects[f"photos-des-plats/{path}"] = (photo(), "image/jpeg")
    recipe = world.household_recipe_shown_by(dish_photo_url(path))

    response = await world.get_image(recipe)

    assert response.status_code == 200
    assert response.content == world.storage.objects[f"photos-des-plats/{path}"][0]
    assert world.image_of(recipe) == (None, dish_photo_url(path))
    assert world.storage.calls == [("GET", f"photos-des-plats/{path}")]
    assert world.site.calls == []


async def test_a_dish_photo_address_of_another_household_shows_nothing(world: World) -> None:
    path = f"{world.other_household}/leur-photo.jpg"
    world.storage.objects[f"photos-des-plats/{path}"] = (photo(), "image/jpeg")
    mine = world.household_recipe_shown_by(dish_photo_url(path))
    catalogue = world.catalogue_recipe(image_url=dish_photo_url(path))

    responses = [await world.get_image(mine), await world.get_image(catalogue)]

    assert [(response.status_code, response.json()["code"]) for response in responses] == [
        (404, "image_introuvable")
    ] * 2
    assert world.storage.calls == []
    assert world.site.calls == []


async def test_only_the_catalogue_images_are_copied_from_a_site(world: World) -> None:
    url = f"https://{SITE}/quiche.jpg"
    world.site.images[url] = SiteImage(b"\xff\xd8\xff-quiche", "image/jpeg")
    recipe = world.household_recipe_shown_by(url)

    response = await world.get_image(recipe)

    assert (response.status_code, response.json()["code"]) == (404, "image_introuvable")
    assert world.site.calls == []
    assert world.storage.calls == []


async def test_an_image_address_is_a_datum_read_as_such(world: World) -> None:
    # Une adresse qui a l'air d'une consigne, d'un chemin du stockage ou d'une requête n'est qu'une adresse.
    url = f"https://{SITE}/x.jpg?then=catalogue/../{world.other_household}/photo.jpg';drop table recipe;--"
    recipe = world.catalogue_recipe(image_url=url)

    response = await world.get_image(recipe)

    assert (response.status_code, response.json()["code"]) == (404, "image_introuvable")
    assert world.site.calls == [(url, frozenset({SITE}))]
    assert world.image_of(recipe) == (None, url)
    assert world.storage.calls == []
