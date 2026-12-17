"""Les gestes de la fiche d'un plat (plan « Semaine et Frigo », W15c, W15d, S8 ; spec § 9, § 10 ; D10).

« Jeter », « Je les sors » et « Congeler » prennent des parts choisies d'un plat, chacune à la version que la
fiche a donnée, tout ou rien : `public.jette_des_parts` (0283), `public.sort_des_parts` et
`public.congele_des_parts` (0284). « Annuler » (`public.annule_un_geste`, 0283, 0952) rend à chaque part
intacte son état d'avant et ses repas prévus encore libres, dans les 30 s à l'heure de la base. Chaque
fonction prend ses verrous dans l'ordre de 0272 : deux téléphones du même foyer ne prennent jamais deux fois
la même part et ne se bloquent jamais.

« Et ta part de lasagnes ? » (`public.repond_a_une_part`, 0288, D20) dit plus tard le devenir d'une part
prévue qu'on n'a pas mangée et qui attend sa réponse ; n'importe quel membre du foyer répond.

« En manger une » (`public.mange_des_parts`, 0451) fait des parts choisies le repas montré à l'écran, à la
place du plat prévu, comme une saisie : « Annuler » est celui de la saisie
(`/me/meal-entries/{entry_id}/cancellations`).

« Corriger » (`public.corrige_des_parts`, 0285) et « Retirer » (`public.retire_des_parts`, 0285) réparent une
saisie : ni identifiant de geste ni « Annuler » ; un envoi répété se rejoue par `Idempotency-Key`. Un retrait
efface la part, qui n'est jamais comptée comme jetée. Avant de corriger le jour de cuisson, la fiche lit ce
que la correction viderait de la semaine (`public.apercu_d_une_correction`, 0958), sans rien écrire.

Une réponse porte la fiche relue ; un geste réussi, la semaine relue dans la même transaction. Un refus lève
`Probleme` avant que `RouteIdempotente` garde la réponse. Le plat ou le geste d'un autre foyer se lit comme un
inconnu : `404`, sans rien révéler.
"""

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from psycopg.types.json import Jsonb

from popote_api.api.semaine import READ_WEEK, week_of, week_patch_of
from popote_api.domain.moment import REPAS_BASE, moment_de
from popote_api.errors import AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.frigo import DishDetail
from popote_api.schemas.plats import (
    PORTIONS_MAX,
    ChosenPortions,
    Correction,
    CorrectionDone,
    CorrectionPreview,
    Eating,
    Freezing,
    GestureCancelled,
    GestureReleasingMeals,
    IneligiblePortion,
    PortionFateAnswer,
    PortionFateDone,
    PortionGesture,
    ProblemeDuGeste,
    Removal,
    RemovalDone,
    TakeOutDone,
)
from popote_api.schemas.repas import PortionsEaten
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(tags=["frigo"], route_class=RouteIdempotente)

WRITE_DISCARD: Final[LiteralString] = "select public.jette_des_parts(%s, %s, %s) as result"
WRITE_TAKE_OUT: Final[LiteralString] = "select public.sort_des_parts(%s, %s, %s) as result"
WRITE_FREEZE: Final[LiteralString] = "select public.congele_des_parts(%s, %s, %s, %s) as result"
WRITE_CANCEL: Final[LiteralString] = "select public.annule_un_geste(%s) as result"
WRITE_CORRECTION: Final[LiteralString] = "select public.corrige_des_parts(%s, %s, %s) as result"
READ_CORRECTION_PREVIEW: Final[LiteralString] = "select public.apercu_d_une_correction(%s, %s, %s) as result"
WRITE_REMOVAL: Final[LiteralString] = "select public.retire_des_parts(%s, %s, %s) as result"
WRITE_FATE: Final[LiteralString] = "select public.repond_a_une_part(%s, %s, %s, %s) as result"
WRITE_EATING: Final[LiteralString] = (
    "select public.mange_des_parts(%s, %s, %s, %s, %s, %s, %s, %s, %s) as result"
)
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
    "cible_impossible": (422, "Ce jour est dans le futur."),
    "correction_non_prudente": (422, "Cette correction éloignerait la date à manger."),
}
FATE_REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    **REFUSALS,
    "introuvable": (404, "Cette part n'existe pas."),
    "parts_changees": (409, "Cette part a changé. Voici la fiche à jour."),
    "part_non_eligible": (409, "Ce devenir ne s'applique pas à cette part."),
}
EATING_REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    **REFUSALS,
    "cible_impossible": (422, "Ce repas ne se note pas : il est à venir, ou trop ancien."),
    "part_non_eligible": (409, "Certaines de ces parts ne se mangent pas : `parts` dit pourquoi."),
    "repas_change": (409, "Le plat de ce repas a changé entre-temps. Voici la fiche à jour."),
    "repas_deja_note": (409, "Ce repas est déjà noté. Voici la fiche à jour."),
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
REPAIR_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    409: {
        "model": ProblemeDuGeste,
        "description": (
            "Une part a changé depuis la lecture (`parts_changees`) ou ne se prend pas (`part_non_eligible`, "
            "avec `parts`), avec la fiche relue (`dish`) ; ou un envoi en cours (`requete_en_cours`)."
        ),
    },
    **reponses_erreur(403, 404, 422),
}
REPAIR_DESCRIPTION: Final = (
    "Des parts choisies du plat, chacune à la version lue sur la fiche (1 à 50, chacune une fois), tout "
    "ou rien ; ni les parts mangées, ni les jetées, ni celles à jeter (`part_non_eligible`). La réponse "
    "porte la fiche relue (`dish`, nulle si le plat n'a plus de part) et la semaine relue (`week_patch`). "
    "Un plat d'un autre foyer : `404`."
)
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
        f"{GESTURE_DESCRIPTION} Les parts passent au frigo, à manger d'ici demain ; un repas prévu plus tard "
        "les lâche (`released_meals`). Chaque part sans repas reçoit un repas vide de demain à proposer "
        "(`offers`). `part_non_eligible` : `not_frozen`, "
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
        "(`not_restored`). Une part rendue reprend les repas prévus que le geste a vidés s'ils sont encore "
        "libres ; ceux qui ont pris autre chose depuis sont les `lost_meals`, et la part revient libre. "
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


@router.post(
    "/dishes/{dish_id}/corrections",
    operation_id="correct_portions",
    summary="Corriger le jour de cuisson ou la personne de parts",
    description=(
        f"{REPAIR_DESCRIPTION} `cooked_on` dans le futur : `422 cible_impossible` ; plus tard que celui "
        "d'une part choisie : `422 correction_non_prudente`, une correction ne repousse jamais la date à "
        "manger ; une date rapprochée vide les repas prévus de la part à partir de ce jour-là "
        "(`released_meals`). `for_person_id` hors du foyer : `422 donnees_invalides`."
    ),
    response_model=CorrectionDone,
    responses={200: {"description": "Les parts sont corrigées."}, **REPAIR_RESPONSES},
)
async def correct_portions(dish_id: UUID, body: Correction, member: PersonneDuFoyer) -> CorrectionDone:
    changes = body.model_dump(mode="json", include=body.model_fields_set & {"cooked_on", "for_person_id"})
    result = await _call(member, WRITE_CORRECTION, (dish_id, _portions(body), Jsonb(changes)))
    return CorrectionDone.model_validate(await _with_week(member, result))


@router.get(
    "/dishes/{dish_id}/correction-preview",
    operation_id="preview_portion_correction",
    summary="Ce que corriger le jour de cuisson viderait de la semaine",
    description=(
        "Joue la correction du jour de cuisson de parts choisies du plat (`POST …/corrections`), sans "
        "rien écrire, pour que la fiche dise avant les repas prévus qu'elle viderait (`released_meals`). "
        "Les parts se lisent telles qu'elles sont, sans version. Les mêmes refus que la correction : "
        "`422 cible_impossible`, `422 correction_non_prudente`, `422 donnees_invalides` (des parts hors "
        "bornes ou données deux fois) ; un plat d'un autre foyer : `404`."
    ),
    response_model=CorrectionPreview,
    responses={
        409: {
            "model": ProblemeDuGeste,
            "description": "Une part n'est pas du plat (`parts_changees`) ou ne se corrige pas "
            "(`part_non_eligible`, avec `parts`), avec la fiche relue (`dish`).",
        },
        **reponses_erreur(403, 404, 422),
    },
)
async def preview_portion_correction(
    dish_id: UUID,
    member: PersonneDuFoyer,
    cooked_on: Annotated[date, Query(description="Le vrai jour de cuisson que la fiche propose.")],
    portion_id: Annotated[
        list[UUID],
        Query(min_length=1, max_length=PORTIONS_MAX, description="Des parts du plat, chacune une fois."),
    ],
) -> CorrectionPreview:
    result = await _call(member, READ_CORRECTION_PREVIEW, (dish_id, portion_id, cooked_on))
    return CorrectionPreview.model_validate(result)


@router.post(
    "/dishes/{dish_id}/removals",
    operation_id="remove_portions",
    summary="Retirer des parts d'un plat",
    description=(
        f"{REPAIR_DESCRIPTION} Les parts s'effacent, sans être comptées comme jetées, et leurs repas prévus "
        "se vident (`released_meals`). `ate_it` prend aussi une part à jeter depuis 7 jours ou plus ; plus "
        "récente : `part_non_eligible`, `still_notable`."
    ),
    response_model=RemovalDone,
    responses={200: {"description": "Les parts sont retirées."}, **REPAIR_RESPONSES},
)
async def remove_portions(dish_id: UUID, body: Removal, member: PersonneDuFoyer) -> RemovalDone:
    result = await _call(member, WRITE_REMOVAL, (dish_id, _portions(body), body.reason))
    return RemovalDone.model_validate(await _with_week(member, result))


@router.post(
    "/parts/{portion_id}/fates",
    operation_id="answer_portion_fate",
    summary="Dire le devenir d'une part prévue qu'on n'a pas mangée",
    description=(
        "« Et ta part de lasagnes ? » : la part prévue d'un repas noté autrement attend sa réponse ; un "
        "membre du foyer la donne, à la version lue de la part. « Au frigo » la laisse libre, sa date "
        "inchangée, et offre le prochain repas vide de la personne (`offer`) ; « Au congélateur » la "
        "congèle ; « À la poubelle » la jette. Le même `id` renvoyé ne refait rien (`200`, `already_done`). "
        "La réponse porte la semaine relue (`week_patch`). Les `409` portent la fiche relue (`dish`) : "
        "`parts_changees` (la part a changé, ou n'attend plus de réponse), `part_non_eligible` (`parts` dit "
        "pourquoi : `taken_out`, `not_freezable`, `freeze_too_late`...). Une part d'un autre foyer : `404`."
    ),
    status_code=201,
    response_model=PortionFateDone,
    responses={
        201: {"description": "Le devenir est dit."},
        200: {"model": PortionFateDone, "description": "Déjà fait : rien n'a changé."},
        **GESTURE_RESPONSES,
    },
)
async def answer_portion_fate(
    portion_id: UUID, body: PortionFateAnswer, response: Response, member: PersonneDuFoyer
) -> PortionFateDone:
    params = (body.id, portion_id, body.version, body.fate)
    result = await _gesture(member, WRITE_FATE, params, response, FATE_REFUSALS)
    return PortionFateDone.model_validate(result)


@router.post(
    "/dishes/{dish_id}/eatings",
    operation_id="eat_portions",
    summary="Manger des parts d'un plat à un repas",
    description=(
        "« En manger une » : les parts choisies du plat, chacune à la version lue sur la fiche (1 à 50, "
        "chacune une fois), deviennent le repas montré à l'écran (`day`, `meal` : aujourd'hui ou l'un des 7 "
        "jours passés), à la place du plat prévu, ou s'ajoutent au repas déjà noté (`addition`). La part "
        "prévue qui n'est pas mangée prend `part_fate`, ou attend sa réponse. Une part prévue au repas d'un "
        "membre du foyer lui laisse un repas vide (`lost_meals`, il est averti). Le même `id` renvoyé ne "
        "mange rien de plus (`200`, `already_done`) ; « Annuler » est celui de la saisie. La réponse porte "
        "la fiche relue (`dish`, nulle si le plat n'a plus de part) et le morceau d'« Aujourd'hui » "
        "(`patch`). `part_non_eligible` (`parts` dit pourquoi) : `to_discard` sans `expired_ok` ou sur le "
        "repas en cours, ou la part prévue qui ne prend pas `part_fate`. Un plat d'un autre foyer : `404`."
    ),
    status_code=201,
    response_model=PortionsEaten,
    responses={
        201: {
            "description": "Les parts sont mangées.",
            "headers": {"Location": {"description": "La saisie.", "schema": {"type": "string"}}},
        },
        200: {"model": PortionsEaten, "description": "Déjà fait : rien n'a changé."},
        409: {
            "model": ProblemeDuGeste,
            "description": (
                "Une part a changé depuis la lecture (`parts_changees`) ou ne se mange pas "
                "(`part_non_eligible`, avec `parts`), le repas est déjà noté « rien » (`repas_deja_note`) "
                "ou a changé (`repas_change`), avec la fiche relue (`dish`) ; identifiant pris "
                "(`identifiant_deja_utilise`) ; ou un envoi en cours (`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 404, 422),
    },
)
async def eat_portions(
    dish_id: UUID, body: Eating, request: Request, response: Response, member: PersonneDuFoyer
) -> PortionsEaten:
    now: datetime = request.app.state.horloge()
    moment = moment_de(now)
    params = (
        body.id,
        dish_id,
        body.day,
        REPAS_BASE[body.meal],
        _portions(body),
        body.expired_ok,
        body.part_fate,
        moment.day,
        REPAS_BASE[moment.meal],
    )
    result = await _call(member, WRITE_EATING, params, EATING_REFUSALS)
    eaten = PortionsEaten.model_validate(
        result
        | {"patch": result["today"] | {"server_now": now.astimezone(UTC), "outcome": result["outcome"]}}
    )
    if result["replay"]:
        response.status_code = 200
    else:
        response.headers["Location"] = f"/api/v1/me/meal-entries/{eaten.entry.id}"
    return eaten


def _portions(body: ChosenPortions) -> Jsonb:
    return Jsonb([part.model_dump(mode="json") for part in body.parts])


async def _gesture(
    member: MembreDuFoyer,
    query: LiteralString,
    params: tuple[object, ...],
    response: Response,
    refusals: Mapping[str, tuple[int, str]] = REFUSALS,
) -> dict[str, Any]:
    """Appelle le geste ; rend son résultat avec la semaine relue après lui, ou lève son refus."""
    result = await _call(member, query, params, refusals)
    if result["outcome"] == "already_done":
        response.status_code = 200
    return await _with_week(member, result)


async def _with_week(member: MembreDuFoyer, result: dict[str, Any]) -> dict[str, Any]:
    """Ajoute au résultat la semaine relue après l'écriture, dans la même transaction."""
    cursor = member.personne.curseur
    await cursor.execute(READ_WEEK)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    return result | {"week_patch": week_patch_of(week_of(row["week"]))}


async def _call(
    member: MembreDuFoyer,
    query: LiteralString,
    params: tuple[object, ...],
    refusals: Mapping[str, tuple[int, str]] = REFUSALS,
) -> dict[str, Any]:
    cursor = member.personne.curseur
    await cursor.execute(query, params)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] != "ok":
        raise _refusal(result, refusals)
    return result


def _refusal(result: Mapping[str, Any], refusals: Mapping[str, tuple[int, str]]) -> Probleme:
    status = result["status"]
    if status not in refusals:
        msg = f"Statut inattendu de la base : {status}."
        raise RuntimeError(msg)
    http, detail = refusals[status]
    extensions: dict[str, Any] = {}
    if "dish" in result:
        dish = result["dish"]
        extensions["dish"] = None if dish is None else DishDetail.model_validate(dish).model_dump(mode="json")
    if "parts" in result:
        extensions["parts"] = [
            IneligiblePortion.model_validate(part).model_dump(mode="json") for part in result["parts"]
        ]
    return Probleme(http, status, detail, extensions=extensions or None)
