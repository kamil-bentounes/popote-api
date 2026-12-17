"""Qui cuisine, et avec quoi, pendant la cuisine (spec § 11.4) : les départs, les arrivées et les pannes.

`POST …/cooks/{cook_id}/departures` et `…/arrivals` sortent un cuisinier de la cuisine ou l'y remettent, dans
`public.cuisiner_change_de_presence` ; `POST …/arrivals`, « Je suis là ! » de la personne, y remet son
cuisinier ou l'ajoute à l'équipage, dans `public.cuisiner_arrive` ; `POST …/appliance-outages` éteint un
appareil, dans `public.cuisiner_signale_une_panne`, et `POST …/appliance-returns` le rend, dans
`public.cuisiner_rend_un_appareil`. Aucune étape ne change : les entrées du plan changent, et le recalcul
les relit. Le geste le lance après sa réponse, une fois validé : son trigger différé ne le met en file qu'à la
validation, et la personne qui part ne relit plus sa cuisine, qui le lancerait. Seul le retour d'un appareil
lance un minuteur : celui d'une étape qui se fait seule et n'attendait plus que lui. Un geste déjà fait rend
`already_done` : le renvoi d'une réponse perdue se rejoue.

`POST` et `DELETE …/hands-free` prennent et rendent l'écoute en mains libres : un seul appareil à la fois
(critère 52), la session de connexion de la requête, pour un bail de 60 s que l'écran reprend toutes les 20 s.
Sans clé d'idempotence : prendre ou rendre deux fois revient au même, et l'écran ne garde aucune réponse.
"""

import logging
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

import psycopg
from fastapi import APIRouter, BackgroundTasks, Path, Request

from popote_api.api.kitchen import WAITING_REPLANS
from popote_api.api.plans import NOT_FOUND
from popote_api.errors import (
    AUCUN_FOYER,
    CODE_AUCUN_FOYER,
    DEFI_D_AUTHENTIFICATION,
    PAS_DE_SESSION,
    Probleme,
    reponses_erreur,
)
from popote_api.infra.db import Base, BaseError, Curseur
from popote_api.infra.plan_worker import PlanWorker
from popote_api.schemas.kitchen import (
    ApplianceBack,
    ApplianceDown,
    ApplianceOutage,
    CookPresence,
    HandsFreeReleased,
    HandsFreeTaken,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

journal = logging.getLogger(__name__)

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)
hands_free_router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"])

PRESENCE: Final[LiteralString] = "select public.cuisiner_change_de_presence(%s, %s, %s) as result"
ARRIVE: Final[LiteralString] = "select public.cuisiner_arrive(%s) as result"
OUTAGE: Final[LiteralString] = "select public.cuisiner_signale_une_panne(%s, %s) as result"
RETURN: Final[LiteralString] = "select public.cuisiner_rend_un_appareil(%s, %s) as result"
TAKE_LISTENING: Final[LiteralString] = "select public.cuisiner_prend_l_ecoute(%s, %s) as result"
RELEASE_LISTENING: Final[LiteralString] = "select public.cuisiner_rend_l_ecoute(%s, %s) as result"

OUT_OF_THE_COOKING: Final = "Les cuisiniers et les appareils changent pendant la cuisson ou la pause."

SessionId = Annotated[UUID, Path(alias="id")]


@router.post(
    "/{id}/cooks/{cook_id}/departures",
    operation_id="post_cook_departure",
    summary="« Je m'en vais »",
    description=(
        "Sort un cuisinier de la cuisine : le plan ne compte plus avec lui. Tout membre du foyer peut le "
        "dire pour tout cuisinier de la session. Le dernier qui part met la session en pause (`state: "
        "paused`). Un cuisinier déjà parti rend `outcome: already_done`. `404 cuisinier_introuvable` pour "
        "un cuisinier d'une autre session ; `409 session_etat_incompatible` (avec `state`) hors de la "
        "cuisson et de la pause ; `404 session_introuvable` hors du foyer."
    ),
    response_model=CookPresence,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cook_departure(
    request: Request,
    background: BackgroundTasks,
    member: PersonneDuFoyer,
    session_id: SessionId,
    cook_id: UUID,
) -> CookPresence:
    presence = await _change_presence(member.personne.curseur, session_id, cook_id, present=False)
    _start_the_replan(request, background, member, session_id)
    return presence


@router.post(
    "/{id}/cooks/{cook_id}/arrivals",
    operation_id="post_cook_arrival",
    summary="Un cuisinier arrive",
    description=(
        "Remet en cuisine un cuisinier de la session, parti plus tôt ou décoché au départ : le plan compte "
        "de nouveau avec lui. L'arrivée ne reprend pas une pause. Un cuisinier déjà là rend `outcome: "
        "already_done`. `409 cuisinier_hors_du_foyer` pour un compte qui a quitté le foyer ou été supprimé ; "
        "`404 cuisinier_introuvable` pour un cuisinier d'une autre session ; `409 session_etat_incompatible` "
        "(avec `state`) hors de la cuisson et de la pause ; `404 session_introuvable` hors du foyer."
    ),
    response_model=CookPresence,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cook_arrival(
    request: Request,
    background: BackgroundTasks,
    member: PersonneDuFoyer,
    session_id: SessionId,
    cook_id: UUID,
) -> CookPresence:
    presence = await _change_presence(member.personne.curseur, session_id, cook_id, present=True)
    _start_the_replan(request, background, member, session_id)
    return presence


@router.post(
    "/{id}/arrivals",
    operation_id="post_my_arrival",
    summary="« Je suis là ! »",
    description=(
        "Met en cuisine la personne qui appelle : son cuisinier, parti plus tôt ou décoché au départ, "
        "revient ; un membre du foyer laissé hors de l'équipage y entre, au rang suivant. Le plan compte de "
        "nouveau avec lui. L'arrivée ne reprend pas une pause. Déjà en cuisine : `outcome: already_done`. "
        "`409 equipage_complet` quand la session a déjà quatre cuisiniers ; `409 session_etat_incompatible` "
        "(avec `state`) hors de la cuisson et de la pause ; `404 session_introuvable` hors du foyer."
    ),
    response_model=CookPresence,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_my_arrival(
    request: Request, background: BackgroundTasks, member: PersonneDuFoyer, session_id: SessionId
) -> CookPresence:
    result = await _call(member.personne.curseur, ARRIVE, (session_id,))
    match result["status"]:
        case "ok":
            _start_the_replan(request, background, member, session_id)
            return CookPresence.model_validate(result)
        case "equipage_complet":
            raise Probleme(409, "equipage_complet", "Cette cuisine a déjà quatre cuisiniers.")
        case status:
            raise _refused(status, result)


@router.post(
    "/{id}/appliance-outages",
    operation_id="post_appliance_outage",
    summary="« Le four est pris »",
    description=(
        "Rend indisponible un appareil de la session : le plan ne l'utilise plus, et la cuisine le dit "
        "pris (`appliances_out`) jusqu'à son retour (`POST …/appliance-returns`). La session suivante, qui "
        "s'ouvre sur les choix de celle-ci, le rallume. Un appareil déjà indisponible rend `outcome: "
        "already_done`. `404 appareil_introuvable` pour un appareil que la session n'a pas ; `409 "
        "session_etat_incompatible` (avec `state`) hors de la cuisson et de la pause ; `404 "
        "session_introuvable` hors du foyer."
    ),
    response_model=ApplianceDown,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_appliance_outage(
    request: Request,
    background: BackgroundTasks,
    member: PersonneDuFoyer,
    session_id: SessionId,
    outage: ApplianceOutage,
) -> ApplianceDown:
    result = await _call(member.personne.curseur, OUTAGE, (session_id, outage.appliance))
    match result["status"]:
        case "ok":
            _start_the_replan(request, background, member, session_id)
            return ApplianceDown(appliance=result["appliance"], outcome=result["outcome"])
        case "appareil_introuvable":
            raise Probleme(404, "appareil_introuvable", "Cette session n'a pas cet appareil.")
        case status:
            raise _refused(status, result)


@router.post(
    "/{id}/appliance-returns",
    operation_id="post_appliance_return",
    summary="« Le four est libre »",
    description=(
        "Rend à la cuisine un appareil pris (`POST …/appliance-outages`) : le plan peut de nouveau "
        "l'utiliser, et se refait ; une étape qui se fait seule et n'attendait plus que lui part, avec son "
        "minuteur. Un appareil déjà là rend `outcome: already_done`. `404 "
        "appareil_introuvable` pour un appareil que la session n'a pas, ou éteint au plan ; `409 "
        "session_etat_incompatible` (avec `state`) hors de la cuisson et de la pause ; `404 "
        "session_introuvable` hors du foyer."
    ),
    response_model=ApplianceBack,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_appliance_return(
    request: Request,
    background: BackgroundTasks,
    member: PersonneDuFoyer,
    session_id: SessionId,
    appliance: ApplianceOutage,
) -> ApplianceBack:
    result = await _call(member.personne.curseur, RETURN, (session_id, appliance.appliance))
    match result["status"]:
        case "ok":
            _start_the_replan(request, background, member, session_id)
            return ApplianceBack(appliance=result["appliance"], outcome=result["outcome"])
        case "appareil_introuvable":
            raise Probleme(404, "appareil_introuvable", "Cette cuisine n'a pas pris cet appareil.")
        case status:
            raise _refused(status, result)


@hands_free_router.post(
    "/{id}/hands-free",
    operation_id="take_hands_free",
    summary="Écouter en mains libres",
    description=(
        "Cet appareil, la session de connexion de la requête, écoute la session pour 60 s ; à reprendre "
        "toutes les 20 s tant qu'il écoute (`outcome: renewed`). Un bail passé, une déconnexion ou un départ "
        "du foyer libèrent l'écoute. `409 mains_libres_prises` avec `listener` (`person_id`) quand un autre "
        "appareil écoute ; `409 session_etat_incompatible` (avec `state`) hors de la cuisson et de la "
        "pause ; `404 session_introuvable` hors du foyer."
    ),
    response_model=HandsFreeTaken,
    responses=reponses_erreur(401, 403, 404, 409, 422),
)
async def take_hands_free(member: PersonneDuFoyer, session_id: SessionId) -> HandsFreeTaken:
    person = member.personne
    result = await _call(person.curseur, TAKE_LISTENING, (session_id, person.session))
    match result["status"]:
        case "ok":
            return HandsFreeTaken.model_validate(result)
        case "mains_libres_prises":
            raise Probleme(
                409,
                "mains_libres_prises",
                "Un autre appareil écoute déjà cette cuisine.",
                extensions={"listener": result["listener"]},
            )
        case status:
            raise _refused(status, result)


@hands_free_router.delete(
    "/{id}/hands-free",
    operation_id="release_hands_free",
    summary="Arrêter d'écouter en mains libres",
    description=(
        "Rend l'écoute que tient cet appareil, dans tout état de la session. Un appareil qui n'écoute pas, "
        "ou plus, rend `outcome: already_done`. `404 session_introuvable` hors du foyer."
    ),
    response_model=HandsFreeReleased,
    responses=reponses_erreur(401, 403, 404, 422),
)
async def release_hands_free(member: PersonneDuFoyer, session_id: SessionId) -> HandsFreeReleased:
    person = member.personne
    result = await _call(person.curseur, RELEASE_LISTENING, (session_id, person.session))
    if result["status"] == "ok":
        return HandsFreeReleased.model_validate(result)
    raise _refused(result["status"], result)


async def _change_presence(
    cursor: Curseur, session_id: UUID, cook_id: UUID, *, present: bool
) -> CookPresence:
    result = await _call(cursor, PRESENCE, (session_id, cook_id, present))
    match result["status"]:
        case "ok":
            return CookPresence.model_validate(result)
        case "cuisinier_hors_du_foyer":
            raise Probleme(409, "cuisinier_hors_du_foyer", "Ce cuisinier n'est plus membre du foyer.")
        case status:
            raise _refused(status, result)


def _start_the_replan(
    request: Request, background: BackgroundTasks, member: PersonneDuFoyer, session_id: UUID
) -> None:
    background.add_task(
        _start_waiting_replans,
        request.app.state.base,
        request.app.state.plan_worker,
        member.personne.id,
        session_id,
    )


async def _start_waiting_replans(base: Base, worker: PlanWorker, person: UUID, session_id: UUID) -> None:
    try:
        async with base.personne(person) as cursor:
            await cursor.execute(WAITING_REPLANS, (session_id,))
            jobs = [row["id"] for row in await cursor.fetchall()]
    except (BaseError, psycopg.Error) as error:
        # La lecture de la cuisine ou la reprise de `pg_cron` le lanceront ; l'erreur se dit par son type.
        journal.warning("Recalcul de la session %s non lancé : %s", session_id, type(error).__name__)
        return
    for job in jobs:
        await worker.start(job)


async def _call(cursor: Curseur, sql: LiteralString, parameters: tuple[Any, ...]) -> dict[str, Any]:
    await cursor.execute(sql, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    return result


def _refused(status: str, result: dict[str, Any]) -> Exception:
    match status:
        case "session_introuvable":
            return NOT_FOUND
        case "cuisinier_introuvable":
            return Probleme(404, "cuisinier_introuvable", "Ce cuisinier n'est pas de cette session.")
        case "session_etat_incompatible":
            return Probleme(
                409, "session_etat_incompatible", OUT_OF_THE_COOKING, extensions={"state": result["state"]}
            )
        case "aucun_foyer":
            # La personne a quitté le foyer depuis le contrôle de sa session.
            return Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case "session_inconnue":
            # Fermée entre la lecture de la session et l'appel : effacement ou déconnexion concurrente.
            return Probleme(
                401, "pas_de_session", PAS_DE_SESSION, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION}
            )
        case _:
            return RuntimeError(f"Statut inattendu de la base : {status}.")
