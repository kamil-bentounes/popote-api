"""Noter un repas, y ajouter, annuler une saisie (plan « Aujourd'hui », P3, P4) ; pour soi
(`/api/v1/me/meal-entries`) ou pour un membre du foyer (`/api/v1/members/{person_id}/meal-entries`, plan
« Semaine et Frigo », A-2).

`public.note_un_repas_pour` (0288, pour soi comme pour un membre) et `public.annule_une_saisie` décident tout
et rendent un statut. La part prévue qu'on ne mange pas prend le devenir donné (`part_fate`, D20), ou attend
sa réponse. Une personne d'un autre foyer se note comme une inconnue : `404`, sans rien révéler.
La route lit l'horloge une fois : le moment courant dit à la base quel morceau d'« Aujourd'hui » rendre, et
`server_now` le date. Un refus lève `Probleme` avant que `RouteIdempotente` garde la réponse : il n'est donc
jamais rejoué comme un succès.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response
from psycopg.types.json import Jsonb

from popote_api.domain.moment import REPAS_BASE, REPAS_SAISI_BASE, moment_de
from popote_api.errors import (
    AUCUN_FOYER,
    CODE_AUCUN_FOYER,
    ProblemDetails,
    Refus,
    refus_de_la_base,
    reponses_erreur,
)
from popote_api.schemas.plats import IneligiblePortion
from popote_api.schemas.repas import (
    EntryCancellation,
    MealEntryCancelled,
    MealEntryNoted,
    MealPatch,
    NewMealEntry,
    ProblemeDuRepas,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["aujourdhui"], route_class=RouteIdempotente)
routeur_des_membres = APIRouter(prefix="/members", tags=["aujourdhui"], route_class=RouteIdempotente)

NOTE_UN_REPAS_POUR: Final[LiteralString] = (
    "select public.note_un_repas_pour(%s, %s, %s, %s, %s, %s, %s, %s, %s) as resultat"
)
ANNULE_UNE_SAISIE: Final[LiteralString] = "select public.annule_une_saisie(%s, %s, %s, %s) as resultat"

# Le statut rendu par la base : le statut HTTP, le code, le texte. Un `409` porte l'état à jour (`today`).
REFUS: Final[Refus] = {
    "aucun_foyer": (403, CODE_AUCUN_FOYER, AUCUN_FOYER),
    "donnees_invalides": (422, "donnees_invalides", "Certaines données ne sont pas valides."),
    "cible_impossible": (
        422,
        "cible_impossible",
        "Ce repas ne se note pas : il est à venir, ou trop ancien.",
    ),
    "aucun_plat_prevu": (422, "aucun_plat_prevu", "Cette part n'est pas du foyer."),
    "identifiant_deja_utilise": (409, "identifiant_deja_utilise", "Cet identifiant est déjà pris."),
    "repas_change": (409, "repas_change", "Le plat de ce repas a changé entre-temps."),
    "repas_deja_note": (409, "repas_deja_note", "Ce repas est déjà noté."),
    "part_plus_disponible": (409, "part_plus_disponible", "Cette part n'est plus disponible."),
    "part_non_eligible": (409, "part_non_eligible", "Cette part ne se mange plus."),
    "parts_changees": (409, "parts_changees", "Une part a changé depuis la lecture."),
    "devenir_non_eligible": (
        409,
        "part_non_eligible",
        "La part prévue ne prend pas ce devenir : `parts` dit pourquoi.",
    ),
}
REFUS_POUR_UN_MEMBRE: Final[Refus] = {
    **REFUS,
    "introuvable": (404, "introuvable", "Cette personne n'est pas de ton foyer."),
}
REFUS_D_ANNULATION: Final[Refus] = {
    "aucun_foyer": REFUS["aucun_foyer"],
    "saisie_introuvable": (404, "saisie_introuvable", "Cette saisie est introuvable."),
    "cible_impossible": (422, "cible_impossible", "Cette saisie est trop ancienne pour être annulée."),
    "saisie_perimee": (409, "saisie_perimee", "Cette saisie a changé entre-temps."),
    "saisie_non_derniere": (
        409,
        "saisie_non_derniere",
        "Une saisie plus récente de ce repas s'annule d'abord.",
    ),
    "part_plus_disponible": (
        409,
        "part_plus_disponible",
        "Une part de cette saisie a été reprise : elle ne peut plus être rendue.",
    ),
}


@router.post(
    "/meal-entries",
    operation_id="note_meal_entry",
    summary="Noter un repas, ou ajouter à un repas",
    description=(
        "« Mangé » est une ligne `planned_dish` ; un plat du stock, des aliments du foyer et des lignes "
        "libres s'y ajoutent, 20 lignes au plus et un plat au plus. Le repas visé est d'aujourd'hui ou des "
        "7 jours passés ; `patch` est le morceau d'« Aujourd'hui » du repas courant. Les valeurs d'un "
        "aliment sont calculées par le serveur, et ce qu'il mange se retire de ses produits comptés au "
        "stock, du plus tôt périmé au plus tard (`pantry`). Le même `id` renvoyé ne note rien de plus "
        "(`200`, `already_done`) ; le plat prévu déjà noté rend sa ligne `already_noted`, sans erreur. "
        "La part prévue qu'on ne mange pas prend `part_fate` ; sans lui, elle attend sa réponse "
        "(`POST /parts/{portion_id}/fates`). Des lignes `chosen_portion` mangent des parts en plus : le "
        "repas prévu reste prévu, et les repas qui portaient ces parts les perdent (`lost_meals`, avec "
        "`replacement_offers`). Un `409` porte l'état à jour dans `today`."
    ),
    status_code=201,
    response_model=MealEntryNoted,
    responses={
        200: {
            "model": MealEntryNoted,
            "description": "Déjà noté : rien n'a changé (`outcome: already_done`).",
        },
        201: {
            "description": "La saisie est notée.",
            "headers": {
                "Location": {"description": "La ressource de la saisie.", "schema": {"type": "string"}},
            },
        },
        409: {
            "model": ProblemeDuRepas,
            "description": (
                "Le plat a changé ou n'est plus prévu (`repas_change`), le repas est déjà noté "
                "(`repas_deja_note`), plus de part (`part_plus_disponible` ; si un autre membre a pris la "
                "part prévue, `today.meal_row.other_ate_planned` le nomme), une part choisie a changé "
                "depuis la lecture "
                "(`parts_changees`), une part à jeter, des parts choisies qui ne se mangent pas (dont "
                "celles cuisinées après le jour du repas, `cooked_after`) ou la part prévue qui ne prend pas "
                "`part_fate` (`part_non_eligible`, avec `parts` pour ces deux derniers), identifiant pris "
                "(`identifiant_deja_utilise`), ou un envoi en cours "
                "(`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def note_un_repas(
    corps: NewMealEntry, request: Request, response: Response, membre: PersonneDuFoyer
) -> MealEntryNoted:
    return await _note(membre, corps, request, response, pour=None)


@routeur_des_membres.post(
    "/{person_id}/meal-entries",
    operation_id="note_member_meal_entry",
    summary="Noter un repas pour un membre du foyer",
    description=(
        "Le corps et les réponses de `POST /me/meal-entries`, pour le repas de `person_id`, un membre du "
        "foyer : la saisie est la sienne, notée par la personne connectée ; l'habitude reprise est celle de "
        "qui note. `patch` reste le morceau d'« Aujourd'hui » de qui note : aucune valeur de l'autre. Une "
        "personne d'un autre foyer ou inconnue : le même `404`."
    ),
    status_code=201,
    response_model=MealEntryNoted,
    responses={
        200: {
            "model": MealEntryNoted,
            "description": "Déjà noté : rien n'a changé (`outcome: already_done`).",
        },
        201: {
            "description": "La saisie est notée.",
            "headers": {
                "Location": {"description": "La ressource de la saisie.", "schema": {"type": "string"}},
            },
        },
        404: {"model": ProblemDetails, "description": "Personne introuvable (`introuvable`)."},
        409: {
            "model": ProblemeDuRepas,
            "description": (
                "Les `409` de `POST /me/meal-entries`, pour le repas du membre ; ou un envoi en cours "
                "(`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def note_un_repas_pour(
    person_id: UUID, corps: NewMealEntry, request: Request, response: Response, membre: PersonneDuFoyer
) -> MealEntryNoted:
    return await _note(membre, corps, request, response, pour=person_id)


async def _note(
    membre: MembreDuFoyer, corps: NewMealEntry, request: Request, response: Response, *, pour: UUID | None
) -> MealEntryNoted:
    """Note le repas de qui est connecté, ou du membre `pour` ; rend la saisie, ou lève le refus."""
    if pour is None:
        visee, refus, ressource = membre.personne.id, REFUS, "/api/v1/me/meal-entries"
    else:
        visee, refus, ressource = pour, REFUS_POUR_UN_MEMBRE, f"/api/v1/members/{pour}/meal-entries"
    instant: datetime = request.app.state.horloge()
    moment = moment_de(instant)
    curseur = membre.personne.curseur
    await curseur.execute(
        NOTE_UN_REPAS_POUR,
        (
            visee,
            corps.id,
            corps.day,
            REPAS_SAISI_BASE[corps.meal],
            moment.day,
            REPAS_BASE[moment.meal],
            corps.habit_id,
            Jsonb([item.model_dump(mode="json") for item in corps.items]),
            corps.part_fate,
        ),
    )
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    server_now = instant.astimezone(UTC)
    if resultat["status"] != "ok":
        raise refus_de_la_base(refus, resultat, MealPatch, server_now, _parts_refusees(resultat))
    noted = MealEntryNoted.from_result(resultat, server_now)
    if resultat["replay"] or noted.entry is None:
        response.status_code = 200
    else:
        response.headers["Location"] = f"{ressource}/{noted.entry.id}"
    return noted


def _parts_refusees(resultat: Mapping[str, Any]) -> dict[str, Any] | None:
    """Pourquoi des parts ne se mangent pas, ou la part prévue ne prend pas le devenir donné."""
    if "parts" not in resultat:
        return None
    parts = [IneligiblePortion.model_validate(part).model_dump(mode="json") for part in resultat["parts"]]
    return {"parts": parts}


@router.post(
    "/meal-entries/{entry_id}/cancellations",
    operation_id="cancel_meal_entry",
    summary="Annuler une saisie",
    description=(
        "Défait exactement ce que la saisie a écrit : ses lignes, et pour un repas, la part mangée et le "
        "plat prévu d'avant s'il est encore disponible (`restored_planned`), et ce que ses aliments ont pris "
        "au stock ; une part mangée en plus reprend ses repas prévus encore libres, les autres sont dans "
        "`lost_meals`. Seule la dernière saisie du repas s'annule. La même annulation renvoyée, d'ici ou "
        "d'un autre appareil, rend la même réponse, sans effet. Une saisie d'un membre du foyer s'annule "
        "aussi ; une saisie inconnue ou d'un autre foyer rend le même `404`. Un `409` porte l'état à jour "
        "dans `today`."
    ),
    response_model=MealEntryCancelled,
    responses={
        200: {"description": "La saisie est annulée, ou l'était déjà."},
        404: {"model": ProblemDetails, "description": "Saisie introuvable (`saisie_introuvable`)."},
        409: {
            "model": ProblemeDuRepas,
            "description": (
                "Une autre version (`saisie_perimee`), une saisie plus récente du repas à annuler d'abord "
                "(`saisie_non_derniere`), une part reprise ou changée entre-temps "
                "(`part_plus_disponible`), ou un envoi en cours (`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def annule_une_saisie(
    entry_id: UUID, corps: EntryCancellation, request: Request, membre: PersonneDuFoyer
) -> MealEntryCancelled:
    instant: datetime = request.app.state.horloge()
    moment = moment_de(instant)
    curseur = membre.personne.curseur
    await curseur.execute(
        ANNULE_UNE_SAISIE, (entry_id, corps.entry_version, moment.day, REPAS_BASE[moment.meal])
    )
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    server_now = instant.astimezone(UTC)
    if resultat["status"] != "ok":
        raise refus_de_la_base(REFUS_D_ANNULATION, resultat, MealPatch, server_now)
    return MealEntryCancelled.model_validate(
        {
            "entry": resultat["entry"],
            "restored_planned": resultat["restored_planned"],
            "lost_meals": resultat["lost_meals"],
            "patch": resultat["today"] | {"server_now": server_now},
        }
    )
