"""Les objectifs (R2) : `GET /api/v1/me/goals` (les siens et leur effet), `GET /api/v1/me/goals/preview`
(la part d'un repas, sans rien écrire) et `GET /api/v1/household/members/{member_id}/goals` (ceux de l'autre
membre et ses jauges du jour, en lecture seule : aucune route ne les écrit).

Les jours viennent de la base (`public.maintenant()`, jours de Paris) ; les bornes et la part d'un repas, de
`domain.goals`, que la base garde à l'identique.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.goals import BOUNDS, Goal, per_meal
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.objectifs import (
    DatedGoal,
    GoalBound,
    GoalBounds,
    GoalPreview,
    MemberGoals,
    MyGoals,
    PerMeal,
)
from popote_api.security.session import EXIGE_UN_FOYER, PersonneDuFoyer

router = APIRouter(prefix="/me/goals", tags=["objectifs"])
member_router = APIRouter(prefix="/household/members", tags=["objectifs"])

READ_MY_GOALS: Final[LiteralString] = "select * from public.mes_objectifs()"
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


def _out_of_bounds(goal: Goal) -> Probleme:
    """Ses bornes en extensions : le front compose son message (« Entre 1 200 et 4 000 kcal. »)."""
    bound = BOUNDS[goal]
    limits = {"min": bound.minimum, "max": bound.maximum, "step": bound.step}
    detail = OUT_OF_BOUNDS[goal].format(**limits)
    return Probleme(
        422,
        "objectif_hors_bornes",
        detail,
        errors=[{"parameter": {"name": goal, "in": "query"}, "message": detail}],
        extensions=limits,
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
    cursor = member.personne.curseur
    await cursor.execute(READ_MY_GOALS)
    row = await cursor.fetchone()
    if row is None:
        # Le profil a disparu entre sa lecture et celle des objectifs (un effacement en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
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
    goals: dict[Goal, int] = {"energy_kcal": energy_kcal, "protein_g": protein_g}
    # Le premier en cause, l'énergie d'abord : les extensions ne portent les bornes que d'un objectif.
    for goal, value in goals.items():
        if not BOUNDS[goal].contains(value):
            raise _out_of_bounds(goal)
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
