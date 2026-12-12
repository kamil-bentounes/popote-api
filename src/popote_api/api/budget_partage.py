"""`/api/v1/budget` : le partage du budget et sa validation.

Les fonctions SQL calculent les parts (une seule règle d'arrondi, celle de la base) et jugent la version du
brouillon ; ce module les traduit en HTTP.
"""

from typing import Annotated, Any, Final, LiteralString

from fastapi import APIRouter, Query, Request, Response

from popote_api.api.budget_mise_en_place import (
    PersonneDuBudget,
    _appelle,
    _montant,
    _refuse,
    _verifie_le_plan,
    suite_du_changement,
)
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.errors import reponses_erreur
from popote_api.schemas.budget_mise_en_place import ProblemePlanPerime
from popote_api.schemas.budget_partage import (
    BudgetPose,
    OptionsDePartage,
    PartageChoisi,
    PartageDit,
    PartDeLaRegle,
    ProblemeBudgetIncomplet,
    ProblemeDeValidation,
    RegleDePartage,
    ValidationDemandee,
)
from popote_api.security.idempotence import RouteIdempotenteSaufPut

router = APIRouter(prefix="/budget", tags=["budget"], route_class=RouteIdempotenteSaufPut)

LIT_LES_OPTIONS: Final[LiteralString] = "select public.budget_options_de_partage(%s::int) as resultat"
CHOISIT_LE_PARTAGE: Final[LiteralString] = (
    "select public.budget_choisit_le_partage(%s::int, %s::text, %s::int) as resultat"
)
VALIDE_LE_BUDGET: Final[LiteralString] = "select public.budget_valide_le_budget(%s::int) as resultat"


@router.get(
    "/share-options",
    operation_id="get_budget_share_options",
    summary="Les règles de partage, leurs parts et l'effort de chacun",
    description=(
        "Calculé par le serveur, à l'euro supérieur : le client n'affiche que des montants rendus pour les "
        "pourcentages demandés. `custom_bps` (0 à 10 000) est la part de la première place pour « Autre » ; "
        "la réponse le redit. « Selon les revenus » est `available: false` quand les deux revenus valent 0."
    ),
    response_model=OptionsDePartage,
    responses=reponses_erreur(400, 403, 422),
)
async def lit_les_options_de_partage(
    personne: PersonneDuBudget,
    custom_bps: Annotated[int | None, Query(ge=-2_147_483_648, le=2_147_483_647)] = None,
) -> OptionsDePartage:
    resultat = await _appelle(personne, LIT_LES_OPTIONS, (custom_bps,))
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    return OptionsDePartage(
        total=_montant(resultat["total_cents"]),
        custom_bps=resultat["custom_bps"],
        rules=[
            RegleDePartage(
                rule=regle["rule"],
                available=regle["available"],
                sum=_montant(regle["sum_cents"]) if regle["sum_cents"] is not None else None,
                parts=[
                    PartDeLaRegle(
                        seat_id=part["seat_id"],
                        slot=part["slot"],
                        share=_montant(part["share_cents"]),
                        effort_percent=part["effort_percent"],
                    )
                    for part in regle["parts"]
                ],
            )
            for regle in resultat["rules"]
        ],
    )


@router.put(
    "/share",
    operation_id="put_budget_share",
    summary="Choisir la règle de partage",
    description=(
        '`If-Match: "v<plan_version>"` ; version périmée : `409 plan_perime` avec le brouillon. Aucune règle '
        "n'est choisie d'avance : tant que la personne n'a rien choisi, la validation refuse "
        "(`regle_manquante`). Sur un budget posé, changer la règle ouvre une proposition. `income` n'est pas "
        "permise quand les deux revenus valent 0 (`422 regle_indisponible`). `custom` exige `custom_bps`."
    ),
    response_model=PartageChoisi,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "La nouvelle version du plan.", "schema": {"type": "string"}}}
        },
        409: {
            "model": ProblemePlanPerime,
            "description": "Plan périmé (`plan_perime`), en pause, ou une proposition attend.",
        },
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def choisit_le_partage(
    corps: PartageDit, request: Request, response: Response, personne: PersonneDuBudget
) -> PartageChoisi:
    version = exige_une_version(request)
    resultat = await _appelle(personne, CHOISIT_LE_PARTAGE, (version, corps.rule, corps.custom_bps))
    await _verifie_le_plan(personne, resultat)
    response.headers["ETag"] = etag_de_version(resultat["plan_version"])
    return PartageChoisi(
        share_rule=resultat["share_rule"],
        plan_version=resultat["plan_version"],
        **suite_du_changement(resultat),
    )


@router.post(
    "/plan-validations",
    operation_id="create_budget_plan_validation",
    summary="Poser le budget (« C'est tout bon »)",
    description=(
        "`plan_version` est celle du récapitulatif affiché : périmée, `409 plan_perime` avec le brouillon. "
        "Un budget incomplet n'est pas posé : `422 budget_incomplet`, avec `reasons` (`revenu_manquant`, "
        "`place_de_l_autre_manquante`, `aucune_charge_a_deux`, `regle_manquante`, `revenus_nuls`, "
        "`parts_manquantes`, `echeance_manquante` : une charge reprise de l'ancien budget attend son "
        "échéance). `201` la première fois, `200` si le budget est déjà posé à cette version ; "
        "une autre : `409 budget_deja_pose`. "
        "Un budget en pause se reprend quand un second membre rejoint le foyer (`409 plan_en_pause`)."
    ),
    status_code=201,
    response_model=BudgetPose,
    responses={
        200: {"model": BudgetPose, "description": "Déjà posé à cette version : rien ne change."},
        409: {
            "model": ProblemeDeValidation,
            "description": "Le plan est périmé (`plan_perime`, avec `draft`), déjà posé ou en pause.",
        },
        **reponses_erreur(403),
        422: {"model": ProblemeBudgetIncomplet, "description": "Le budget est incomplet : `reasons`."},
    },
)
async def valide_le_budget(
    corps: ValidationDemandee, response: Response, personne: PersonneDuBudget
) -> BudgetPose:
    resultat: dict[str, Any] = await _appelle(personne, VALIDE_LE_BUDGET, (corps.plan_version,))
    await _verifie_le_plan(personne, resultat)
    if resultat["replayed"]:
        response.status_code = 200
    return BudgetPose(
        state="posed",
        plan_version=resultat["plan_version"],
        tracking_from=resultat["tracking_from"],
        transfers_from=resultat["transfers_from"],
    )
