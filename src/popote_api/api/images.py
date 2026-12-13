"""L'image d'une recette (voie Recettes R13a ; securite.md § 6.2) : garder la photo du plat, la servir.

`PUT /api/v1/recipes/{id}/photo` garde la photo du plat sur une recette du foyer. La photo est décodée et
ré-encodée en JPEG sans métadonnées (`infra.photos`), posée sous un nom neuf, puis écrite sur la recette :
`image_path`, et son adresse publique dans `image_url`, que l'ancienne appli charge jusqu'à la fermeture.
L'ancienne photo du foyer est retirée ensuite ; une image de site, qui peut en montrer d'autres, reste.
Si l'écriture échoue, la photo neuve est retirée ; si l'ancienne ne part pas, elle reste orpheline : cela
ne coûte que de la place, et c'est journalisé.

`GET /api/v1/images/{id}` sert l'image de la recette `id` depuis le stockage. Elle se lit sous la RLS de la
personne, comme la fiche : une recette d'un autre foyer, même publique, n'a pas d'image pour elle.
L'`ETag` est celui du nom de l'objet, qui change à chaque photo : un `304` ne lit pas le stockage.

Les deux routes appellent le stockage hors de toute transaction (`RouteSansTransaction`).
"""

import asyncio
import logging
import secrets
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Request, Response
from psycopg.rows import DictRow

from popote_api.api.recipes import INTROUVABLE as RECIPE_NOT_FOUND
from popote_api.conditionnel import REPONSE_304, etag_de_contenu, reponse_non_modifiee
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Base
from popote_api.infra.photos import DECODING_POOL, prepare
from popote_api.infra.storage import IMAGE_TYPES, Storage, StorageUnavailable
from popote_api.limites import ATTENTE_APRES_DELAI, RECIPE_PHOTO_TYPES
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

journal = logging.getLogger(__name__)

router = APIRouter(prefix="/images", tags=["cuisiner"], route_class=RouteSansTransaction)
photo_router = APIRouter(prefix="/recipes", tags=["cuisiner"], route_class=RouteSansTransaction)

# Bien en deçà des 25 s de la requête : le réservoir de décodage peut être occupé par d'autres photos.
DECODING_TIMEOUT_S: Final = 5.0
# Le navigateur garde l'image et la redemande à chaque affichage : la réponse est alors un `304`.
CACHE_CONTROL: Final = "private, no-cache"
# Rendue telle quelle, l'image ne doit rien pouvoir exécuter ni être devinée pour autre chose.
IMAGE_HEADERS: Final = {
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "X-Content-Type-Options": "nosniff",
}
BINARY: Final = {"schema": {"type": "string", "format": "binary"}}

NO_HOUSEHOLD: Final = Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
IMAGE_NOT_FOUND: Final = Probleme(404, "image_introuvable", "Cette recette n'a pas d'image.")
CATALOGUE_RECIPE: Final = Probleme(
    403, "recette_du_catalogue", "La photo d'une recette du catalogue ne se change pas."
)
DECODING_TOO_LONG: Final = Probleme(
    503,
    "delai_depasse",
    "La photo a pris trop de temps à lire. Réessaie dans un instant.",
    headers={"Retry-After": str(ATTENTE_APRES_DELAI)},
)

# Sans profil, aucune ligne ; une recette qu'on ne voit pas, ou d'un autre foyer, laisse `recipe` nulle.
RECIPE_IMAGE: Final[LiteralString] = """
select p.household_id, r.id as recipe, r.owner_household_id, r.image_path
  from public.user_profile p
  left join public.recipe r
    on r.id = %(recipe)s and (r.owner_household_id is null or r.owner_household_id = p.household_id)
 where p.id = auth.uid()
"""
# La ligne est prise avant d'être écrite : deux photos gardées ensemble retirent chacune celle qu'elles
# remplacent, et aucune ne reste orpheline. Rien ne revient si la recette est partie entre-temps.
KEEP_PHOTO: Final[LiteralString] = """
with previous as (
  select id, image_path from public.recipe
   where id = %(recipe)s and owner_household_id = %(household)s
     for update
)
update public.recipe r
   set image_path = %(path)s, image_url = %(url)s
  from previous
 where r.id = previous.id
returning previous.image_path as replaced
"""


async def _recipe_image(base: Base, person: UUID, recipe: UUID) -> DictRow:
    async with base.personne(person) as cursor:
        await cursor.execute(RECIPE_IMAGE, {"recipe": recipe})
        row = await cursor.fetchone()
    if row is None:
        raise NO_HOUSEHOLD
    return row


@router.get(
    "/{id}",
    operation_id="get_recipe_image",
    summary="L'image d'une recette",
    description=(
        "`id` est l'`image_id` d'une recette (son identifiant). Rendue avec son type (JPEG, PNG ou "
        "WEBP), `Content-Security-Policy: default-src 'none'; sandbox`, `nosniff`, un `ETag` et "
        "`Cache-Control: private, no-cache` : le navigateur la redemande avec `If-None-Match` et reçoit "
        "`304` tant qu'elle n'a pas changé. Recette inconnue, d'un autre foyer ou sans image : "
        "`404 image_introuvable`."
    ),
    response_class=Response,
    responses={
        200: {
            "description": "L'image.",
            "content": dict.fromkeys(sorted(IMAGE_TYPES), BINARY),
            "headers": {
                "ETag": {"description": "Empreinte de l'image (fort).", "schema": {"type": "string"}}
            },
        },
        304: REPONSE_304,
        **reponses_erreur(403, 404, 422, 503),
    },
)
async def get_recipe_image(
    request: Request,
    person: PersonneDeLaSession,
    recipe_id: Annotated[UUID, Path(alias="id", description="L'`image_id` d'une recette.")],
) -> Response:
    row = await _recipe_image(request.app.state.base, person.id, recipe_id)
    path: str | None = row["image_path"]
    if path is None:
        raise IMAGE_NOT_FOUND
    etag = etag_de_contenu(path.encode())
    if (not_modified := reponse_non_modifiee(request, etag, cache_control=CACHE_CONTROL)) is not None:
        return not_modified
    storage: Storage = request.app.state.storage
    image = await storage.get(path)
    if image is None:
        raise IMAGE_NOT_FOUND
    return Response(
        image.content,
        media_type=image.media_type,
        headers=IMAGE_HEADERS | {"ETag": etag, "Cache-Control": CACHE_CONTROL},
    )


@photo_router.put(
    "/{id}/photo",
    operation_id="put_recipe_photo",
    summary="Garder cette photo pour le plat",
    description=(
        "Le corps est la photo (JPEG, PNG ou WEBP, 4 Mio au plus), gardée en JPEG sans métadonnées à la "
        "place de l'image de la recette ; l'`ETag` de `GET /images/{id}` change. Seulement une recette du "
        "foyer : `403 recette_du_catalogue` sinon. Photo illisible : `422 lecture_illisible`. Rejouer garde "
        "la même photo sous un nom neuf : pas d'`Idempotency-Key`."
    ),
    status_code=204,
    response_class=Response,
    responses={
        204: {"description": "La photo est gardée."},
        **reponses_erreur(403, 404, 413, 415, 422, 503),
    },
    openapi_extra={
        "requestBody": {"required": True, "content": dict.fromkeys(sorted(RECIPE_PHOTO_TYPES), BINARY)}
    },
)
async def put_recipe_photo(
    request: Request,
    person: PersonneDeLaSession,
    recipe_id: Annotated[UUID, Path(alias="id", description="UUID de la recette.")],
) -> Response:
    base: Base = request.app.state.base
    storage: Storage = request.app.state.storage
    row = await _recipe_image(base, person.id, recipe_id)
    if row["recipe"] is None:
        raise RECIPE_NOT_FOUND
    if row["owner_household_id"] is None:
        raise CATALOGUE_RECIPE
    household: UUID = row["household_id"]
    content = await request.body()
    try:
        async with asyncio.timeout(DECODING_TIMEOUT_S):
            photo = await asyncio.get_running_loop().run_in_executor(DECODING_POOL, prepare, content)
    except TimeoutError as error:
        raise DECODING_TOO_LONG from error
    path = f"{household}/{recipe_id}-{secrets.token_hex(8)}.jpg"
    keep = {"recipe": recipe_id, "household": household, "path": path, "url": storage.public_url(path)}
    await storage.put(path, photo.jpeg, "image/jpeg")
    try:
        kept = await _keep(base, person.id, keep)
    except Exception:
        await _remove(storage, path)
        raise
    if kept is None:
        await _remove(storage, path)
        raise RECIPE_NOT_FOUND
    replaced: str | None = kept["replaced"]
    # Seule la photo du foyer lui appartient : l'image d'un site peut montrer d'autres recettes.
    if replaced is not None and replaced.startswith(f"{household}/"):
        await _remove(storage, replaced)
    return Response(status_code=204)


async def _keep(base: Base, person: UUID, keep: dict[str, Any]) -> DictRow | None:
    async with base.personne(person) as cursor:
        await cursor.execute(KEEP_PHOTO, keep)
        return await cursor.fetchone()


async def _remove(storage: Storage, path: str) -> None:
    """Retire un objet que plus rien ne nomme ; s'il reste, il ne coûte que de la place."""
    try:
        await storage.delete(path)
    except StorageUnavailable:
        journal.warning("Une photo orpheline reste dans le stockage.", exc_info=True)
