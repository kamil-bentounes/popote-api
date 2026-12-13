"""Les objectifs (R2) : `GET /api/v1/me/goals` (les siens et leur effet), `GET /api/v1/me/goals/preview`
(la part d'un repas, sans rien écrire), `GET /api/v1/household/members/{member_id}/goals` (ceux de l'autre
membre et ses jauges du jour, en lecture seule : aucune route ne les écrit) et `POST /api/v1/me/goal-changes`
(un changement daté des siens).

Les jours viennent de la base (`public.maintenant()`, jours de Paris) ; les bornes et la part d'un repas, de
`domain.goals`, que la base garde à l'identique.
"""

from collections.abc import Callable
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.goals import BOUNDS, Goal, per_meal
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.objectifs import (
    DatedGoal,
    GoalBound,
    GoalBounds,
    GoalChange,
    GoalChangeRecorded,
    GoalPreview,
    MemberGoals,
    MyGoals,
    PerMeal,
)
from popote_api.schemas.reglages import GoalsCard, PendingGoals, SettingsCards, SettingsPatch
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import EXIGE_UN_FOYER, PersonneDuFoyer

router = APIRouter(prefix="/me/goals", tags=["objectifs"])
member_router = APIRouter(prefix="/household/members", tags=["objectifs"])
change_router = APIRouter(prefix="/me/goal-changes", tags=["objectifs"], route_class=RouteIdempotente)

READ_MY_GOALS: Final[LiteralString] = (
    "select *, public.maintenant() as server_now from public.mes_objectifs()"
)
RECORD_GOAL_CHANGE: Final[LiteralString] = (
    "select outcome, effective_from from public.regle_mes_objectifs(%s, %s, %s, %s)"
)
READ_MEMBER_GOALS: Final[LiteralString] = "select * from public.objectifs_de_l_autre(%s)"

ETAG_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    200: {"headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}},
    304: REPONSE_304,
}
BOUNDS_BODY: Final = GoalBounds(
    **{
        goal: GoalBound(min=bound.minimum, max=bound.maximum, step=bound.step)
        for goal, bound in BOUNDS.items()
    }
)
OUT_OF_BOUNDS: Final[dict[Goal, str]] = {
    "energy_kcal": "L'énergie va de {min} à {max} kcal par jour, par pas de {step}.",
    "protein_g": "Les protéines vont de {min} à {max} g par jour, par pas de {step}.",
}
MEMBER_NOT_FOUND: Final = Probleme(404, "membre_introuvable", "Cette personne n'est pas dans ton foyer.")
EFFECTIVE_DATE_CHANGED: Final = (
    "Minuit est passé : ce changement vaudra à partir d'un autre jour. Confirme-le."
)
ID_ALREADY_USED: Final = "Cet identifiant de changement a déjà servi pour un autre changement : changes-en."


def _dated_goal(row: dict[str, Any], prefix: str) -> DatedGoal | None:
    if row[f"{prefix}_from"] is None:
        return None
    return DatedGoal(
        energy_kcal=row[f"{prefix}_energy_kcal"],
        protein_g=row[f"{prefix}_protein_g"],
        effective_from=row[f"{prefix}_from"],
    )


def _per_meal(energy_kcal: int, protein_g: int) -> PerMeal:
    energy, protein = per_meal(energy_kcal, protein_g)
    return PerMeal(energy_kcal=energy, protein_g=protein)


def _check_bounds(energy_kcal: int, protein_g: int, location: Callable[[Goal], dict[str, Any]]) -> None:
    """`422 objectif_hors_bornes` pour le premier hors bornes, l'énergie d'abord.

    Les extensions ne portent les bornes que d'un objectif ; le front les reprend dans son message (« Entre
    1 200 et 4 000 kcal. »). `location` désigne l'objectif en cause, dans la requête ou dans le corps.
    """
    goals: dict[Goal, int] = {"energy_kcal": energy_kcal, "protein_g": protein_g}
    for goal, value in goals.items():
        bound = BOUNDS[goal]
        if not bound.contains(value):
            limits = {"min": bound.minimum, "max": bound.maximum, "step": bound.step}
            detail = OUT_OF_BOUNDS[goal].format(**limits)
            raise Probleme(
                422,
                "objectif_hors_bornes",
                detail,
                errors=[{**location(goal), "message": detail}],
                extensions=limits,
            )


async def _read_my_goals(cursor: Curseur) -> dict[str, Any]:
    await cursor.execute(READ_MY_GOALS)
    row = await cursor.fetchone()
    if row is None:
        # Le profil a disparu entre sa lecture et celle des objectifs (un effacement en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    return row


def _settings_patch(row: dict[str, Any]) -> SettingsPatch:
    latest = _dated_goal(row, "pending") or _dated_goal(row, "current")
    return SettingsPatch(
        cards=SettingsCards(
            goals=GoalsCard(
                state="set" if latest else "to_set",
                energy_kcal=latest.energy_kcal if latest else None,
                protein_g=latest.protein_g if latest else None,
                pending=PendingGoals(effective_from=row["pending_from"]) if row["pending_from"] else None,
            )
        ),
        server_now=row["server_now"],
    )


def _conditional(request: Request, body: dict[str, Any]) -> Response:
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.get(
    "",
    operation_id="get_my_goals",
    summary="Ses objectifs et leur effet",
    description=(
        "Les bornes et les pas admis, l'objectif qui vaut aujourd'hui, le changement en attente, le dernier "
        "enregistré et la part d'un repas, et le jour où vaudrait un objectif enregistré maintenant. Ceux de "
        "la personne seulement. `403 aucun_foyer` sans foyer."
    ),
    response_model=MyGoals,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**ETAG_RESPONSES, **reponses_erreur(400, 403, 412)},
)
async def read_my_goals(request: Request, member: PersonneDuFoyer) -> Response:
    row = await _read_my_goals(member.personne.curseur)
    current, pending = _dated_goal(row, "current"), _dated_goal(row, "pending")
    latest = pending or current
    body = MyGoals(
        bounds=BOUNDS_BODY,
        current=current,
        pending=pending,
        latest=latest,
        per_meal=_per_meal(latest.energy_kcal, latest.protein_g) if latest else None,
        first_time=row["first_time"],
        effective_from_next=row["effective_from_next"],
        version=row["version"],
    )
    return _conditional(request, body.model_dump(mode="json"))


@router.get(
    "/preview",
    operation_id="preview_my_goals",
    summary="La part d'un repas pour des objectifs, sans les enregistrer",
    description=(
        "Vérifie les objectifs comme leur enregistrement et rend la part d'un repas. N'écrit rien. "
        "`422 objectif_hors_bornes` (le premier en cause, l'énergie d'abord) avec ses bornes en extensions "
        "`min`, `max` et `step`."
    ),
    response_model=GoalPreview,
    dependencies=[EXIGE_UN_FOYER],
    responses=reponses_erreur(403, 422),
)
async def preview_my_goals(
    energy_kcal: Annotated[int, Query(description="L'énergie par jour, en kcal.")],
    protein_g: Annotated[int, Query(description="Les protéines par jour, en grammes.")],
) -> GoalPreview:
    _check_bounds(energy_kcal, protein_g, lambda goal: {"parameter": {"name": goal, "in": "query"}})
    return GoalPreview(per_meal=_per_meal(energy_kcal, protein_g))


@member_router.get(
    "/{member_id}/goals",
    operation_id="get_household_member_goals",
    summary="Les objectifs de l'autre membre et ses jauges du jour",
    description=(
        "L'objectif qui lui vaut aujourd'hui, son changement en attente et ses deux jauges du jour, en "
        "lecture seule. `404 membre_introuvable` pour soi-même, une personne d'un autre foyer ou partie. "
        "`403 aucun_foyer` sans foyer."
    ),
    response_model=MemberGoals,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**ETAG_RESPONSES, **reponses_erreur(400, 403, 404, 412)},
)
async def read_member_goals(
    request: Request,
    member: PersonneDuFoyer,
    member_id: Annotated[UUID, Path(description="L'autre membre du foyer.")],
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_MEMBER_GOALS, (member_id,))
    row = await cursor.fetchone()
    if row is None:
        raise MEMBER_NOT_FOUND
    current = _dated_goal(row, "current")
    body = MemberGoals.model_validate(
        {
            "current": current,
            "pending": _dated_goal(row, "pending"),
            "today": {
                "day": row["day"],
                "energy": {"value": row["today_energy"], "goal": current.energy_kcal if current else None},
                "protein": {"value": row["today_protein"], "goal": current.protein_g if current else None},
            },
        }
    )
    return _conditional(request, body.model_dump(mode="json"))


@change_router.post(
    "",
    operation_id="create_goal_change",
    summary="Enregistrer un changement de ses objectifs",
    description=(
        "Le changement vaut le lendemain, en jour de Paris ; le tout premier objectif, dès aujourd'hui. "
        "`effective_from` est le jour que la personne a vu : si la base en calcule un autre (minuit est "
        "passé), `409 date_d_effet_changee` avec le bon en extension `effective_from`, rien n'est écrit. Un "
        "autre changement le même jour remplace celui en attente. Le même `id` rejoué avec le même contenu "
        "(un autre appareil) : `200`, `outcome: already_done` ; avec un autre contenu : "
        "`409 identifiant_deja_utilise`. Un `409` porte l'état à jour dans `extensions.settings`. "
        "`422 objectif_hors_bornes` (le premier en cause, l'énergie d'abord), avant toute écriture. "
        "`403 aucun_foyer` sans foyer."
    ),
    status_code=201,
    response_model=GoalChangeRecorded,
    responses={
        201: {
            "description": "Le changement est enregistré.",
            "headers": {
                "Location": {"description": "Les objectifs, à relire.", "schema": {"type": "string"}}
            },
        },
        200: {"model": GoalChangeRecorded, "description": "Déjà enregistré."},
        **reponses_erreur(403, 409, 422),
    },
)
async def record_goal_change(
    body: GoalChange, response: Response, member: PersonneDuFoyer
) -> GoalChangeRecorded:
    _check_bounds(body.energy_kcal, body.protein_g, lambda goal: {"pointer": f"/{goal}"})
    cursor = member.personne.curseur
    await cursor.execute(RECORD_GOAL_CHANGE, (body.id, body.energy_kcal, body.protein_g, body.effective_from))
    result = await cursor.fetchone()
    assert result is not None  # noqa: S101  # la fonction rend toujours une ligne
    outcome, effective_from = result["outcome"], result["effective_from"]
    # Après un départ concurrent (`aucun_foyer`), `mes_objectifs` ne rend aucune ligne : `403 aucun_foyer`.
    patch = _settings_patch(await _read_my_goals(cursor))
    match outcome:
        case "ok":
            response.headers["Location"] = "/api/v1/me/goals"
            return GoalChangeRecorded(outcome="done", effective_from=effective_from, patch=patch)
        case "already_done":
            response.status_code = 200
            return GoalChangeRecorded(outcome="already_done", effective_from=effective_from, patch=patch)
        case "date_d_effet_changee":
            extensions = {
                "effective_from": effective_from.isoformat(),
                "settings": patch.model_dump(mode="json"),
            }
            raise Probleme(409, "date_d_effet_changee", EFFECTIVE_DATE_CHANGED, extensions=extensions)
        case "identifiant_deja_utilise":
            extensions = {"settings": patch.model_dump(mode="json")}
            raise Probleme(409, "identifiant_deja_utilise", ID_ALREADY_USED, extensions=extensions)
    # `hors_bornes` compris : les bornes ont été vérifiées plus haut, la base n'en a pas d'autres.
    msg = f"Issue inattendue de regle_mes_objectifs : {outcome}."
    raise RuntimeError(msg)
