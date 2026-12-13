"""Les soucis pendant la cuisine (spec § 11.2 « Un souci ») : « Raté ».

`POST …/problems` `{kind: failed}` refait une étape commencée et ce qui en dépend, ou laisse tomber ses
recettes, dans `public.cuisiner_signale_un_rate`. La clé du geste le rend rejouable, comme « Fait ».
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path

from popote_api.api.plans import NOT_FOUND
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.kitchen import FailedStep, StepFailed
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

FAILED: Final[LiteralString] = "select public.cuisiner_signale_un_rate(%s, %s, %s, %s) as result"


@router.post(
    "/{id}/problems",
    operation_id="post_cooking_problem",
    summary="« Raté » : refaire l'étape, ou laisser tomber le plat",
    description=(
        "Sur une étape commencée (finie, en main d'un cuisinier, ou dont le minuteur tourne). `redo` rend à "
        "faire l'étape et celles qui en dépendent, même de loin, qui étaient finies, en main ou au minuteur, "
        "et les nomme (`redo`) ; leurs minuteurs s'arrêtent, et celui d'une étape qui se fait seule repart "
        "s'il ne lui manque rien. `drop` retire du menu les recettes de l'étape (`dropped_recipe_ids`) et "
        "leurs étapes restantes : elles ne seront pas dressées ; si plus rien ne reste à faire, la session "
        "passe à ranger avec son bilan (`finished`), ou s'arrête (`stopped`) si plus aucune recette ne "
        "reste. Tout membre du foyer peut le dire. `key` est l'identifiant du geste : la même clé rejouée "
        "par la même personne rend la même réponse sans rien refaire. `409 etape_pas_commencee` pour une "
        "étape à faire pas encore commencée ou passée, `409 plan_perime` pour une étape inconnue ou d'une "
        "recette déjà laissée, `409 session_etat_incompatible` (avec `state`) hors de la cuisson, `409 "
        "identifiant_pris` pour une clé d'un autre geste, `403 geste_d_un_autre_compte` pour la clé d'une "
        "autre personne, `404 session_introuvable` hors du foyer."
    ),
    response_model=StepFailed,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_problem(
    member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")], problem: FailedStep
) -> StepFailed:
    cursor = member.personne.curseur
    await cursor.execute(FAILED, (session_id, problem.key, problem.step_id, problem.choice))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok":
            return StepFailed.model_validate(result)
        case "etape_pas_commencee":
            raise Probleme(409, "etape_pas_commencee", "Cette étape n'est pas commencée : rien n'est raté.")
        case "plan_perime":
            raise Probleme(409, "plan_perime", "Le plan a changé : cette étape n'est plus à faire.")
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "Les soucis se signalent pendant la cuisson.",
                extensions={"state": result["state"]},
            )
        case "identifiant_pris":
            raise Probleme(
                409, "identifiant_pris", "Cet identifiant désigne un autre geste : choisis-en un autre."
            )
        case "geste_d_un_autre_compte":
            raise Probleme(403, "geste_d_un_autre_compte", "Ce geste a été envoyé par une autre personne.")
        case "session_introuvable":
            raise NOT_FOUND
        case "aucun_foyer":
            # La personne a quitté le foyer depuis le contrôle de sa session.
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case status:
            raise RuntimeError(f"Statut inattendu de la base : {status}.")
