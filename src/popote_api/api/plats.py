"""Les gestes de la fiche d'un plat (plan « Semaine et Frigo », W15d, S8 ; spec § 9, § 10 ; D10).

« Jeter », « Je les sors » et « Congeler » prennent des parts choisies d'un plat, chacune à la version que la
fiche a donnée, tout ou rien : `public.jette_des_parts` (0283), `public.sort_des_parts` et
`public.congele_des_parts` (0284). « Annuler » (`public.annule_un_geste`, 0283) rend à chaque part intacte son
état d'avant, dans les 30 s à l'heure de la base. Chaque fonction prend ses verrous dans l'ordre de 0272 :
deux téléphones du même foyer ne prennent jamais deux fois la même part et ne se bloquent jamais.

Une réponse porte la fiche relue ; un geste réussi, la semaine relue dans la même transaction. Un refus lève
`Probleme` avant que `RouteIdempotente` garde la réponse. Le plat ou le geste d'un autre foyer se lit comme un
inconnu : `404`, sans rien révéler.
"""

from collections.abc import Mapping
from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Response
from psycopg.types.json import Jsonb

from popote_api.api.semaine import READ_WEEK, week_of, week_patch_of
from popote_api.errors import AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.frigo import DishDetail
from popote_api.schemas.plats import (
    Freezing,
    GestureCancelled,
    GestureReleasingMeals,
    IneligiblePortion,
    PortionGesture,
    ProblemeDuGeste,
    TakeOutDone,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(tags=["frigo"], route_class=RouteIdempotente)

WRITE_DISCARD: Final[LiteralString] = "select public.jette_des_parts(%s, %s, %s) as result"
WRITE_TAKE_OUT: Final[LiteralString] = "select public.sort_des_parts(%s, %s, %s) as result"
WRITE_FREEZE: Final[LiteralString] = "select public.congele_des_parts(%s, %s, %s, %s) as result"
WRITE_CANCEL: Final[LiteralString] = "select public.annule_un_geste(%s) as result"
# Le statut rendu par la base : le statut HTTP, le texte. Le code est le statut.
REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    "aucun_foyer": (403, AUCUN_FOYER),
    "donnees_invalides": (422, "Certaines données ne sont pas valides."),
    "identifiant_deja_utilise": (409, "Cet identifiant est déjà pris."),
    "introuvable": (404, "Ce plat n'existe pas."),
    "parts_changees": (409, "Les parts ont changé. Voici la fiche à jour."),
    "part_non_eligible": (409, "Ce geste ne s'applique pas à certaines de ces parts."),
    "reglement_introuvable": (404, "Ce geste n'existe pas."),
    "annulation_trop_tard": (409, "Il est trop tard pour annuler."),
}
GESTURE_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    409: {
        "model": ProblemeDuGeste,
        "description": (
            "Une part a changé depuis la lecture (`parts_changees`) ou le geste ne la prend pas "
            "(`part_non_eligible`, avec `parts`), avec la fiche relue (`dish`) ; identifiant pris "
            "(`identifiant_deja_utilise`) ; ou un envoi en cours (`requete_en_cours`)."
        ),
    },
    **reponses_erreur(403, 404, 422),
}
GESTURE_DESCRIPTION: Final = (
    "Des parts choisies du plat, chacune à la version lue sur la fiche (1 à 50, chacune une fois), tout ou "
    "rien. Le même `id` renvoyé ne refait rien (`200`, `already_done`) ; « Annuler » le désigne jusqu'à "
    "`undo_until`. La réponse porte la fiche relue (`dish`, nulle si le plat n'a plus de part) et la semaine "
    "relue (`week_patch`). Un plat d'un autre foyer : `404`."
)


@router.post(
    "/dishes/{dish_id}/discards",
    operation_id="discard_portions",
    summary="Jeter des parts d'un plat",
    description=f"{GESTURE_DESCRIPTION} Les repas prévus de ces parts se vident (`released_meals`).",
    status_code=201,
    response_model=GestureReleasingMeals,
    responses={
        201: {"description": "Les parts sont jetées."},
        200: {"model": GestureReleasingMeals, "description": "Déjà fait : rien n'a changé."},
        **GESTURE_RESPONSES,
    },
)
async def discard_portions(
    dish_id: UUID, body: PortionGesture, response: Response, member: PersonneDuFoyer
) -> GestureReleasingMeals:
    result = await _gesture(member, WRITE_DISCARD, (body.id, dish_id, _portions(body)), response)
    return GestureReleasingMeals.model_validate(result)


@router.post(
    "/dishes/{dish_id}/take-outs",
    operation_id="take_out_portions",
    summary="Sortir des parts du congélateur",
    description=(
        f"{GESTURE_DESCRIPTION} Les parts passent au frigo, à manger d'ici demain ; chaque part sans repas "
        "reçoit un repas vide de demain à proposer (`offers`). `part_non_eligible` : `not_frozen`, "
        "`take_out_too_late`, `to_discard`, `eaten`, `discarded`."
    ),
    status_code=201,
    response_model=TakeOutDone,
    responses={
        201: {"description": "Les parts sont sorties."},
        200: {"model": TakeOutDone, "description": "Déjà fait : rien n'a changé."},
        **GESTURE_RESPONSES,
    },
)
async def take_out_portions(
    dish_id: UUID, body: PortionGesture, response: Response, member: PersonneDuFoyer
) -> TakeOutDone:
    result = await _gesture(member, WRITE_TAKE_OUT, (body.id, dish_id, _portions(body)), response)
    return TakeOutDone.model_validate(result)


@router.post(
    "/dishes/{dish_id}/freezings",
    operation_id="freeze_portions",
    summary="Congeler des parts d'un plat",
    description=(
        f"{GESTURE_DESCRIPTION} Les parts passent au congélateur pour 90 jours ; leurs repas prévus se "
        "vident si `release_planned` (`released_meals`). `part_non_eligible` : `already_frozen`, "
        "`taken_out`, `not_freezable`, `freeze_too_late`, `to_discard`, `eaten`, `discarded`."
    ),
    status_code=201,
    response_model=GestureReleasingMeals,
    responses={
        201: {"description": "Les parts sont congelées."},
        200: {"model": GestureReleasingMeals, "description": "Déjà fait : rien n'a changé."},
        **GESTURE_RESPONSES,
    },
)
async def freeze_portions(
    dish_id: UUID, body: Freezing, response: Response, member: PersonneDuFoyer
) -> GestureReleasingMeals:
    params = (body.id, dish_id, _portions(body), body.release_planned)
    result = await _gesture(member, WRITE_FREEZE, params, response)
    return GestureReleasingMeals.model_validate(result)


@router.post(
    "/gestures/{gesture_id}/cancellations",
    operation_id="cancel_gesture",
    summary="Annuler un geste de la fiche",
    description=(
        "« Annuler » après « Jeter », « Je les sors » ou « Congeler », jusqu'à son `undo_until` (30 s "
        "à l'heure de la base) : chaque part que le geste a changée et que rien n'a touchée depuis "
        "retrouve son état et sa date d'avant (`restored`) ; les autres restent telles quelles "
        "(`not_restored`). Les repas que le geste a vidés ne sont pas rattachés : la part revient libre. "
        "Rejouée : la même réponse. Au-delà de la fenêtre : `409 annulation_trop_tard`. Le geste d'un "
        "autre foyer : `404 reglement_introuvable`."
    ),
    response_model=GestureCancelled,
    responses={
        409: {
            "model": ProblemeDuGeste,
            "description": "Trop tard (`annulation_trop_tard`, avec la fiche relue) ; ou un envoi en cours "
            "(`requete_en_cours`).",
        },
        **reponses_erreur(403, 404),
    },
)
async def cancel_gesture(gesture_id: UUID, member: PersonneDuFoyer) -> GestureCancelled:
    return GestureCancelled.model_validate(await _call(member, WRITE_CANCEL, (gesture_id,)))


def _portions(body: PortionGesture) -> Jsonb:
    return Jsonb([part.model_dump(mode="json") for part in body.parts])


async def _gesture(
    member: MembreDuFoyer, query: LiteralString, params: tuple[object, ...], response: Response
) -> dict[str, Any]:
    """Appelle le geste ; rend son résultat avec la semaine relue après lui, ou lève son refus."""
    result = await _call(member, query, params)
    if result["outcome"] == "already_done":
        response.status_code = 200
    cursor = member.personne.curseur
    await cursor.execute(READ_WEEK)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    return result | {"week_patch": week_patch_of(week_of(row["week"]))}


async def _call(member: MembreDuFoyer, query: LiteralString, params: tuple[object, ...]) -> dict[str, Any]:
    cursor = member.personne.curseur
    await cursor.execute(query, params)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] != "ok":
        raise _refusal(result)
    return result


def _refusal(result: Mapping[str, Any]) -> Probleme:
    status = result["status"]
    if status not in REFUSALS:
        msg = f"Statut inattendu de la base : {status}."
        raise RuntimeError(msg)
    http, detail = REFUSALS[status]
    extensions: dict[str, Any] = {}
    if "dish" in result:
        dish = result["dish"]
        extensions["dish"] = None if dish is None else DishDetail.model_validate(dish).model_dump(mode="json")
    if "parts" in result:
        extensions["parts"] = [
            IneligiblePortion.model_validate(part).model_dump(mode="json") for part in result["parts"]
        ]
    return Probleme(http, status, detail, extensions=extensions or None)
