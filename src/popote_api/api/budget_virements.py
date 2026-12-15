"""Les gestes sur un virement : « C'est fait », « Pas encore fait », « Lui rappeler ».

Chaque route est un appel de fonction SQL (0178) qui rend un statut ; ce module le traduit en HTTP. La
réponse rend le virement tel que `GET /me/budget` le lit : l'écran se met à jour sans relire l'état.
"""

from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Response

from popote_api.api.budget_mise_en_place import PersonneDuBudget, _appelle, _refuse
from popote_api.errors import reponses_erreur
from popote_api.schemas.budget_etat import Virement
from popote_api.schemas.budget_virements import RappelPose, VersionDuVirement, VirementRange
from popote_api.security.idempotence import RouteIdempotente

router = APIRouter(prefix="/budget/transfers", tags=["budget"], route_class=RouteIdempotente)

ANNONCE: Final[LiteralString] = "select public.budget_annonce_le_virement(%s::uuid, %s::int) as resultat"
RETIRE: Final[LiteralString] = "select public.budget_retire_l_annonce(%s::uuid, %s::int) as resultat"
RAPPELLE: Final[LiteralString] = "select public.budget_rappelle_le_virement(%s::uuid) as resultat"


def _range(resultat: dict[str, Any], response: Response) -> VirementRange:
    if resultat["outcome"] == "already_done":
        response.status_code = 200
    return VirementRange(
        outcome=resultat["outcome"],
        transfer=Virement.model_validate(resultat["transfer"]) if resultat["transfer"] else None,
    )


@router.post(
    "/{virement_id}/declarations",
    operation_id="create_budget_transfer_declaration",
    summary="Dire « C'est fait »",
    description=(
        "Seule la personne de la place annonce son virement "
        "(`404 virement_introuvable` pour celui de l'autre). "
        "Reçu en partie, il annonce ce qui manque. "
        "Refusée tant que sa part n'est pas acceptée (`409 part_a_confirmer`), "
        "si le virement est reçu en entier (`409 virement_recu`) "
        "ou si `transfer_version` n'est plus la sienne (`409 virement_perime`). "
        "Rejouée : `200`, `outcome: already_done`, rien de plus n'est écrit."
    ),
    status_code=201,
    response_model=VirementRange,
    responses={
        200: {"model": VirementRange, "description": "Déjà annoncé."},
        **reponses_erreur(403, 404, 409),
    },
)
async def annonce_un_virement(
    virement_id: UUID, corps: VersionDuVirement, response: Response, personne: PersonneDuBudget
) -> VirementRange:
    resultat = await _appelle(personne, ANNONCE, (virement_id, corps.transfer_version))
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    return _range(resultat, response)


@router.post(
    "/{virement_id}/retractions",
    operation_id="create_budget_transfer_retraction",
    summary="Dire « Pas encore fait »",
    description=(
        "Revient en arrière tant que le virement n'est pas reçu en entier : `409 virement_recu` sinon. "
        "Mêmes refus que « C'est fait » ; "
        "rejouée sur un virement qui n'est pas annoncé : `200`, `outcome: already_done`."
    ),
    status_code=201,
    response_model=VirementRange,
    responses={
        200: {"model": VirementRange, "description": "Déjà retiré."},
        **reponses_erreur(403, 404, 409),
    },
)
async def retire_l_annonce(
    virement_id: UUID, corps: VersionDuVirement, response: Response, personne: PersonneDuBudget
) -> VirementRange:
    resultat = await _appelle(personne, RETIRE, (virement_id, corps.transfer_version))
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    return _range(resultat, response)


@router.post(
    "/{virement_id}/reminders",
    operation_id="create_budget_transfer_reminder",
    summary="Lui rappeler son virement",
    description=(
        "Seulement le virement de l'autre (`403 rappel_de_soi`), une fois par jour de Paris et par virement "
        "(`429 rappel_deja_envoye`, `Retry-After` jusqu'à minuit), sans montant. "
        "`422 autre_absent` si l'autre "
        "n'a pas rejoint le foyer ; `409 part_a_confirmer` tant qu'il n'a pas dit « D'accord » ; "
        "`409 virement_recu` s'il est reçu, `409 virement_deja_annonce` s'il est annoncé."
    ),
    status_code=201,
    response_model=RappelPose,
    responses=reponses_erreur(403, 404, 409, 422, 429),
)
async def rappelle_un_virement(virement_id: UUID, personne: PersonneDuBudget) -> RappelPose:
    resultat = await _appelle(personne, RAPPELLE, (virement_id,))
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    return RappelPose(reminded_on=resultat["reminded_on"])
