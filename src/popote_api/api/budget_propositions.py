"""`/api/v1/budget/proposals` : les propositions de changement du budget posé.

Un changement qui touche aux virements (revenu, charge à deux, règle) est une proposition que l'autre accepte
ou refuse ; le dernier budget accepté vaut tant qu'elle est ouverte. Les fonctions SQL (0166) décident ; ce
module les traduit en HTTP.
"""

from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Response

from popote_api.api.budget_mise_en_place import PersonneDuBudget, _appelle, _refuse
from popote_api.errors import reponses_erreur
from popote_api.formats import Montant
from popote_api.schemas.budget_etat import ManqueDEcheance
from popote_api.schemas.budget_propositions import (
    ChangementPropose,
    Proposition,
    PropositionCourante,
    PropositionRepondue,
    ReponseDonnee,
    VirementPrevu,
)
from popote_api.security.idempotence import RouteIdempotente

router = APIRouter(prefix="/budget/proposals", tags=["budget"], route_class=RouteIdempotente)

LIT_LA_COURANTE: Final[LiteralString] = "select public.budget_proposition_courante() as resultat"
REPOND: Final[LiteralString] = "select public.budget_repond_a_une_proposition(%s::uuid, %s::text) as resultat"
RETIRE: Final[LiteralString] = "select public.budget_retire_une_proposition(%s::uuid) as resultat"
PREND_ACTE_DU_REFUS: Final[LiteralString] = "select public.budget_prend_acte_du_refus(%s::uuid) as resultat"


def _proposition(ligne: dict[str, Any]) -> Proposition:
    def virements(brut: list[dict[str, Any]]) -> list[VirementPrevu]:
        return [
            VirementPrevu(
                seat_id=v["seat_id"], amount=Montant(amount_cents=v["amount_cents"], currency="EUR")
            )
            for v in brut
        ]

    return Proposition(
        id=ligne["id"],
        kind=ligne["kind"],
        state=ligne["state"],
        author_seat_id=ligne["author_seat_id"],
        author_name=ligne["author_name"],
        i_am_author=ligne["i_am_author"],
        created_at=ligne["created_at"],
        answered_at=ligne["answered_at"],
        answer_seen_at=ligne["answer_seen_at"],
        changes=[ChangementPropose.model_validate(c) for c in ligne["changes"]],
        effective_month=ligne["effective_month"],
        current_transfers=virements(ligne["current_transfers"]),
        new_transfers=virements(ligne["new_transfers"]),
        new_shortfalls=[
            ManqueDEcheance(
                charge_id=m["charge_id"],
                label=m["label"],
                amount=Montant(amount_cents=m["amount_cents"], currency="EUR"),
            )
            for m in ligne["new_shortfalls"]
        ],
    )


@router.get(
    "/current",
    operation_id="get_budget_current_proposal",
    summary="La proposition de budget ouverte, et la dernière réponse",
    description=(
        "`proposal` : ce qui change, par qui, les virements d'aujourd'hui et ceux que la proposition "
        "donnerait à partir du premier virement pas encore préparé. `last_answered` : la dernière réponse, "
        "que l'auteur lit (« Léa a dit non »). Tout le foyer lit tout."
    ),
    response_model=PropositionCourante,
    responses=reponses_erreur(403),
)
async def lit_la_proposition_courante(personne: PersonneDuBudget) -> PropositionCourante:
    resultat = await _appelle(personne, LIT_LA_COURANTE)
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    return PropositionCourante(
        proposal=_proposition(resultat["proposal"]) if resultat["proposal"] else None,
        last_answered=_proposition(resultat["last_answered"]) if resultat["last_answered"] else None,
    )


@router.post(
    "/{proposition_id}/answers",
    operation_id="create_budget_proposal_answer",
    summary="Répondre à une proposition : accepter ou refuser",
    description=(
        "Seul l'autre répond (`403 auteur_ne_repond_pas`). `accept` : le plan devient le budget accepté, "
        "à partir du premier virement pas encore préparé ; la réponse vaut « D'accord » pour qui ne "
        "l'avait pas encore donné. `refuse` : le plan revient au dernier budget accepté. Rejouée avec "
        "la même réponse : `200` ; l'autre réponse après coup : `409 proposition_close`."
    ),
    status_code=201,
    response_model=PropositionRepondue,
    responses={
        200: {"model": PropositionRepondue, "description": "Déjà répondue ainsi."},
        **reponses_erreur(403, 404, 409),
    },
)
async def repond_a_une_proposition(
    proposition_id: UUID, corps: ReponseDonnee, response: Response, personne: PersonneDuBudget
) -> PropositionRepondue:
    resultat = await _appelle(personne, REPOND, (proposition_id, corps.answer))
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    if resultat.get("replayed"):
        response.status_code = 200
    return PropositionRepondue(state=resultat["state"])


@router.post(
    "/{proposition_id}/withdrawals",
    operation_id="create_budget_proposal_withdrawal",
    summary="Retirer sa proposition",
    description=(
        "Seul l'auteur retire (`403 seul_l_auteur_retire`) ; le plan revient au dernier budget accepté. "
        "Rejouée : `200`."
    ),
    status_code=201,
    response_model=PropositionRepondue,
    responses={
        200: {"model": PropositionRepondue, "description": "Déjà retirée."},
        **reponses_erreur(403, 404, 409),
    },
)
async def retire_une_proposition(
    proposition_id: UUID, response: Response, personne: PersonneDuBudget
) -> PropositionRepondue:
    resultat = await _appelle(personne, RETIRE, (proposition_id,))
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    if resultat.get("replayed"):
        response.status_code = 200
    return PropositionRepondue(state=resultat["state"])


@router.post(
    "/{proposition_id}/acknowledgements",
    operation_id="create_budget_proposal_acknowledgement",
    summary="Dire qu'on a lu le refus de sa proposition",
    description=(
        "L'auteur d'une proposition refusée la lit dans sa bulle (`proposal_refused`, « Léa a dit non ») "
        "jusqu'à ce geste. Seul l'auteur le fait (`403 seul_l_auteur_lit_le_refus`), sur une proposition "
        "refusée seulement (`409 proposition_pas_refusee`). Rejoué : `200`."
    ),
    status_code=201,
    response_model=PropositionRepondue,
    responses={
        200: {"model": PropositionRepondue, "description": "Déjà lu."},
        **reponses_erreur(403, 404, 409),
    },
)
async def lit_le_refus(
    proposition_id: UUID, response: Response, personne: PersonneDuBudget
) -> PropositionRepondue:
    resultat = await _appelle(personne, PREND_ACTE_DU_REFUS, (proposition_id,))
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    if resultat.get("replayed"):
        response.status_code = 200
    return PropositionRepondue(state=resultat["state"])
