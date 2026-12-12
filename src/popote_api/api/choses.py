"""`/api/v1/me/chore-resolutions` : régler la chose à faire, annuler un « Jeté » (plan « Aujourd'hui », P2).

`public.regle_une_chose` et `public.annule_un_jete` (0239) décident sous verrou et rendent un statut. La
route lit l'horloge une fois : le moment courant dit à la base quel morceau d'« Aujourd'hui » rendre, et
`server_now` le date. Les 30 s de l'annulation se comptent à l'horloge de la base, jamais à celle du client.
"""

from datetime import UTC, datetime
from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request

from popote_api.domain.moment import REPAS_BASE, moment_de
from popote_api.errors import (
    AUCUN_FOYER,
    CODE_AUCUN_FOYER,
    ProblemDetails,
    Refus,
    refus_de_la_base,
    reponses_erreur,
)
from popote_api.schemas.choses import (
    ChorePatch,
    ChoreResolution,
    ChoreResolved,
    DiscardCancelled,
    ProblemeDesChoses,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["aujourdhui"], route_class=RouteIdempotente)

REGLE_UNE_CHOSE: Final[LiteralString] = "select public.regle_une_chose(%s, %s, %s, %s) as resultat"
ANNULE_UN_JETE: Final[LiteralString] = "select public.annule_un_jete(%s, %s, %s) as resultat"

REFUS: Final[Refus] = {"aucun_foyer": (403, CODE_AUCUN_FOYER, AUCUN_FOYER)}
REFUS_D_ANNULATION: Final[Refus] = {
    "aucun_foyer": REFUS["aucun_foyer"],
    "reglement_introuvable": (404, "reglement_introuvable", "Ce « Jeté » est introuvable."),
    "annulation_trop_tard": (409, "annulation_trop_tard", "Il est trop tard pour annuler ce « Jeté »."),
}


@router.post(
    "/chore-resolutions",
    operation_id="resolve_chore",
    summary="Régler la chose à faire",
    description=(
        "« Jeté » (`discard_thawed`) jette les parts décongelées et échues, et les repas prévus qui les "
        "attendaient n'en ont plus ; « Je les sors » (`take_out`) passe les parts du congélateur au frigo. "
        "Chaque part est relue par le serveur : celle qui n'est plus à régler (l'autre membre l'a fait), "
        "d'un autre foyer ou inconnue est ignorée, comptée dans `skipped`, sans erreur. Un « Jeté » rend "
        "`resolution_id` et `undo_until` pour l'annuler. `patch` est le morceau d'« Aujourd'hui » du repas "
        "courant."
    ),
    response_model=ChoreResolved,
    responses={
        200: {"description": "La chose est réglée, en tout, en partie, ou l'était déjà."},
        409: {"model": ProblemDetails, "description": "Un envoi en cours (`requete_en_cours`)."},
        **reponses_erreur(403, 422),
    },
)
async def regle_une_chose(corps: ChoreResolution, request: Request, membre: PersonneDuFoyer) -> ChoreResolved:
    instant: datetime = request.app.state.horloge()
    moment = moment_de(instant)
    curseur = membre.personne.curseur
    await curseur.execute(
        REGLE_UNE_CHOSE, (corps.kind, corps.portion_ids, moment.day, REPAS_BASE[moment.meal])
    )
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    server_now = instant.astimezone(UTC)
    if resultat["status"] != "ok":
        raise refus_de_la_base(REFUS, resultat, ChorePatch, server_now)
    return ChoreResolved.model_validate(
        {
            "resolved": resultat["resolved"],
            "skipped": resultat["skipped"],
            "resolution_id": resultat["resolution_id"],
            "undo_until": resultat["undo_until"],
            "patch": resultat["today"] | {"server_now": server_now, "outcome": resultat["outcome"]},
        }
    )


@router.post(
    "/chore-resolutions/{resolution_id}/cancellations",
    operation_id="cancel_chore_resolution",
    summary="Annuler un « Jeté »",
    description=(
        "Pendant 30 s après le « Jeté », à l'horloge du serveur : chaque part qu'il a jetée et qui l'est "
        "encore redevient décongelée, son échéance inchangée ; la chose revient donc en tête. Les repas "
        "prévus qui attendaient la part ne la retrouvent pas. Sans corps. La même annulation renvoyée, d'ici "
        "ou d'un autre appareil, rend `200` sans effet (`already_done`). Un « Jeté » inconnu ou d'un autre "
        "foyer rend le même `404`. Le `409` porte l'état à jour dans `today`."
    ),
    response_model=DiscardCancelled,
    responses={
        200: {"description": "Le « Jeté » est annulé, ou l'était déjà."},
        404: {"model": ProblemDetails, "description": "« Jeté » introuvable (`reglement_introuvable`)."},
        409: {
            "model": ProblemeDesChoses,
            "description": (
                "Plus de 30 s (`annulation_trop_tard`), ou un envoi en cours (`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def annule_un_jete(resolution_id: UUID, request: Request, membre: PersonneDuFoyer) -> DiscardCancelled:
    instant: datetime = request.app.state.horloge()
    moment = moment_de(instant)
    curseur = membre.personne.curseur
    await curseur.execute(ANNULE_UN_JETE, (resolution_id, moment.day, REPAS_BASE[moment.meal]))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    server_now = instant.astimezone(UTC)
    if resultat["status"] != "ok":
        raise refus_de_la_base(REFUS_D_ANNULATION, resultat, ChorePatch, server_now)
    return DiscardCancelled.model_validate(
        {
            "restored": resultat["restored"],
            "patch": resultat["today"] | {"server_now": server_now, "outcome": resultat["outcome"]},
        }
    )
