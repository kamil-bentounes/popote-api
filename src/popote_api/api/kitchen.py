"""L'écran d'un cuisinier (spec § 11.1, § 11.2, K11) : sa cuisine et ses gestes.

`GET …/kitchen` : une requête, `public.cuisiner_cuisine` dérive les cartes des étapes copiées à « C'est
parti ! », à l'heure de la base. L'écran la relit toutes les 3 s : `ETag` fort sur l'état sans l'heure du
serveur, qui change à chaque lecture, et `304`. Elle lance aussi le recalcul qui attend (S13c) : un geste
qui défait le plan le met en file dans sa transaction, et l'écran qui relit sa cuisine le fait partir sans
attendre la reprise de `pg_cron`. Le dos de chaque carte : les lignes d'ingrédients copiées avec les parts à
« C'est parti ! », mises à l'échelle ici par le calcul de la fiche ; sans ligne liée, l'écran lit la fiche, et
la cuisine dit les aliments dont la session fait sans, qu'il en retire.

`POST …/gestures` : le geste et sa clé s'écrivent sous le verrou de la session, « Fait » dans
`public.cuisiner_fait`, « Passer » dans `public.cuisiner_passe`, « Sorti » et « + 5 min » dans
`public.cuisiner_geste_de_minuteur`, « Pause » dans `public.cuisiner_met_en_pause`. Il rend un accusé et
l'écran relit sa cuisine ; un refus porte la cuisine à jour, que l'écran affiche sans relecture. Un geste
fait sans réseau porte le jeton de synchro de la dernière cuisine lue et le temps écoulé depuis : l'heure de
l'appui en est tirée, bornée, et seule `popote_api` peut la donner, dans `public.cuisiner_geste_hors_ligne`.
`POST …/resumptions` reprend la session en pause, dans `public.cuisiner_reprend`.
`POST …/gesture-cancellations` annule un « Fait » par sa clé, dans `public.cuisiner_annule_un_fait` ;
`POST …/steps/{step_id}/claims` prend une étape d'un autre cuisinier, dans `public.cuisiner_prend_une_etape` ;
`POST …/forced-finishes` finit la cuisine sans les étapes qui restent, dans
`public.cuisiner_termine_quand_meme` ; `POST …/timers` lance un minuteur à la demande, dans
`public.cuisiner_lance_un_minuteur`.
"""

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from popote_api.api.plans import NOT_FOUND
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.gestures import (
    GestureOutOfBounds,
    InvalidSyncToken,
    bound_gesture_time,
    read_sync_token,
    sign_sync_token,
)
from popote_api.domain.recipes.ingredient_line import read_line
from popote_api.domain.recipes.servings import scale_factor, scaled_quantity
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.kitchen import (
    CardIngredient,
    CookingKitchen,
    CustomTimer,
    CustomTimerStarted,
    ForcedFinish,
    Gesture,
    GestureAcknowledgement,
    GestureCancellation,
    GestureCancelled,
    PauseGesture,
    SessionEnded,
    SessionPaused,
    SessionResumed,
    StepClaim,
    StepClaimed,
    StepDone,
    StepGesture,
    StepSkipped,
    TimerExtended,
    TimerGesture,
    TimerOut,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"])
gestures_router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

KITCHEN: Final[LiteralString] = (
    "select public.cuisiner_cuisine(%s, %s) as result, public.cuisiner_qui_ecoute(%s, %s) as listener,"
    " public.cuisiner_faits_annulables(%s) as undoable_dones, public.cuisiner_appareils_pris(%s) as out,"
    " exists(select from public.cook_job j"
    " where j.session_id = %s and j.kind = 'replan' and j.state in ('queued', 'running')) as replanning,"
    " array(select o.food_id from public.cook_need_override o"
    " where o.session_id = %s and o.mode = 'without' order by o.food_id) as without"
)
WAITING_REPLANS: Final[LiteralString] = (
    "select j.id from public.cook_job j"
    " where j.session_id = %s and j.kind = 'replan' and (j.state = 'queued' or j.locked_until <= now())"
)
DONE: Final[LiteralString] = "select public.cuisiner_fait(%s, %s, %s, %s) as result"
SKIP: Final[LiteralString] = "select public.cuisiner_passe(%s, %s, %s, %s) as result"
PAUSE: Final[LiteralString] = "select public.cuisiner_met_en_pause(%s, %s) as result"
RESUME: Final[LiteralString] = "select public.cuisiner_reprend(%s) as result"
UNDO: Final[LiteralString] = "select public.cuisiner_annule_un_fait(%s, %s) as result"
CLAIM: Final[LiteralString] = "select public.cuisiner_prend_une_etape(%s, %s, %s, %s) as result"
FORCED_FINISH: Final[LiteralString] = "select public.cuisiner_termine_quand_meme(%s, %s) as result"
TIMER_GESTURE: Final[LiteralString] = "select public.cuisiner_geste_de_minuteur(%s, %s, %s, %s) as result"
CUSTOM_TIMER: Final[LiteralString] = "select public.cuisiner_lance_un_minuteur(%s, %s, %s, %s) as result"
OFFLINE_GESTURE: Final[LiteralString] = (
    "select public.cuisiner_geste_hors_ligne(%s, %s, %s, %s, %s, %s, %s) as result"
)
TAKEN_KEY: Final = Probleme(
    409, "identifiant_pris", "Cet identifiant désigne un autre geste : choisis-en un autre."
)
INVALID_SYNC_TOKEN: Final = Probleme(
    422,
    "jeton_de_synchro_invalide",
    "Ce jeton de synchro n'est pas le tien pour cette session : relis la cuisine, puis refais le geste.",
)
OUT_OF_BOUNDS: Final = Probleme(
    422,
    "geste_hors_bornes",
    "L'heure de ce geste n'est pas plausible : dans le futur, trop ancienne, ou avant ce qui le précède.",
)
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
        "sans carte. `appliances_out` dit à chaque téléphone les appareils pris et ce qui les attend. "
        "Chaque carte porte au dos ses lignes d'ingrédients aux parts de la session. Une fois "
        "la dernière étape finie, `finished` porte le bilan. La lecture lance le "
        "recalcul du plan qui attend. À relire toutes les 3 s avec `If-None-Match`. `403 "
        "geste_d_un_autre_compte` pour un autre `cook_id`, `404 session_introuvable` hors du foyer."
    ),
    response_model=CookingKitchen,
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
    background: BackgroundTasks,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    cook_id: Annotated[
        UUID | None, Query(description="Un cuisinier sans compte ajouté par la personne.")
    ] = None,
) -> Response:
    body = await _kitchen(request, member, session_id, cook_id)
    curseur = member.personne.curseur
    await curseur.execute(WAITING_REPLANS, (session_id,))
    for row in await curseur.fetchall():
        background.add_task(request.app.state.plan_worker.start, row["id"])
    state = {key: value for key, value in body.items() if key not in {"server_now", "sync_token"}}
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(state).body)), body)


@gestures_router.post(
    "/{id}/gestures",
    operation_id="post_cooking_gesture",
    summary="« Fait », « Passer », « Sorti », « + 5 min » ou « Pause »",
    description=(
        "`done` marque faite la carte en cours du cuisinier (`target_id`, l'étape), à l'heure du serveur. "
        "`skip` (« Passer ») remet à plus tard une étape à faire du cuisinier, si aucune étape à faire ne "
        "l'attend (`passable` de la carte) : elle revient comme carte quand le cuisinier n'a plus rien "
        "d'autre à faire, et « Terminer quand même » la nomme. `pause` met la session en pause pour tout "
        "le monde, les minuteurs continuent ; une session "
        "déjà en pause rend `outcome: already_done`. `out` (« Sorti ») arrête le minuteur `target_id` et, "
        "pour le minuteur d'une étape, finit l'étape et le geste de sortie que le plan lui ajoute ; `plus5` "
        "le rallonge de 5 minutes après la plus tardive de sa fin et de maintenant. Un minuteur déjà arrêté, "
        "un repos que son minuteur a fini, ou un `plus5` d'une autre personne à moins de 10 s d'un `plus5` "
        "appliqué au même minuteur, rend `outcome: already_done`, sans effet : un autre téléphone l'a "
        "devancé. Tout membre du foyer peut dire « Sorti », « + 5 min » ou « Pause ». « Fait » et "
        "« Sorti » démarrent les minuteurs des étapes qui se font seules qu'ils libèrent ; si c'était la "
        "dernière étape, la session passe à ranger et `finished` porte le bilan (« C'est cuit ! »). `key` "
        "est l'identifiant du geste : la même clé rejouée par la même personne rend le même accusé sans rien "
        "refaire. L'écran relit ensuite sa cuisine. `409 etape_non_passable` (avec les étapes qui "
        "l'attendent, `needed_by`), `409 etape_deja_prise` pour l'étape d'un autre cuisinier, `409 "
        "plan_perime` pour une étape qui n'est pas la carte en cours (ou, pour `skip`, plus à faire), avec "
        "la cuisine à jour (`kitchen`) ; `409 cuisinier_absent` pour `done` ou `skip` d'un cuisinier qui "
        "n'était pas en cuisine à l'heure de l'appui, avec la cuisine à jour ; `409 "
        "session_etat_incompatible` (avec `state`) hors de la cuisson, "
        "ou après elle pour le minuteur d'une étape ; `409 identifiant_pris` pour une clé d'un autre geste ; "
        "`403 geste_d_un_autre_compte` pour la clé d'une autre personne ou un `cook_id` qui n'est pas le "
        "sien ; `404 minuteur_introuvable` pour un minuteur qui n'est pas de la session ; `404 "
        "session_introuvable` hors du foyer. Hors ligne : le geste porte `sync_token` (celui de la dernière "
        "cuisine lue) et `elapsed_ms` (le temps écoulé depuis, mesuré par l'appareil), et s'applique à "
        "l'heure de l'appui, avec les mêmes règles ; `422 jeton_de_synchro_invalide` pour un jeton qui n'est "
        "pas le sien pour cette session, `422 geste_hors_bornes` pour une heure dans le futur, de plus de "
        "12 h, ou avant le départ, l'étape précédente du cuisinier, sa carte, le minuteur ou la dernière "
        "pause."
    ),
    response_model=GestureAcknowledgement,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_gesture(
    request: Request,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    gesture: Gesture,
) -> StepDone | StepSkipped | TimerOut | TimerExtended | SessionPaused:
    if gesture.sync_token is None or gesture.elapsed_ms is None:
        result = await _online(member.personne.curseur, session_id, gesture)
    else:
        at = _offline_time(request, member, session_id, gesture.sync_token, gesture.elapsed_ms)
        result = await _offline(request, member, session_id, gesture, at)
    match gesture:
        case StepGesture():
            return await _step_acknowledgement(request, member, session_id, gesture, result)
        case TimerGesture():
            return _timer_acknowledgement(gesture, result)
        case PauseGesture():
            return _pause_acknowledgement(result)


async def _online(cursor: Curseur, session_id: UUID, gesture: Gesture) -> dict[str, Any]:
    """Le geste à l'heure de la base, sous la RLS de la personne."""
    match gesture:
        case StepGesture():
            sql = DONE if gesture.kind == "done" else SKIP
            return await _call(cursor, sql, (session_id, gesture.key, gesture.cook_id, gesture.target_id))
        case TimerGesture():
            return await _call(
                cursor, TIMER_GESTURE, (session_id, gesture.key, gesture.kind, gesture.target_id)
            )
        case PauseGesture():
            return await _call(cursor, PAUSE, (session_id, gesture.key))


def _offline_time(
    request: Request, member: MembreDuFoyer, session_id: UUID, sync_token: str, elapsed_ms: int
) -> datetime:
    """L'heure de l'appui : l'instant que signe le jeton plus le temps écoulé, dans ses bornes."""
    try:
        issued_at = read_sync_token(
            sync_token,
            request.app.state.settings.sync_token_keys,
            session_id=session_id,
            person_id=member.personne.id,
        )
    except InvalidSyncToken as error:
        raise INVALID_SYNC_TOKEN from error
    try:
        return bound_gesture_time(issued_at, elapsed_ms, now=request.app.state.horloge())
    except GestureOutOfBounds as error:
        raise OUT_OF_BOUNDS from error


async def _offline(
    request: Request, member: MembreDuFoyer, session_id: UUID, gesture: Gesture, at: datetime
) -> dict[str, Any]:
    """Le geste à l'heure de l'appui. Seul `popote_api` peut donner une heure à un geste : la fonction n'est
    exécutable par aucun rôle de personne, et la personne passée est celle de la session de l'API."""
    target = None if isinstance(gesture, PauseGesture) else str(gesture.target_id)
    cook_id = gesture.cook_id if isinstance(gesture, StepGesture) else None
    async with request.app.state.base.connexion() as cursor:
        return await _call(
            cursor,
            OFFLINE_GESTURE,
            (member.personne.id, session_id, gesture.key, gesture.kind, target, cook_id, at),
        )


async def _step_acknowledgement(
    request: Request, member: MembreDuFoyer, session_id: UUID, gesture: StepGesture, result: dict[str, Any]
) -> StepDone | StepSkipped:
    match result["status"]:
        case "ok" if gesture.kind == "done":
            return StepDone(
                kind="done",
                step_id=result["step_id"],
                done_at=result["done_at"],
                finished=result.get("finished"),
            )
        case "ok":
            return StepSkipped(kind="skip", step_id=result["step_id"])
        case "etape_non_passable":
            raise Probleme(
                409,
                "etape_non_passable",
                "Une étape à faire attend celle-ci : elle ne se passe pas.",
                extensions={
                    "needed_by": result["needed_by"],
                    "kitchen": await _kitchen(request, member, session_id, gesture.cook_id),
                },
            )
        case "etape_deja_prise":
            raise Probleme(
                409,
                "etape_deja_prise",
                "Cette étape est à un autre cuisinier.",
                extensions={"kitchen": await _kitchen(request, member, session_id, gesture.cook_id)},
            )
        case "plan_perime":
            raise Probleme(
                409,
                "plan_perime",
                "Le plan a changé. Regarde ta nouvelle carte.",
                extensions={"kitchen": await _kitchen(request, member, session_id, gesture.cook_id)},
            )
        case "cuisinier_absent":
            raise Probleme(
                409,
                "cuisinier_absent",
                "Ce cuisinier n'est pas en cuisine : « Je suis là ! » l'y remet.",
                extensions={"kitchen": await _kitchen(request, member, session_id, gesture.cook_id)},
            )
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "Les gestes se font pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case "identifiant_pris":
            raise TAKEN_KEY
        case status:
            raise _refused(status)


def _pause_acknowledgement(result: dict[str, Any]) -> SessionPaused:
    match result["status"]:
        case "ok":
            return SessionPaused(kind="pause", outcome=result["outcome"], paused_at=result["paused_at"])
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "La pause se prend pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case "identifiant_pris":
            raise TAKEN_KEY
        case status:
            raise _refused(status)


def _timer_acknowledgement(gesture: TimerGesture, result: dict[str, Any]) -> TimerOut | TimerExtended:
    match result["status"]:
        case "ok" if gesture.kind == "out":
            return TimerOut(
                kind="out",
                timer_id=result["timer_id"],
                outcome=result["outcome"],
                step_id=result.get("step_id"),
                done_at=result.get("done_at"),
                finished=result.get("finished"),
            )
        case "ok":
            return TimerExtended(
                kind="plus5",
                timer_id=result["timer_id"],
                outcome=result["outcome"],
                ends_at=result.get("ends_at"),
            )
        case "minuteur_introuvable":
            raise Probleme(
                404, "minuteur_introuvable", "Aucun minuteur de cette session sous cet identifiant."
            )
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "Le minuteur d'une étape ne se touche que pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case "identifiant_pris":
            raise TAKEN_KEY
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
    request: Request,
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
                extensions={"kitchen": await _kitchen(request, member, session_id, result["cook_id"])},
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
    request: Request,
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
                extensions={"kitchen": await _kitchen(request, member, session_id, claim.cook_id)},
            )
        case "plan_perime":
            raise Probleme(
                409,
                "plan_perime",
                "Le plan a changé : cette étape n'est plus à prendre.",
                extensions={"kitchen": await _kitchen(request, member, session_id, claim.cook_id)},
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
    request: Request,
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
                extensions={"kitchen": await _kitchen(request, member, session_id, None)},
            )
        case "recettes_a_revoir":
            raise Probleme(
                409,
                "recettes_a_revoir",
                "Ce qui reste a changé : réponds pour les recettes de la cuisine à jour.",
                extensions={"kitchen": await _kitchen(request, member, session_id, None)},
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


@gestures_router.post(
    "/{id}/timers",
    operation_id="post_cooking_timer",
    status_code=201,
    summary="Lancer un minuteur à la demande",
    description=(
        "Lance un minuteur sans étape de `minutes`, à l'heure du serveur, pendant la cuisson ou la pause ; "
        "il apparaît dans `timers` de la cuisine et s'arrête par « Sorti », même après la fin de la "
        "cuisine. `id` est créé par l'écran : le même minuteur relancé par la même personne rend le même "
        "minuteur sans en lancer un autre. `409 identifiant_pris` pour un identifiant déjà pris par un autre "
        "minuteur ; `409 session_etat_incompatible` (avec `state`) hors de la cuisson ; `409 "
        "trop_de_minuteurs` au-delà de 10 minuteurs à la demande en cours ; `404 session_introuvable` hors "
        "du foyer."
    ),
    response_model=CustomTimerStarted,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_timer(
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    custom_timer: CustomTimer,
) -> CustomTimerStarted:
    cursor = member.personne.curseur
    await cursor.execute(
        CUSTOM_TIMER, (session_id, custom_timer.id, custom_timer.minutes, custom_timer.label_code)
    )
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok":
            return CustomTimerStarted.model_validate(result["timer"])
        case "identifiant_pris":
            raise Probleme(
                409, "identifiant_pris", "Cet identifiant désigne un autre minuteur : choisis-en un autre."
            )
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "Les minuteurs se lancent pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case "trop_de_minuteurs":
            raise Probleme(409, "trop_de_minuteurs", "Dix minuteurs tournent déjà : arrêtes-en un d'abord.")
        case status:
            raise _refused(status)


@gestures_router.post(
    "/{id}/resumptions",
    operation_id="post_cooking_resumption",
    summary="« Reprendre »",
    description=(
        "Ferme la pause et remet la session en cuisine, pour tout le monde ; tout membre du foyer peut "
        "reprendre. Si plus personne n'est en cuisine, le cuisinier de la personne qui reprend revient en "
        "cuisine ; une personne hors de l'équipage reçoit alors `409 personne_en_cuisine`, rien ne change. "
        "L'heure de fin prévue recule de la durée de la pause. Si la dernière étape a fini "
        "pendant la pause (un repos, à son minuteur), la cuisine finit à l'heure de cette étape : `state: "
        "to_store` et `finished` porte le bilan. Une session déjà en cuisine rend `state: cooking` sans rien "
        "changer : deux téléphones qui reprennent ensemble ne reprennent qu'une fois. `409 "
        "session_etat_incompatible` (avec `state`) pour une session ni en pause ni en cuisine ; `404 "
        "session_introuvable` hors du foyer."
    ),
    response_model=SessionResumed,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_resumption(
    member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")]
) -> SessionResumed:
    cursor = member.personne.curseur
    await cursor.execute(RESUME, (session_id,))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok":
            return SessionResumed(state=result["state"], finished=result["finished"])
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "Seule une session en pause se reprend.",
                extensions={"state": result["state"]},
            )
        case "personne_en_cuisine":
            raise Probleme(
                409,
                "personne_en_cuisine",
                "Plus personne en cuisine : un cuisinier revient d'abord (« Je suis là ! »).",
            )
        case status:
            raise _refused(status)


async def _kitchen(
    request: Request, member: MembreDuFoyer, session_id: UUID, cook_id: UUID | None
) -> dict[str, Any]:
    """La cuisine lue sous la RLS de la personne, avec qui y écoute et le jeton de synchro qui signe son
    `server_now`."""
    cursor = member.personne.curseur
    await cursor.execute(
        KITCHEN,
        (
            session_id,
            cook_id,
            session_id,
            member.personne.session,
            session_id,
            session_id,
            session_id,
            session_id,
        ),
    )
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] != "ok":
        raise _refused(result["status"])
    keys = request.app.state.settings.sync_token_keys
    token = (
        sign_sync_token(
            keys[0],
            session_id=session_id,
            person_id=member.personne.id,
            issued_at=datetime.fromisoformat(result["server_now"]),
        )
        if keys
        else None
    )
    kitchen = CookingKitchen.model_validate(
        _at_the_servings(result["kitchen"])
        | {
            "hands_free": row["listener"],
            "appliances_out": row["out"],
            "undoable_dones": row["undoable_dones"],
            "replanning": row["replanning"],
            "without_food_ids": row["without"],
            "server_now": result["server_now"],
            "sync_token": token,
        }
    )
    return kitchen.model_dump(mode="json")


def _at_the_servings(kitchen: dict[str, Any]) -> dict[str, Any]:
    """Le dos des cartes aux parts de la session : la base copie les lignes avec les parts, la mise à
    l'échelle est celle de la fiche (R3)."""
    current = kitchen["current"]
    return kitchen | {
        "current": None if current is None else _card_at_the_servings(current),
        "ahead": [_card_at_the_servings(card) for card in kitchen["ahead"]],
    }


def _card_at_the_servings(card: dict[str, Any]) -> dict[str, Any]:
    return card | {"ingredients": [_ingredient_at_the_servings(line) for line in card["ingredients"]]}


def _ingredient_at_the_servings(line: Mapping[str, Any]) -> CardIngredient:
    quantity = line["quantity"]
    factor = scale_factor(servings=line["servings"], recipe_servings=line["recipe_servings"])
    return CardIngredient(
        recipe_id=line["recipe_id"],
        text=line["text"],
        name=read_line(line["text"]).name,
        quantity=None if quantity is None else float(scaled_quantity(Decimal(quantity), factor)),
        unit=line["unit"],
        food=line["food"],
    )


async def _call(cursor: Curseur, sql: LiteralString, parameters: tuple[Any, ...]) -> dict[str, Any]:
    await cursor.execute(sql, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    return result


def _refused(status: str) -> Exception:
    match status:
        case "session_introuvable":
            return NOT_FOUND
        case "geste_d_un_autre_compte":
            return FOREIGN_COOK
        case "geste_hors_bornes":
            return OUT_OF_BOUNDS
        case "aucun_foyer":
            # La personne a quitté le foyer depuis le contrôle de sa session.
            return Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case _:
            return RuntimeError(f"Statut inattendu de la base : {status}.")
