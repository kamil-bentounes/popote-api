"""L'écran d'un cuisinier (spec § 11.1, § 11.2, K11) : sa cuisine et ses gestes.

`GET …/kitchen` : une requête, `public.cuisiner_cuisine` dérive les cartes des étapes copiées à « C'est
parti ! », à l'heure de la base. L'écran la relit toutes les 3 s : `ETag` fort sur l'état sans l'heure du
serveur, qui change à chaque lecture, et `304`.

`POST …/gestures` : le geste et sa clé s'écrivent dans `public.cuisiner_fait`, sous le verrou de la session.
Il rend un accusé et l'écran relit sa cuisine ; un refus porte la cuisine à jour, que l'écran affiche sans
relecture. `POST …/gesture-cancellations` annule un « Fait » par sa clé, dans
`public.cuisiner_annule_un_fait` ; `POST …/steps/{step_id}/claims` prend une étape d'un autre cuisinier, dans
`public.cuisiner_prend_une_etape` ; `POST …/forced-finishes` finit la cuisine sans les étapes qui restent,
dans `public.cuisiner_termine_quand_meme`.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from popote_api.api.plans import NOT_FOUND
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.kitchen import (
    ForcedFinish,
    Gesture,
    GestureCancellation,
    GestureCancelled,
    Kitchen,
    SessionEnded,
    StepClaim,
    StepClaimed,
    StepDone,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"])
gestures_router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

KITCHEN: Final[LiteralString] = "select public.cuisiner_cuisine(%s, %s) as result"
DONE: Final[LiteralString] = "select public.cuisiner_fait(%s, %s, %s, %s) as result"
UNDO: Final[LiteralString] = "select public.cuisiner_annule_un_fait(%s, %s) as result"
CLAIM: Final[LiteralString] = "select public.cuisiner_prend_une_etape(%s, %s, %s, %s) as result"
FORCED_FINISH: Final[LiteralString] = "select public.cuisiner_termine_quand_meme(%s, %s) as result"
FOREIGN_COOK: Final = Probleme(
    403,
    "geste_d_un_autre_compte",
    "Ce cuisinier n'est pas le tien ni un cuisinier sans compte que tu as ajouté.",
)


@router.get(
    "/{id}/kitchen",
    operation_id="get_cooking_kitchen",
    summary="La cuisine d'un cuisinier : sa carte, la suite, les autres, les minuteurs",
    description=(
        "Le cuisinier lu est celui de la personne, ou `cook_id`, un cuisinier sans compte qu'elle a "
        "ajouté (« On partage cet écran »). Sa carte en cours est sa première étape à faire dont tout ce "
        "qu'elle attend est fini ; sans elle, `waiting_for` dit ce qui manque. Le prénom d'un cuisinier sans "
        "compte n'est rendu qu'à qui l'a ajouté. Une personne du foyer hors de l'équipage lit la session "
        "sans carte. Une fois la dernière étape finie, `finished` porte le bilan. À relire toutes les 3 s "
        "avec `If-None-Match`. `403 geste_d_un_autre_compte` pour un autre `cook_id`, `404 "
        "session_introuvable` hors du foyer."
    ),
    response_model=Kitchen,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {
                "ETag": {
                    "description": "Empreinte du contenu, sans `server_now` (fort).",
                    "schema": {"type": "string"},
                }
            }
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 404, 412, 422),
    },
)
async def read_kitchen(
    request: Request,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    cook_id: Annotated[
        UUID | None, Query(description="Un cuisinier sans compte ajouté par la personne.")
    ] = None,
) -> Response:
    body = await _kitchen(member.personne.curseur, session_id, cook_id)
    state = {key: value for key, value in body.items() if key != "server_now"}
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(state).body)), body)


@gestures_router.post(
    "/{id}/gestures",
    operation_id="post_cooking_gesture",
    summary="« Fait » sur la carte en cours",
    description=(
        "Marque faite la carte en cours du cuisinier, à l'heure du serveur, et démarre les minuteurs des "
        "étapes qui se font seules qu'elle libère. Si c'était la dernière étape, la session passe à ranger "
        "et `finished` porte le bilan (« C'est cuit ! »). `key` est l'identifiant du geste : la même clé "
        "rejouée par la même personne rend le même accusé sans rien refaire. L'écran relit ensuite sa "
        "cuisine. `409 etape_deja_prise` pour l'étape d'un autre cuisinier, `409 plan_perime` pour une "
        "étape qui n'est pas la carte en cours, avec la cuisine à jour (`kitchen`) ; `409 "
        "session_etat_incompatible` (avec `state`) hors de la cuisson ; `409 identifiant_pris` pour une clé "
        "d'un autre geste ; `403 "
        "geste_d_un_autre_compte` pour la clé d'une autre personne ou un `cook_id` qui n'est pas le sien ; "
        "`404 session_introuvable` hors du foyer."
    ),
    response_model=StepDone,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_gesture(
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    gesture: Gesture,
) -> StepDone:
    cursor = member.personne.curseur
    await cursor.execute(DONE, (session_id, gesture.key, gesture.cook_id, gesture.target_id))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok":
            return StepDone(
                step_id=result["step_id"], done_at=result["done_at"], finished=result.get("finished")
            )
        case "etape_deja_prise":
            raise Probleme(
                409,
                "etape_deja_prise",
                "Cette étape est à un autre cuisinier.",
                extensions={"kitchen": await _kitchen(cursor, session_id, gesture.cook_id)},
            )
        case "plan_perime":
            raise Probleme(
                409,
                "plan_perime",
                "Le plan a changé. Regarde ta nouvelle carte.",
                extensions={"kitchen": await _kitchen(cursor, session_id, gesture.cook_id)},
            )
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "Les gestes se font pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case "identifiant_pris":
            raise Probleme(
                409, "identifiant_pris", "Cet identifiant désigne un autre geste : choisis-en un autre."
            )
        case status:
            raise _refused(status)


@gestures_router.post(
    "/{id}/gesture-cancellations",
    operation_id="post_cooking_gesture_cancellation",
    summary="Annuler un « Fait »",
    description=(
        "Remet à faire l'étape du « Fait » envoyé sous `key` par la personne et arrête les minuteurs des "
        "étapes qu'il avait libérées, sans limite de temps. Une annulation rejouée rend le même accusé. "
        "`409 annulation_impossible` dès qu'une étape qui en dépend est finie ou donnée à un cuisinier, même "
        "pas commencée, avec la cuisine à jour (`kitchen`) ; `409 session_etat_incompatible` (avec `state`) "
        "hors de la cuisson ; `403 geste_d_un_autre_compte` pour le geste d'une autre personne ; `404 "
        "geste_introuvable` pour une clé qui n'est pas un « Fait » de la session ; `404 session_introuvable` "
        "hors du foyer."
    ),
    response_model=GestureCancelled,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_gesture_cancellation(
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    cancellation: GestureCancellation,
) -> GestureCancelled:
    cursor = member.personne.curseur
    await cursor.execute(UNDO, (session_id, cancellation.key))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok":
            return GestureCancelled(step_id=result["step_id"], cancelled_at=result["cancelled_at"])
        case "annulation_impossible":
            raise Probleme(
                409,
                "annulation_impossible",
                "La suite a déjà été donnée : ce « Fait » ne s'annule plus.",
                extensions={"kitchen": await _kitchen(cursor, session_id, result["cook_id"])},
            )
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "Les gestes se font pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case "geste_introuvable":
            raise Probleme(404, "geste_introuvable", "Aucun « Fait » de cette session sous cette clé.")
        case "geste_d_un_autre_compte":
            raise Probleme(403, "geste_d_un_autre_compte", "Ce « Fait » a été envoyé par une autre personne.")
        case status:
            raise _refused(status)


@gestures_router.post(
    "/{id}/steps/{step_id}/claims",
    operation_id="post_cooking_step_claim",
    summary="Prendre une étape d'un autre cuisinier",
    description=(
        "Donne au cuisinier de la personne, ou à `cook_id`, une étape de `helped_cook_id` listée dans "
        "`others_todo` : à faire, ses dépendances finies, pas sa carte en cours. Une étape déjà au "
        "cuisinier rend le même accusé sans rien écrire. De deux prises simultanées, une seule l'obtient. "
        "L'écran relit ensuite sa cuisine. `409 etape_deja_prise` pour une étape faite, à un autre ou "
        "devenue la carte en cours, `409 plan_perime` pour une étape qui n'est pas à prendre (inconnue, "
        "retirée, sans cuisinier, qui attend encore), avec la cuisine à jour (`kitchen`) ; `409 "
        "session_etat_incompatible` (avec `state`) hors de la cuisson ; `403 geste_d_un_autre_compte` pour "
        "un `cook_id` qui n'est pas le sien ; `404 session_introuvable` hors du foyer."
    ),
    response_model=StepClaimed,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_step_claim(
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    step_id: Annotated[str, Path(min_length=1, max_length=200)],
    claim: StepClaim,
) -> StepClaimed:
    cursor = member.personne.curseur
    await cursor.execute(CLAIM, (session_id, step_id, claim.cook_id, claim.helped_cook_id))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok":
            return StepClaimed(step_id=result["step_id"])
        case "etape_deja_prise":
            raise Probleme(
                409,
                "etape_deja_prise",
                "Cette étape est déjà prise.",
                extensions={"kitchen": await _kitchen(cursor, session_id, claim.cook_id)},
            )
        case "plan_perime":
            raise Probleme(
                409,
                "plan_perime",
                "Le plan a changé : cette étape n'est plus à prendre.",
                extensions={"kitchen": await _kitchen(cursor, session_id, claim.cook_id)},
            )
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "Les gestes se font pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case status:
            raise _refused(status)


@gestures_router.post(
    "/{id}/forced-finishes",
    operation_id="post_cooking_forced_finish",
    summary="« Terminer quand même »",
    description=(
        "Finit la cuisine sans les étapes qui restent, quand la cuisine l'offre (`forced_finish`) : il reste "
        "des étapes non finies, passées comprises, et plus aucune n'est en cours. `cooked` répond pour "
        "chaque recette de `forced_finish.recipe_ids` : les cuites vont au rangement avec les recettes "
        "finies, et si aucune ne l'est, la session est arrêtée, sans bilan. Le placard n'est pas débité. "
        "`409 terminer_impossible` quand ce n'est pas offert, `409 recettes_a_revoir` pour des réponses qui "
        "ne sont pas celles des recettes à demander, avec la cuisine à jour (`kitchen`) ; `409 "
        "session_etat_incompatible` (avec `state`) hors de la cuisson ; `404 session_introuvable` hors du "
        "foyer."
    ),
    response_model=SessionEnded,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_forced_finish(
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    forced_finish: ForcedFinish,
) -> SessionEnded:
    cursor = member.personne.curseur
    cooked = Jsonb({str(recipe_id): answer for recipe_id, answer in forced_finish.cooked.items()})
    await cursor.execute(FORCED_FINISH, (session_id, cooked))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok":
            return SessionEnded(state=result["state"], finished=result["finished"])
        case "terminer_impossible":
            raise Probleme(
                409,
                "terminer_impossible",
                "Rien à terminer quand même : une étape est encore en cours, ou tout est fini.",
                extensions={"kitchen": await _kitchen(cursor, session_id, None)},
            )
        case "recettes_a_revoir":
            raise Probleme(
                409,
                "recettes_a_revoir",
                "Ce qui reste a changé : réponds pour les recettes de la cuisine à jour.",
                extensions={"kitchen": await _kitchen(cursor, session_id, None)},
            )
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "La cuisine ne se termine que pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case status:
            raise _refused(status)


async def _kitchen(cursor: Curseur, session_id: UUID, cook_id: UUID | None) -> dict[str, Any]:
    await cursor.execute(KITCHEN, (session_id, cook_id))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result = row["result"]
    if result["status"] != "ok":
        raise _refused(result["status"])
    kitchen = Kitchen.model_validate(result["kitchen"] | {"server_now": result["server_now"]})
    return kitchen.model_dump(mode="json")


def _refused(status: str) -> Exception:
    match status:
        case "session_introuvable":
            return NOT_FOUND
        case "geste_d_un_autre_compte":
            return FOREIGN_COOK
        case "aucun_foyer":
            # La personne a quitté le foyer depuis le contrôle de sa session.
            return Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case _:
            return RuntimeError(f"Statut inattendu de la base : {status}.")
