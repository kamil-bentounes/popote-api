"""`/api/v1/budget/leftovers` : le reste du mois, la question que le point validé pose aux deux (B10, D45) ;
`/api/v1/budget/settings/leftover-rule-proposals` : sa règle, proposée à l'autre (B11).

`public.budget_reste_courant` (0221 à 0223) rend le reste en cours du foyer avec les parts calculées par le
serveur, la règle du foyer et le changement de règle proposé ; `public.budget_propose_un_reste` (0222) juge
la version sous le verrou du foyer, `public.budget_propose_la_regle_du_reste` (0223) la règle de même. Les
routes traduisent leurs statuts en HTTP ; l'autre répond par `/budget/proposals/{id}/answers`.
"""

from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.budget_mise_en_place import REFUS, _appelle
from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_contenu,
    exige_une_version,
    repond_ou_304,
)
from popote_api.errors import Probleme, reponses_erreur
from popote_api.schemas.budget_reste import (
    ChangementDeRegle,
    ProblemeRestePerime,
    ReponseProposee,
    ResteCourant,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneConnectee, PersonneDeLaSession

router = APIRouter(prefix="/budget/leftovers", tags=["budget"], route_class=RouteIdempotente)
routeur_de_la_regle = APIRouter(prefix="/budget/settings", tags=["budget"], route_class=RouteIdempotente)

RESTE_COURANT: Final[LiteralString] = "select public.budget_reste_courant() as resultat"
PROPOSE: Final[LiteralString] = "select public.budget_propose_un_reste(%s, %s, %s, %s) as resultat"
PROPOSE_LA_REGLE: Final[LiteralString] = "select public.budget_propose_la_regle_du_reste(%s) as resultat"
REFUS_DU_RESTE: Final[dict[str, tuple[int, str, str]]] = {
    "aucun_foyer": REFUS["aucun_foyer"],
    "aucune_place": REFUS["aucune_place"],
    "reste_inconnu": (404, "reste_introuvable", "Ce reste n'existe pas."),
    "reste_decide": (409, "reste_decide", "Ce reste est déjà décidé : il ne se propose plus."),
    "proposition_en_cours": (
        409,
        "proposition_en_cours",
        "Une proposition sur le reste attend déjà sa réponse : elle se règle avant une autre.",
    ),
    "plan_non_pose": (409, "plan_non_pose", "Le budget est en pause : le reste attend qu'il reprenne."),
    "regle_inchangee": (409, "regle_inchangee", "C'est déjà la règle du foyer : il n'y a rien à proposer."),
    "reste_hors_bornes": (
        409,
        "reste_hors_bornes",
        "Ce reste dépasse ce qui se partage : il ne peut que rester au coussin.",
    ),
}


def _refus(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS_DU_RESTE:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    return Probleme(*REFUS_DU_RESTE[statut])


async def _lit(personne: PersonneConnectee) -> dict[str, Any]:
    """Le reste tel que le foyer le lit, en JSON."""
    resultat = await _appelle(personne, RESTE_COURANT)
    if resultat["status"] != "ok":
        raise _refus(resultat)
    corps: dict[str, Any] = ResteCourant.model_validate(resultat).model_dump(mode="json")
    return corps


@router.get(
    "/current",
    operation_id="get_current_budget_leftover",
    summary="Le reste du mois à décider",
    description=(
        "Le reste d'un mois bouclé naît quand son point est validé ; s'il donne au moins 1 € à l'un des "
        "deux, c'est une question aux deux, sinon il va au coussin sans question. Un autre point validé "
        "avant la réponse s'y ajoute. Les parts de chacun (à l'euro inférieur, selon la règle du dernier "
        "mois), l'écart qui irait au coussin, le virement que « Le déduire » viserait, et la règle du foyer. "
        "Une réponse acceptée reste lisible (`decided`) tant que l'argent attend sur le joint. `leftover` "
        "est nul sinon. Tout le foyer lit le même reste."
    ),
    response_model=ResteCourant,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 409, 412),
    },
)
async def lit_le_reste(request: Request, personne: PersonneDeLaSession) -> Response:
    corps = await _lit(personne)
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)


@router.post(
    "/{leftover_id}/proposals",
    operation_id="create_budget_leftover_proposal",
    summary="Proposer une réponse au reste",
    description=(
        "L'un ou l'autre propose « Le reprendre » (`take`), « Le garder en coussin » (`cushion`) ou « Le "
        "déduire » (`deduct`), et « Toujours pareil » (`always`). L'autre accepte ou refuse par "
        "`/budget/proposals/{id}/answers` ; l'auteur la retire par `…/withdrawals`. Acceptée : les parts "
        "sont mises de côté, ou le reste va au coussin, ou chaque part baisse le premier virement pas "
        "encore préparé au moment de l'accord ; l'écart d'arrondi va au coussin ; « Toujours pareil » "
        "devient la règle du foyer, appliquée seule au point suivant. L'auteur qui change d'avis remplace "
        "sa proposition. `409 proposition_en_cours` (une autre attend), `409 reste_decide`, `409 "
        "reste_hors_bornes` (`take` ou `deduct` au-delà d'un million d'euros). "
        '`If-Match: "v<version>"` ; version périmée : `412` avec le reste à jour. Rejouée : `200`.'
    ),
    status_code=201,
    response_model=ResteCourant,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"model": ResteCourant, "description": "La même proposition attendait déjà : rien n'a changé."},
        201: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        412: {"model": ProblemeRestePerime, "description": "Le reste a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def propose_un_reste(
    corps: ReponseProposee, request: Request, personne: PersonneDeLaSession, leftover_id: UUID
) -> Response:
    resultat = await _appelle(
        personne, PROPOSE, (leftover_id, corps.choice, corps.always, exige_une_version(request))
    )
    if resultat["status"] == "reste_perime":
        raise Probleme(
            412,
            "precondition_echouee",
            "Le reste a changé depuis que tu l'as lu : relis-le avant de réessayer.",
            extensions={"current": await _lit(personne)},
        )
    if resultat["status"] != "ok":
        raise _refus(resultat)
    return await _rend_la_proposition(personne, resultat)


async def _rend_la_proposition(personne: PersonneConnectee, resultat: dict[str, Any]) -> Response:
    reponse = JSONResponse(await _lit(personne), status_code=200 if resultat["replayed"] else 201)
    reponse.headers["ETag"] = etag_de_contenu(bytes(reponse.body))
    return reponse


@routeur_de_la_regle.post(
    "/leftover-rule-proposals",
    operation_id="create_budget_leftover_rule_proposal",
    summary="Proposer une règle pour le reste",
    description=(
        "« Le reste du mois » : `ask` (on demande à chaque fois), ou la réponse donnée seule au point "
        "suivant, `take`, `cushion` ou `deduct`. L'autre accepte ou refuse par "
        "`/budget/proposals/{id}/answers` ; acceptée, elle vaut dès le prochain point validé, sans toucher "
        "au reste déjà en question. L'auteur qui change d'avis remplace sa proposition. `409 "
        "regle_inchangee` (c'est déjà la règle), `409 proposition_en_cours` (une proposition sur le reste "
        "ou sur sa règle attend l'autre), `409 plan_non_pose`. Rend le reste à jour (`rule_proposal`). "
        "Rejouée : `200`."
    ),
    status_code=201,
    response_model=ResteCourant,
    responses={
        200: {"model": ResteCourant, "description": "La même règle attendait déjà : rien n'a changé."},
        201: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        **reponses_erreur(400, 403, 409, 422),
    },
)
async def propose_la_regle_du_reste(corps: ChangementDeRegle, personne: PersonneDeLaSession) -> Response:
    resultat = await _appelle(personne, PROPOSE_LA_REGLE, (corps.rule,))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    return await _rend_la_proposition(personne, resultat)
