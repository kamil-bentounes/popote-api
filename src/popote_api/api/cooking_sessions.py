"""`/api/v1/cooking-sessions` : créer, lire, régler et annuler une session, retenir, régler et retirer ses
recettes (spec Cuisiner § 4.2, K2).

Chaque écriture appelle une fonction `security definer` de la base, qui valide l'état et la version et rend un
statut ; la route traduit le statut en réponse. Les `POST` et `PATCH` exigent `Idempotency-Key`.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID, uuid4

from fastapi import APIRouter, Path, Request, Response

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.errors import Probleme, reponses_erreur
from popote_api.schemas.cooking_sessions import (
    CookingSession,
    RecipeRetention,
    RecipeServingsChange,
    SessionChange,
    SessionCreation,
    SessionRecipe,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)
# `RouteIdempotente` ne prend que `POST` et `PATCH` : la lecture et le `DELETE`, idempotent, vont ici.
unkeyed_router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"])

SESSION: Final[LiteralString] = """
select s.id, s.version, s.state, s.target_servings, s.day, s.created_on
  from public.cook_session s
 where s.id = %s
"""
# `recipe_id` n'a pas de clé étrangère : une recette supprimée depuis garde sa ligne et son titre copié.
RECIPES: Final[LiteralString] = """
select r.recipe_id, r.title_copy as title, recipe.image_url is not null as pictured, r.servings,
       recipe.yield_servings as recipe_servings
  from public.cook_session_recipe r
  left join public.recipe recipe on recipe.id = r.recipe_id
 where r.session_id = %s and r.dropped_at is null
 order by r.position, r.recipe_id
"""
CREATE: Final[LiteralString] = "select public.cuisiner_cree_une_session(%s, %s, %s, %s) as result"
CHANGE: Final[LiteralString] = "select public.cuisiner_regle_la_session(%s, %s, %s, %s) as result"
CANCEL: Final[LiteralString] = "select public.cuisiner_annule_la_session(%s) as result"
RETAIN: Final[LiteralString] = "select public.cuisiner_retient_une_recette(%s, %s, %s, %s) as result"
SET_SERVINGS: Final[LiteralString] = "select public.cuisiner_regle_les_parts(%s, %s, %s, %s) as result"
DROP: Final[LiteralString] = "select public.cuisiner_retire_une_recette(%s, %s, %s) as result"

NOT_FOUND: Final = Probleme(404, "session_introuvable", "Cette session n'existe pas.")
RECIPE_NOT_FOUND: Final = Probleme(404, "recette_introuvable", "Cette recette n'est pas au menu.")
RECIPE_STARTED: Final = Probleme(
    409, "recette_commencee", "Une étape de cette recette est commencée : elle ne quitte plus le menu."
)
MENU_CLOSED: Final = "La cuisine est lancée ou la session est close : son menu ne change plus."
PAST_DAY: Final = Probleme(422, "jour_passe", "Ce jour est passé : choisis aujourd'hui ou un jour qui vient.")
ETAG: Final = {"ETag": {"description": "La version de la session.", "schema": {"type": "string"}}}


async def _read(member: MembreDuFoyer, session_id: UUID) -> CookingSession:
    curseur = member.personne.curseur
    await curseur.execute(SESSION, (session_id,))
    session = await curseur.fetchone()
    if session is None:
        raise NOT_FOUND
    await curseur.execute(RECIPES, (session_id,))
    recipes = [
        SessionRecipe(
            recipe_id=row["recipe_id"],
            title=row["title"],
            image_id=row["recipe_id"] if row["pictured"] else None,
            servings=row["servings"],
            recipe_servings=row["recipe_servings"],
        )
        for row in await curseur.fetchall()
    ]
    return CookingSession(
        **session, retained_servings=sum(recipe.servings for recipe in recipes), recipes=recipes
    )


async def _call(member: MembreDuFoyer, query: LiteralString, parameters: tuple[Any, ...]) -> dict[str, Any]:
    curseur = member.personne.curseur
    await curseur.execute(query, parameters)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    return result


def _unexpected(result: dict[str, Any]) -> RuntimeError:
    return RuntimeError(f"Statut inattendu de la base : {result['status']}.")


def _state_refused(result: dict[str, Any], detail: str) -> Probleme:
    return Probleme(409, "session_etat_incompatible", detail, extensions={"state": result["state"]})


def _stale(result: dict[str, Any]) -> Probleme:
    return Probleme(
        412,
        "precondition_echouee",
        "La session a changé depuis que tu l'as lue : relis-la avant de réessayer.",
        headers={"ETag": etag_de_version(result["version"])},
    )


def _menu_refused(result: dict[str, Any]) -> Probleme | RuntimeError:
    """Traduit un refus commun au réglage et au retrait d'une recette."""
    match result["status"]:
        case "session_introuvable":
            return NOT_FOUND
        case "version_perimee":
            return _stale(result)
        case "session_etat_incompatible":
            return _state_refused(result, MENU_CLOSED)
        case "recette_introuvable":
            return RECIPE_NOT_FOUND
    return _unexpected(result)


async def _answer(member: MembreDuFoyer, session_id: UUID, response: Response) -> CookingSession:
    session = await _read(member, session_id)
    response.headers["ETag"] = etag_de_version(session.version)
    return session


@router.post(
    "",
    operation_id="create_cooking_session",
    summary="Ouvrir une session de cuisine",
    description=(
        "Une session naît au menu, quels que soient la semaine et le placard. L'identifiant vient du "
        "client : le renvoyer rend la session existante en `200`, un identifiant pris par un autre foyer "
        "est un `409 identifiant_pris`. Avec `reuse` (par défaut), un menu déjà ouvert du foyer est "
        "proposé : `409 session_au_menu_existe` porte son `id` ; `reuse: false` en ouvre un autre. "
        "`422 jour_passe` pour un jour déjà passé."
    ),
    status_code=201,
    response_model=CookingSession,
    responses={
        200: {"model": CookingSession, "description": "La session existait déjà.", "headers": ETAG},
        201: {
            "description": "La session est ouverte.",
            "headers": {
                "Location": {"description": "La ressource de la session.", "schema": {"type": "string"}},
                **ETAG,
            },
        },
        **reponses_erreur(400, 403, 409, 422),
    },
)
async def create_cooking_session(
    creation: SessionCreation, response: Response, member: PersonneDuFoyer
) -> CookingSession:
    result = await _call(
        member, CREATE, (creation.id, creation.target_servings, creation.day, creation.reuse)
    )
    status = result["status"]
    if status == "session_au_menu_existe":
        raise Probleme(
            409,
            "session_au_menu_existe",
            "Un menu est déjà en cours : reprends-le, ou ouvres-en un autre.",
            extensions={"id": result["id"]},
        )
    if status == "identifiant_pris":
        raise Probleme(409, "identifiant_pris", "Cet identifiant est déjà pris : tires-en un autre.")
    if status == "parametre_invalide":
        raise PAST_DAY
    if status == "ok":
        response.headers["Location"] = f"/api/v1/cooking-sessions/{creation.id}"
    elif status == "replay":
        response.status_code = 200
    else:
        raise _unexpected(result)
    return await _answer(member, creation.id, response)


@unkeyed_router.get(
    "/{id}",
    operation_id="get_cooking_session",
    summary="Lire une session de cuisine",
    description=(
        "L'état, les parts voulues et retenues, le jour et les recettes retenues dans l'ordre du menu (les "
        "recettes écartées n'y sont plus). Une session d'un autre foyer est un `404`. L'`ETag` porte la "
        "version, à rendre dans `If-Match` pour régler la session."
    ),
    response_model=CookingSession,
    responses={200: {"headers": ETAG}, **reponses_erreur(403, 404, 422)},
)
async def get_cooking_session(
    response: Response, member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")]
) -> CookingSession:
    return await _answer(member, session_id, response)


@router.patch(
    "/{id}",
    operation_id="change_cooking_session",
    summary="Régler les parts voulues ou le jour",
    description=(
        "`application/merge-patch+json` : `target_servings` (1 à 40, ne se retire pas) et `day` (nul : le "
        "jour de la session). Avant la cuisine seulement (`409 session_etat_incompatible` avec `state`). Un "
        "changement oublie le plan ; un corps qui ne change rien n'écrit rien et rend la session telle "
        "quelle. "
        '`If-Match: "v<version>"` porte la version lue : `428` sans lui, `412` si elle est périmée. '
        "`422 jour_passe` pour un nouveau jour déjà passé."
    ),
    response_model=CookingSession,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={200: {"headers": ETAG}, **reponses_erreur(400, 403, 404, 409, 412, 422, 428)},
)
async def change_cooking_session(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    change: SessionChange,
) -> CookingSession:
    version = exige_une_version(request)
    session = await _read(member, session_id)
    target = session.target_servings if change.target_servings is None else change.target_servings
    day = change.day if "day" in change.model_fields_set else session.day
    # Rien ne change : pas d'écriture, qui avancerait la version et oublierait le plan.
    if (target, day) == (session.target_servings, session.day) and version == session.version:
        response.headers["ETag"] = etag_de_version(session.version)
        return session
    result = await _call(member, CHANGE, (session_id, version, target, day))
    status = result["status"]
    if status == "version_perimee":
        raise _stale(result)
    if status == "session_etat_incompatible":
        raise _state_refused(result, "La cuisine est lancée ou la session est close : elle ne se règle plus.")
    if status == "parametre_invalide":
        raise PAST_DAY
    if status != "ok":
        raise _unexpected(result)
    return await _answer(member, session_id, response)


@router.post(
    "/{id}/cancellations",
    operation_id="cancel_cooking_session",
    summary="Annuler une session de cuisine",
    description=(
        "Avant la cuisine seulement (`409 session_etat_incompatible` avec `state`). Annuler une session déjà "
        "annulée la rend telle quelle. Une session d'un autre foyer est un `404`."
    ),
    response_model=CookingSession,
    responses={200: {"headers": ETAG}, **reponses_erreur(400, 403, 404, 409, 422)},
)
async def cancel_cooking_session(
    response: Response, member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")]
) -> CookingSession:
    result = await _call(member, CANCEL, (session_id,))
    status = result["status"]
    if status == "session_introuvable":
        raise NOT_FOUND
    if status == "session_etat_incompatible":
        raise _state_refused(result, "La cuisine est lancée ou la session est close : elle ne s'annule plus.")
    if status not in {"ok", "replay"}:
        raise _unexpected(result)
    return await _answer(member, session_id, response)


@router.post(
    "/{id}/recipes",
    operation_id="retain_cooking_session_recipe",
    summary="Retenir une recette au menu",
    description=(
        "Ajoute une recette du foyer ou du catalogue au menu, avec ses parts (1 à 20), au bout de la liste. "
        "Le menu change : le plan est oublié et la version avance ; la réponse rend la session et son "
        "`ETag`. Avant la cuisine seulement (`409 session_etat_incompatible` avec `state`). Refus en `409` : "
        "`recette_deja_retenue` (avec ses `servings`), `recette_sans_parts` (la recette ne dit pas pour "
        "combien elle est), `recette_ecartee` (marquée « jamais »), `trop_de_recettes` (avec `max`). Une "
        "recette inconnue ou d'un autre foyer est un `404 recette_introuvable`."
    ),
    response_model=CookingSession,
    responses={200: {"headers": ETAG}, **reponses_erreur(400, 403, 404, 409, 422)},
)
async def retain_cooking_session_recipe(
    retention: RecipeRetention,
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
) -> CookingSession:
    # Le rejeu d'une requête passe par `Idempotency-Key` : l'opération de la base est neuve à chaque appel.
    result = await _call(member, RETAIN, (uuid4(), session_id, retention.recipe_id, retention.servings))
    match result["status"]:
        case "ok":
            return await _answer(member, session_id, response)
        case "session_introuvable":
            raise NOT_FOUND
        case "session_etat_incompatible":
            raise _state_refused(result, MENU_CLOSED)
        case "recette_deja_retenue":
            raise Probleme(
                409,
                "recette_deja_retenue",
                "Cette recette est déjà au menu : règle plutôt ses parts.",
                extensions={"servings": result["servings"]},
            )
        case "recette_introuvable":
            raise Probleme(404, "recette_introuvable", "Cette recette n'existe pas.")
        case "recette_sans_parts":
            raise Probleme(
                409,
                "recette_sans_parts",
                "Cette recette ne dit pas pour combien de parts elle est : complète-la avant de la retenir.",
            )
        case "recette_ecartee":
            raise Probleme(409, "recette_ecartee", "Le foyer a écarté cette recette.")
        case "trop_de_recettes":
            raise Probleme(
                409,
                "trop_de_recettes",
                "Le menu est plein : retires-en une recette avant d'en ajouter une autre.",
                extensions={"max": result["max"]},
            )
    raise _unexpected(result)


@router.patch(
    "/{id}/recipes/{recipe_id}",
    operation_id="change_cooking_session_recipe",
    summary="Régler les parts d'une recette du menu",
    description=(
        "`application/merge-patch+json` : `servings` (1 à 20), seul champ, requis. Avant la cuisine "
        "seulement (`409 session_etat_incompatible` avec `state`). Un changement oublie le plan ; les mêmes "
        "parts n'écrivent rien et rendent la session telle quelle. "
        '`If-Match: "v<version>"` porte la version de la session : `428` sans lui, `412` si elle est '
        "périmée. Une recette absente du menu est un `404 recette_introuvable`."
    ),
    response_model=CookingSession,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={200: {"headers": ETAG}, **reponses_erreur(400, 403, 404, 409, 412, 422, 428)},
)
async def change_cooking_session_recipe(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    recipe_id: UUID,
    change: RecipeServingsChange,
) -> CookingSession:
    version = exige_une_version(request)
    session = await _read(member, session_id)
    unchanged = any(
        recipe.recipe_id == recipe_id and recipe.servings == change.servings for recipe in session.recipes
    )
    # Rien ne change : pas d'écriture, qui avancerait la version et oublierait le plan.
    if unchanged and version == session.version:
        response.headers["ETag"] = etag_de_version(session.version)
        return session
    result = await _call(member, SET_SERVINGS, (session_id, version, recipe_id, change.servings))
    if result["status"] != "ok":
        raise _menu_refused(result)
    return await _answer(member, session_id, response)


@unkeyed_router.delete(
    "/{id}/recipes/{recipe_id}",
    operation_id="drop_cooking_session_recipe",
    summary="Retirer une recette du menu",
    description=(
        "Le menu change : le plan est oublié et la version avance ; la réponse rend la session et son "
        "`ETag`. Avant la cuisine, ou en cuisine tant qu'aucune étape de la recette n'est commencée (finie, "
        "en main ou au minuteur : `409 recette_commencee`) : ses étapes sont laissées tombées et le plan est "
        "recalculé ; hors de là `409 session_etat_incompatible` avec `state`. "
        '`If-Match: "v<version>"` porte la version de la session : `428` sans lui, `412` si elle est '
        "périmée. Une recette absente du menu, ou déjà retirée, est un `404 recette_introuvable`."
    ),
    response_model=CookingSession,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={200: {"headers": ETAG}, **reponses_erreur(403, 404, 409, 412, 422, 428)},
)
async def drop_cooking_session_recipe(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    recipe_id: UUID,
) -> CookingSession:
    version = exige_une_version(request)
    result = await _call(member, DROP, (session_id, version, recipe_id))
    if result["status"] == "recette_commencee":
        raise RECIPE_STARTED
    if result["status"] != "ok":
        raise _menu_refused(result)
    return await _answer(member, session_id, response)
