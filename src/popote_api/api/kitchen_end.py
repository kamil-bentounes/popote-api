"""Ce que la fin de la cuisine demande au foyer (spec § 11.6, § 4.5 ; S12c) : les durées proposées, le pouce.

`POST …/duration-proposals` répond à une proposition du bilan (`finished.proposals`), dans
`public.cuisiner_decide_d_une_duree` ; `POST …/thumbs` dit si le foyer aime la recette, dans
`public.cuisiner_donne_un_pouce`. Les deux se donnent sur une session finie.
"""

from typing import Annotated, Any, Final, LiteralString, NoReturn
from uuid import UUID

from fastapi import APIRouter, Path

from popote_api.api.plans import NOT_FOUND
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.kitchen import DurationDecision, DurationDecisionRequest, ThumbGiven, ThumbRequest
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

DECIDE: Final[LiteralString] = "select public.cuisiner_decide_d_une_duree(%s, %s, %s, %s) as result"
THUMB: Final[LiteralString] = "select public.cuisiner_donne_un_pouce(%s, %s, %s, %s) as result"


@router.post(
    "/{id}/duration-proposals",
    operation_id="post_duration_proposal_answer",
    summary="« 25 min au four la prochaine fois ? » : oui ou non",
    description=(
        "Répond à une proposition du bilan de la session (`finished.proposals`). « Oui » (`accept: true`) "
        "fait de la durée proposée celle du foyer pour cette étape : les prochains plans la lisent, la "
        "recette écrite ne change pas. « Non » ne change rien, et la proposition ne revient pas avant "
        "trois nouvelles sessions rallongées. Une réponse déjà donnée depuis la fin de la session rend "
        "`outcome: already_done` avec elle. Tout membre du foyer peut répondre. `404 "
        "proposition_introuvable` pour une étape que le bilan ne propose pas, `409 "
        "session_etat_incompatible` (avec `state`) avant la fin de la cuisine, `404 session_introuvable` "
        "hors du foyer."
    ),
    response_model=DurationDecision,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_duration_proposal_answer(
    member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")], answer: DurationDecisionRequest
) -> DurationDecision:
    result = await _call(
        member.personne.curseur, DECIDE, session_id, answer.recipe_id, answer.step_rank, answer.accept
    )
    match result["status"]:
        case "ok":
            return DurationDecision.model_validate(result)
        case "proposition_introuvable":
            raise Probleme(404, "proposition_introuvable", "Le bilan de cette session ne propose pas cela.")
        case status:
            _refuse_the_end(status, result)


@router.post(
    "/{id}/thumbs",
    operation_id="post_cooking_thumb",
    summary="Le pouce de la fin : on aime, plus jamais, ou pas tout de suite",
    description=(
        "Un pouce levé (`up`) dit « On aime » la recette ; baissé, `reason: never` dit « Plus jamais » et "
        "`not_now` (« juste pas tout de suite ») n'écrit rien. Rien n'est obligatoire ; le même pouce "
        "redonné ne change rien. La préférence est celle de `PUT /recipes/{id}/preference`, dont la "
        "version avance. Rend la préférence du foyer après le pouce. `404 recette_introuvable` pour une "
        "recette qui n'est pas au menu de la session, `409 session_etat_incompatible` (avec `state`) avant "
        "la fin de la cuisine, `404 session_introuvable` hors du foyer ; `422` pour un pouce baissé sans "
        "raison ou levé avec une."
    ),
    response_model=ThumbGiven,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_thumb(
    member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")], thumb: ThumbRequest
) -> ThumbGiven:
    result = await _call(
        member.personne.curseur, THUMB, session_id, thumb.recipe_id, thumb.kind, thumb.reason
    )
    match result["status"]:
        case "ok":
            return ThumbGiven.model_validate(result)
        case "recette_introuvable":
            raise Probleme(404, "recette_introuvable", "Cette recette n'est pas au menu de la session.")
        case status:
            _refuse_the_end(status, result)


async def _call(cursor: Curseur, sql: LiteralString, *parameters: object) -> dict[str, Any]:
    await cursor.execute(sql, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    return result


def _refuse_the_end(status: str, result: dict[str, Any]) -> NoReturn:
    match status:
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "La cuisine n'est pas finie.",
                extensions={"state": result["state"]},
            )
        case "session_introuvable":
            raise NOT_FOUND
        case "aucun_foyer":
            # La personne a quitté le foyer depuis le contrôle de sa session.
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case _:
            raise RuntimeError(f"Statut inattendu de la base : {status}.")
