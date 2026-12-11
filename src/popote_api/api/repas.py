"""`POST /api/v1/me/meal-entries` : noter un repas, ou ajouter à un repas (plan API « Aujourd'hui », P3, P4).

`public.note_un_repas` (0234 à 0236) décide tout et rend un statut. La route lit l'horloge une fois : le
moment courant dit à la base quel morceau d'« Aujourd'hui » rendre, et `server_now` le date. Un refus lève
`Probleme` avant que `RouteIdempotente` garde la réponse : il n'est donc jamais rejoué comme un succès.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final, LiteralString

from fastapi import APIRouter, Request, Response
from psycopg.types.json import Jsonb

from popote_api.domain.moment import REPAS_BASE, moment_de
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.repas import MealEntryNoted, MealPatch, NewMealEntry, ProblemeDuRepas
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["aujourdhui"], route_class=RouteIdempotente)

NOTE_UN_REPAS: Final[LiteralString] = "select public.note_un_repas(%s, %s, %s, %s, %s, %s, %s) as resultat"

# Le statut rendu par la base : le statut HTTP, le code, le texte. Un `409` porte l'état à jour (`today`).
REFUS: Final[Mapping[str, tuple[int, str, str]]] = {
    "aucun_foyer": (403, CODE_AUCUN_FOYER, AUCUN_FOYER),
    "donnees_invalides": (422, "donnees_invalides", "Certaines données ne sont pas valides."),
    "cible_impossible": (
        422,
        "cible_impossible",
        "Ce repas ne se note pas : il est à venir, ou trop ancien.",
    ),
    "aucun_plat_prevu": (422, "aucun_plat_prevu", "Aucun plat n'est prévu à ce repas."),
    "identifiant_deja_utilise": (409, "identifiant_deja_utilise", "Cet identifiant est déjà pris."),
    "repas_change": (409, "repas_change", "Le plat de ce repas a changé entre-temps."),
    "repas_deja_note": (409, "repas_deja_note", "Ce repas est déjà noté."),
    "part_plus_disponible": (409, "part_plus_disponible", "Il ne reste plus de part de ce plat."),
}


@router.post(
    "/meal-entries",
    operation_id="note_meal_entry",
    summary="Noter un repas, ou ajouter à un repas",
    description=(
        "« Mangé » est une ligne `planned_dish` ; un plat du stock, des aliments du foyer et des lignes "
        "libres s'y ajoutent, 20 lignes au plus et un plat au plus. Le repas visé est d'aujourd'hui ou des "
        "7 jours passés ; `patch` est le morceau d'« Aujourd'hui » du repas courant. Les valeurs d'un "
        "aliment sont calculées par le serveur. Le même `id` renvoyé ne note rien de plus (`200`, "
        "`already_done`) ; le plat prévu déjà noté rend sa ligne `already_noted`, sans erreur. Un `409` "
        "porte l'état à jour dans `today`."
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
                "Le plat a changé (`repas_change`), le repas est déjà noté (`repas_deja_note`), plus de "
                "part (`part_plus_disponible`), identifiant pris (`identifiant_deja_utilise`), ou un envoi "
                "en cours (`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def note_un_repas(
    corps: NewMealEntry, request: Request, response: Response, membre: PersonneDuFoyer
) -> MealEntryNoted:
    instant: datetime = request.app.state.horloge()
    moment = moment_de(instant)
    curseur = membre.personne.curseur
    await curseur.execute(
        NOTE_UN_REPAS,
        (
            corps.id,
            corps.day,
            REPAS_BASE[corps.meal],
            moment.day,
            REPAS_BASE[moment.meal],
            corps.habit_id,
            Jsonb([item.model_dump(mode="json") for item in corps.items]),
        ),
    )
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    server_now = instant.astimezone(UTC)
    if resultat["status"] != "ok":
        raise _refus(resultat, server_now)
    noted = MealEntryNoted.model_validate(
        {
            "entry": resultat["entry"],
            "lines": resultat["lines"],
            "patch": resultat["today"] | {"server_now": server_now, "outcome": resultat["outcome"]},
        }
    )
    if resultat["replay"] or noted.entry is None:
        response.status_code = 200
    else:
        response.headers["Location"] = f"/api/v1/me/meal-entries/{noted.entry.id}"
    return noted


def _refus(resultat: Mapping[str, Any], server_now: datetime) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    http, code, detail = REFUS[statut]
    if http != 409:
        return Probleme(http, code, detail)
    today = MealPatch.model_validate(resultat["today"] | {"server_now": server_now})
    return Probleme(http, code, detail, extensions={"today": today.model_dump(mode="json", by_alias=True)})
