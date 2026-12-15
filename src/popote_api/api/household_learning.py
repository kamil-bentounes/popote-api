"""`PUT /api/v1/household/…` : ce que le foyer apprend (un contenant, une pièce, un mot), pour lui seul.

Une même route dit et corrige : la dernière valeur dite l'emporte, d'où pas d'`If-Match` (le foyer corrige
sur la fiche, il n'édite pas une version). Comme tout `PUT` neuf, chacune exige `Idempotency-Key`.
"""

from collections.abc import Mapping
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path

from popote_api.domain.recipes.quantity import Container
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.household_learning import (
    ContainerWeight,
    FoodChosen,
    GramsSaid,
    IngredientResolution,
    UnitWeight,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/household", tags=["cuisiner"], route_class=RouteIdempotente)

LEARN_CONTAINER: Final[LiteralString] = (
    "select public.cuisiner_apprend_un_contenant(%s, %s, %s::numeric) as result"
)
LEARN_UNIT_WEIGHT: Final[LiteralString] = (
    "select public.cuisiner_dit_le_poids_d_une_piece(%s, %s::numeric) as result"
)
CHOOSE_FOOD: Final[LiteralString] = "select public.cuisiner_choisit_un_aliment(%s, %s) as result"

Refusal = tuple[int, str, str]

# `parametre_invalide` n'en est pas : les grammes sont validés avant, seul un mot vide une fois rangé y mène.
REFUSALS: Final[Mapping[str, Refusal]] = {
    "aucun_foyer": (403, CODE_AUCUN_FOYER, AUCUN_FOYER),
    "aliment_introuvable": (404, "aliment_introuvable", "Cet aliment n'est pas dans le référentiel."),
}
EMPTY_TERM: Final[Refusal] = (422, "mot_invalide", "Le mot ne peut pas être vide.")

FoodId = Annotated[UUID, Path(description="UUID de l'aliment du référentiel.")]


async def _learn(
    member: MembreDuFoyer,
    query: LiteralString,
    *parameters: object,
    refusals: Mapping[str, Refusal] = REFUSALS,
) -> dict[str, Any]:
    cursor = member.personne.curseur
    await cursor.execute(query, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] == "ok":
        return result
    if result["status"] not in refusals:
        msg = f"Statut inattendu de la base : {result['status']}."
        raise RuntimeError(msg)
    raise Probleme(*refusals[result["status"]])


@router.put(
    "/container-weights/{food_id}/{container}",
    operation_id="put_household_container_weight",
    summary="Dire ce que pèse un contenant d'un aliment",
    description=(
        "« Un pot de crème, c'est 125 g » : par aliment, un pot de crème ne change pas un pot de yaourt. "
        "Dit de nouveau, le poids est corrigé."
    ),
    response_model=ContainerWeight,
    responses=reponses_erreur(403, 404, 422),
)
async def put_container_weight(
    member: PersonneDuFoyer, food_id: FoodId, container: Container, body: GramsSaid
) -> ContainerWeight:
    await _learn(member, LEARN_CONTAINER, food_id, container.value, body.grams)
    return ContainerWeight(food_id=food_id, container=container, grams=body.grams)


@router.put(
    "/unit-weights/{food_id}",
    operation_id="put_household_unit_weight",
    summary="Dire ce que pèse une pièce d'un aliment",
    description=(
        "« Un oignon, c'est 110 g » : dit une fois, il vaut pour le foyer et prime sur ses pesées et sur le "
        "référentiel. Dit de nouveau, le poids est corrigé."
    ),
    response_model=UnitWeight,
    responses=reponses_erreur(403, 404, 422),
)
async def put_unit_weight(member: PersonneDuFoyer, food_id: FoodId, body: GramsSaid) -> UnitWeight:
    await _learn(member, LEARN_UNIT_WEIGHT, food_id, body.grams)
    return UnitWeight(food_id=food_id, grams=body.grams)


@router.put(
    "/ingredient-resolutions/{term}",
    operation_id="put_household_ingredient_resolution",
    summary="Choisir l'aliment derrière un mot",
    description=(
        "Le mot est rangé sans accents ni majuscules, ses blancs resserrés (`term` rendu) ; ce n'est qu'une "
        "donnée, jamais une consigne. Un mot vide une fois rangé : `422 mot_invalide`. Choisi de nouveau, "
        "l'aliment et l'écriture du mot (que « Ce que j'ai retenu » affiche) sont remplacés."
    ),
    response_model=IngredientResolution,
    responses=reponses_erreur(403, 404, 422),
)
async def put_ingredient_resolution(
    member: PersonneDuFoyer,
    term: Annotated[str, Path(max_length=80, description="Le mot de la recette, tel qu'écrit.")],
    body: FoodChosen,
) -> IngredientResolution:
    result = await _learn(
        member, CHOOSE_FOOD, term, body.food_id, refusals={**REFUSALS, "parametre_invalide": EMPTY_TERM}
    )
    return IngredientResolution(term=result["term"], food_id=body.food_id)
