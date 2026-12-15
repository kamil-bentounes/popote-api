"""`/api/v1/threads/{id}/blocks/{block_id}/…` : valider, abandonner ou corriger un bloc de l'assistant (plan
socle 0.5 IA, I13b2).

Le bloc est à la personne qui l'a reçu : un autre membre, un autre foyer, un fil échu ou un bloc inconnu le
voient introuvable (`404 bloc_introuvable`), jamais interdit. Aucun modèle n'est appelé : la validation écrit
par `public.ia_valide_le_bloc`, sous la session de la personne, et la correction recompose le récapitulatif
par le code (`ia/rapprochement.py`). La version que la personne a vue rend les deux idempotentes : la même
validation rejouée rend ce qui a été écrit, une version dépassée est refusée ; d'où un routeur sans
`RouteIdempotente`.

Un refus d'un bloc (`409`, `410`, `422 bloc_incomplet`) est rendu, pas levé : la transaction de la personne
est validée avec lui, et ce que la base a constaté reste (un bloc échu passe `expire`, un repas changé laisse
le bloc `a_recomposer`). Ce qui suit la réponse, la recomposition d'un bloc `a_recomposer` et la conclusion
d'une validation (`ia/conclusion.py`), tourne après elle, sous le délai de la route.
"""

import logging
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse
from psycopg import sql

from popote_api.api.budget_avances import lit_l_avance
from popote_api.domain.moment import REPAS_BASE, moment_de
from popote_api.errors import Probleme, reponse, reponses_erreur
from popote_api.ia import conclusion, recomposition
from popote_api.ia.blocs import DatabaseBlocks, MealRecap, RecapQuantity
from popote_api.ia.rapprochement import Correction, DatabaseFoodFinder, recompose
from popote_api.infra.db import Base, Curseur
from popote_api.schemas.assistant import (
    AdvanceRefusal,
    Block,
    BlockModification,
    BlockValidated,
    BlockValidation,
    ChargeRefusal,
    LineCorrection,
    ProblemeDesCharges,
    ProblemeDuBloc,
    block_from_row,
)
from popote_api.schemas.repas import MealEntryNoted
from popote_api.security.session import PersonneDuFoyer

from .threads import BLOCK_COLUMNS, session_facts, turn_context

router = APIRouter(prefix="/threads", tags=["assistant"])

_TENTH: Final = Decimal("0.1")
_REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    "bloc_version_perimee": (409, "Ce bloc a changé depuis : voici sa dernière version."),
    "bloc_deja_traite": (409, "Ce bloc a déjà été validé ou abandonné."),
    "bloc_expire": (410, "Ce bloc est échu à minuit : redemande à Popote."),
    "bloc_incomplet": (422, "Il manque une donnée à ce bloc : complète-le avant de valider."),
    "moment_change": (409, "Le repas a changé depuis : le récapitulatif se recompose."),
    "reglage_change": (409, "Ce réglage a changé depuis : le bloc se recompose."),
    "couleur_prise": (409, "Cette couleur vient d'être prise : choisis-en une autre."),
}
_REFUSALS_409: Final = "Le bloc a changé (`bloc_version_perimee`), est déjà traité (`bloc_deja_traite`)"
_CHARGE_REFUSALS: Final[Mapping[ChargeRefusal, str]] = {
    "charge_existe": "Ligne {line} : une charge de ce nom existe déjà, à un autre montant. Rien n'est posé.",
    "sans_place": "Ligne {line} : le budget n'a pas de place pour toi. Rien n'est posé.",
    "budget_deja_pose": "Le budget est déjà posé : ses charges se changent dans le Budget. Rien n'est posé.",
    "plan_non_modifiable": "Le budget est en pause. Rien n'est posé.",
    "sans_plan": "Le budget n'est pas encore commencé. Rien n'est posé.",
}
_ADVANCE_REFUSALS: Final[Mapping[AdvanceRefusal, str]] = {
    "deja_passee": "Ligne {line} : cette charge est passée sur le compte joint entre-temps. Rien n'est noté.",
    "deja_avancee": "Ligne {line} : cette charge a été avancée entre-temps. Rien n'est noté.",
    "budget_non_pose": "Le budget n'est plus posé. Rien n'est noté.",
    "date_invalide": "Ce jour n'est plus dans le mois en cours. Rien n'est noté.",
    "place_sans_personne": "L'autre place du budget n'a plus personne. Rien n'est noté.",
    "charge_invalide": "Une de ces charges a été retirée du budget entre-temps. Rien n'est noté.",
}
_BLOCK_OF_THE_PERSON: Final = sql.SQL(
    "select {columns} from public.ia_bloc b"
    " where b.id = %s and b.fil_id = %s and exists (select from public.ia_fil f where f.id = b.fil_id"
    "   and f.household_id = %s and f.expire_a > public.maintenant())"
).format(columns=BLOCK_COLUMNS)

logger = logging.getLogger(__name__)


def _block_not_found() -> Probleme:
    return Probleme(404, "bloc_introuvable", "Ce bloc n'existe pas ou n'est plus disponible.")


def _refused(request: Request, code: str, block: Block) -> JSONResponse:
    status, detail = _REFUSALS[code]
    return reponse(request, status, code, detail, extensions={"block": block.model_dump(mode="json")})


@router.post(
    "/{id}/blocks/{block_id}/validations",
    operation_id="validate_thread_block",
    summary="Valider, faire rembourser ou abandonner un bloc",
    description=(
        "Écrit ce que le bloc propose, à la version que la personne a vue (un récapitulatif : le repas, "
        "comme `POST /me/meal-entries`), ou l'abandonne sans rien écrire. L'assistant n'est pas appelé : la "
        "validation passe même quand il se repose ou qu'il est coupé. Sa réponse au fil (« Tout est noté. ») "
        "vient après, dans `GET /threads/{id}`. La même validation rejouée rend ce qui a été écrit. Le repas "
        "a changé depuis le récapitulatif : `409 moment_change`, avec le bloc et son `recompose_reason` ; le "
        "serveur le recompose aussitôt, à relire avant de valider de nouveau. Un bloc `reglage` applique le "
        "réglage (« C'est réglé. ») ; s'il a changé depuis le bloc (`409 reglage_change`), ou si la couleur "
        "vient d'être prise (`409 couleur_prise`), rien ne s'écrit et le bloc se recompose de même. Un bloc "
        "`charges` pose toutes ses lignes dans le Budget, ou aucune : le Budget en refuse une, `409 "
        "charges_refusees` dit pourquoi (`reason`) et laquelle (`line`), et le bloc reste à abandonner ou à "
        "redire. Un bloc `depense` ou `avance` note la dépense ou l'avance (`advance`) : `valider` la retire "
        "du prochain virement de qui a payé, `rembourser` la fait rendre par le joint (`422 "
        "action_hors_liste` pour un autre genre). Le Budget la refuse (passée ou avancée entre-temps, mois "
        "écoulé) : `409 avance_refusee`, avec `reason` et `line`, et rien n'est noté."
    ),
    response_model=BlockValidated,
    responses={
        404: {"model": ProblemeDuBloc, "description": "Bloc introuvable (`bloc_introuvable`)."},
        409: {
            "model": ProblemeDesCharges,
            "description": f"{_REFUSALS_409}, le repas ou le réglage a changé (`moment_change`, "
            "`reglage_change`), la couleur vient d'être prise (`couleur_prise`) ou le Budget refuse une "
            "charge, une dépense ou une avance (`charges_refusees`, `avance_refusee`, avec `reason` et "
            "`line`) : avec le bloc.",
        },
        410: {"model": ProblemeDuBloc, "description": "Le bloc est échu (`bloc_expire`), avec lui."},
        422: {
            "model": ProblemeDuBloc,
            "description": "Il manque une donnée au bloc (`bloc_incomplet`), avec lui ; `rembourser` hors "
            "d'une dépense ou d'une avance (`action_hors_liste`) ; ou corps invalide.",
        },
        **reponses_erreur(403),
    },
)
async def validate_block(
    request: Request,
    member: PersonneDuFoyer,
    tasks: BackgroundTasks,
    id: UUID,
    block_id: UUID,
    body: BlockValidation,
) -> BlockValidated | JSONResponse:
    instant = request.app.state.horloge()
    moment = moment_de(instant)
    cursor = member.personne.curseur
    await cursor.execute(
        "select public.ia_valide_le_bloc(%s, %s, %s, %s, %s, %s) as outcome",
        (id, block_id, body.version, body.action, moment.day, REPAS_BASE[moment.meal]),
    )
    found = await cursor.fetchone()
    outcome: Mapping[str, Any] = {} if found is None else found["outcome"]
    issue = outcome.get("issue", "bloc_introuvable")
    if issue == "bloc_introuvable":
        raise _block_not_found()
    row = outcome["bloc"]
    block = block_from_row(row)
    if issue == "a_recomposer":
        tasks.add_task(_recompose, request.app.state.base, member.foyer, member.personne.id, row)
        # Un récapitulatif dit toujours `moment_change` ; un réglage dit son motif.
        reason = block.recompose_reason if block.kind == "reglage" else None
        return _refused(request, reason or "moment_change", block)
    if issue in _REFUSALS:
        return _refused(request, issue, block)
    if issue == "action_hors_liste":
        raise Probleme(422, issue, "Seule une dépense ou une avance se fait rembourser.")
    if issue in {"charges_refusees", "avance_refusee"}:
        reason, line = outcome["motif"], outcome["ligne"]
        refusals = _CHARGE_REFUSALS if issue == "charges_refusees" else _ADVANCE_REFUSALS
        return reponse(
            request,
            409,
            issue,
            refusals[reason].format(line=line),
            extensions={"block": block.model_dump(mode="json"), "reason": reason, "line": line},
        )
    if outcome["conclusion"]:
        facts = await session_facts(member)
        tasks.add_task(
            conclusion.conclude,
            conclusion.Validated(
                base=request.app.state.base,
                assistant=request.app.state.assistant,
                household=member.foyer,
                person=member.personne.id,
                thread=id,
                block=block_id,
                decision=body.action,
                # Une conclusion n'a pas de tour : l'identifiant du bloc en tient lieu dans le contexte.
                context=lambda token: turn_context(
                    request, member, facts, thread=id, turn=block_id, token=token, target=None
                ),
            ),
        )
    validated = issue == "valide"
    return BlockValidated(
        block=block,
        meal_entry=MealEntryNoted.from_result(row["resultat"], instant)
        if validated and block.kind == "recapitulatif"
        else None,
        advance=await lit_l_avance(cursor, UUID(row["resultat"]["avance"]["id"]))
        if validated and block.kind in {"depense", "avance"}
        else None,
    )


async def _recompose(base: Base, household: UUID, person: UUID, block: Mapping[str, Any]) -> None:
    """Après la réponse : une panne laisse le bloc `a_recomposer`, que la lecture du fil recomposera."""
    try:
        await recomposition.recompose_block(base, household=household, person=person, block=block)
    except Exception as error:
        logger.warning("La recomposition d'un bloc a échoué : %s", type(error).__name__)


@router.post(
    "/{id}/blocks/{block_id}/modifications",
    operation_id="modify_thread_block",
    summary="Corriger un récapitulatif",
    description=(
        "Corrige les lignes que la personne a vues (une quantité, des valeurs, ou `remove`), ou donne le "
        "repas que le bloc demande (`meal`, du jour du bloc). Le serveur recompose le récapitulatif sans "
        "modèle, le plat prévu relu du planning, et rend sa version suivante. Une ligne qui n'est pas dans "
        "le bloc, ou un bloc qui n'est pas un récapitulatif : `422 action_hors_liste` ; plus aucune ligne : "
        "`422 bloc_vide` (abandonner le bloc pour ne rien noter). Une modification qui ne change rien (ni "
        "repas, ni ligne, ou une ligne sans rien à changer) : `422 donnees_invalides`, la version reste."
    ),
    response_model=Block,
    responses={
        404: {"model": ProblemeDuBloc, "description": "Bloc introuvable (`bloc_introuvable`)."},
        409: {"model": ProblemeDuBloc, "description": f"{_REFUSALS_409} : avec le bloc."},
        410: {"model": ProblemeDuBloc, "description": "Le bloc est échu (`bloc_expire`), avec lui."},
        **reponses_erreur(403, 422),
    },
)
async def modify_block(
    request: Request, member: PersonneDuFoyer, id: UUID, block_id: UUID, body: BlockModification
) -> Block | JSONResponse:
    row = await _block_of_the_person(member.personne.curseur, member.foyer, id, block_id)
    if row is None:
        raise _block_not_found()
    block = block_from_row(row)
    refusal = _state_refusal(block, body.version)
    if refusal is not None:
        return _refused(request, refusal, block)
    if block.kind != "recapitulatif":
        raise Probleme(422, "action_hors_liste", "Ce bloc ne se corrige pas : le valider ou l'abandonner.")
    recap = MealRecap.model_validate(row["charge"])
    if not {line.id for line in body.lines} <= {line.id for line in recap.lines}:
        raise Probleme(422, "action_hors_liste", "Cette ligne n'est pas dans le récapitulatif.")
    removed = {line.id for line in body.lines if line.remove}
    lines = [line for line in recap.lines if line.id not in removed]
    if not lines:
        raise Probleme(422, "bloc_vide", "Il ne reste rien à noter : abandonner le bloc pour ne rien noter.")

    base: Base = request.app.state.base
    person = member.personne.id
    finder = DatabaseFoodFinder(base)
    target = None if block.recompose_reason == recomposition.MOMENT_CHANGED else recap.target
    if body.meal is not None:
        day = block.day if recap.target is None else recap.target.day
        target = await recomposition.planned_target(
            finder, person, day, body.meal, eater=recap.person_id or person
        )
    corrections = {line.id: _correction(line) for line in body.lines if not line.remove}
    recomposed = await recompose(
        finder,
        person,
        lines,
        target,
        corrections,
        everything=block.recompose_reason is not None or target != recap.target,
        person_id=recap.person_id,
    )
    modified = await DatabaseBlocks(base).modify(
        household=member.foyer,
        person=person,
        thread=id,
        block=block_id,
        version=body.version,
        content=recomposed,
    )
    if modified.block is None:
        raise _block_not_found()
    block = block_from_row(modified.block)
    if modified.issue != "modifie":
        return _refused(request, modified.issue, block)
    return block


async def _block_of_the_person(
    cursor: Curseur, household: UUID, thread: UUID, block: UUID
) -> dict[str, Any] | None:
    """Sous la RLS : le bloc d'un autre membre n'existe pas pour la personne."""
    await cursor.execute(_BLOCK_OF_THE_PERSON, (block, thread, household))
    return await cursor.fetchone()


def _state_refusal(block: Block, version: int) -> str | None:
    """Le refus qu'un bloc lu rend sans rien écrire ; la modification le vérifie de nouveau sous verrou."""
    if block.state == "expired":
        return "bloc_expire"
    if block.state != "pending":
        return "bloc_deja_traite"
    if block.version != version:
        return "bloc_version_perimee"
    return None


def _correction(line: LineCorrection) -> Correction:
    protein = None if line.protein_g is None else Decimal(str(line.protein_g)).quantize(_TENTH, ROUND_HALF_UP)
    quantity = (
        None if line.quantity is None else RecapQuantity(value=line.quantity.value, unit=line.quantity.unit)
    )
    return Correction(quantity=quantity, kcal=line.kcal, protein_g=protein)
