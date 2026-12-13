"""`GET /api/v1/me/review` : le bilan des 7 ou 28 derniers jours, pour moi ou pour l'autre membre (plan
« Semaine et Frigo », W9 ; spec § 7).

`public.bilan_jours` découpe les jours à l'heure de la base, jusqu'à hier, et ne rend rien pour une personne
hors du foyer ; `domain/review.py` en tire les moyennes, le « sur N » et la phrase.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain import review as domain
from popote_api.errors import Probleme, reponses_erreur
from popote_api.schemas.bilan import (
    Review,
    ReviewAverages,
    ReviewedDay,
    ReviewGoal,
    ReviewInGoals,
    ReviewPeriod,
)
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["semaine"])

READ_REVIEW: Final[LiteralString] = "select public.bilan_jours(%s, %s) as review"


@router.get(
    "/review",
    operation_id="get_review",
    summary="Le bilan des derniers jours : moyennes, jours dans les objectifs, série, parts jetées",
    description=(
        "Les 7 ou 28 jours qui finissent hier (Paris), pour moi ou, avec `person_id`, pour l'autre membre du "
        "foyer : chaque jour, complet ou non, ses valeurs et l'objectif valable ce jour-là ; les moyennes "
        "des jours complets ; les jours dans leurs objectifs sur les jours jugés ; la série ; les parts du "
        "foyer jetées ; la phrase (un code). Une personne d'un autre foyer ou inconnue : `404 introuvable`."
    ),
    response_model=Review,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 404, 412, 422),
    },
)
async def read_review(
    request: Request,
    member: PersonneDuFoyer,
    period: Annotated[ReviewPeriod, Query(description="La période : les 7 ou les 28 derniers jours.")] = (
        "last_7_days"
    ),
    person_id: Annotated[UUID | None, Query(description="Un membre du foyer ; moi par défaut.")] = None,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_REVIEW, (person_id or member.personne.id, period))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if row["review"] is None:
        raise Probleme(404, "introuvable", "Cette personne n'est pas de ton foyer.")
    body = review_of(row["review"]).model_dump(mode="json")
    # Sans l'heure, qui change à chaque lecture : le même bilan garde la même étiquette.
    content = {key: value for key, value in body.items() if key != "server_now"}
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(content).body)), body)


def review_of(state: dict[str, Any]) -> Review:
    """Le bilan que `public.bilan_jours` a découpé, chiffré par `domain.review`."""
    days = [
        domain.ReviewDay(
            complete=day["complete"],
            energy_kcal=day["energy_kcal"],
            protein_g=day["protein_g"],
            goal=None if day["goal"] is None else domain.Goal(**day["goal"]),
        )
        for day in state["days"]
    ]
    figures = domain.review(days, period_days=len(days))
    return Review(
        person_id=state["person_id"],
        period=state["period"],
        days=[
            ReviewedDay.model_validate(raw | {"in_goals": domain.in_goals(day)})
            for raw, day in zip(state["days"], days, strict=True)
        ],
        complete_days=figures.complete_days,
        averages=ReviewAverages(
            energy_kcal=figures.average_energy_kcal,
            protein_g=figures.average_protein_g,
            goal=None
            if figures.goal is None
            else ReviewGoal.model_validate(figures.goal, from_attributes=True),
            variable_goal=figures.variable_goal,
        ),
        in_goals=ReviewInGoals(days=figures.days_in_goals, out_of=figures.judged_days),
        streak=state["streak"],
        discarded=state["discarded"],
        phrase=figures.phrase,
        server_now=state["server_now"],
    )
