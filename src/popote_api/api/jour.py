"""Le détail d'un jour, pour moi ou pour l'autre membre (`GET /api/v1/days/{day}`, W10), et ses lignes à
changer ou à retirer (`/api/v1/meal-lines`, W14) ; plan « Semaine et Frigo », spec § 6.

`public.jour_detail` range le jour à l'heure de la base et ne rend rien pour une personne hors du foyer.
`public.change_une_ligne`, `public.donne_les_valeurs` et `public.retire_une_ligne` décident sous leurs
verrous, pour une ligne du foyer, et rendent un statut ; comme l'annulation d'une saisie, la route lit
l'horloge une fois pour le morceau d'« Aujourd'hui » qu'elles rendent, et lève un refus avant que
`RouteIdempotente` garde la réponse.
"""

from datetime import UTC, date, datetime
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.repas import REFUS_D_ANNULATION
from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_contenu,
    etag_de_version,
    exige_une_version,
    repond_ou_304,
)
from popote_api.domain.moment import REPAS_BASE, moment_de
from popote_api.errors import (
    AUCUN_FOYER,
    CODE_AUCUN_FOYER,
    ProblemDetails,
    Probleme,
    Refus,
    refus_de_la_base,
    reponses_erreur,
)
from popote_api.schemas.jour import (
    Day,
    LineChange,
    LineChanged,
    LineRemoval,
    LineRemoved,
    NotedLine,
    ProblemeDeLignePerimee,
)
from popote_api.schemas.repas import MealPatch, ProblemeDuRepas
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/days", tags=["semaine"])
lines_router = APIRouter(prefix="/meal-lines", tags=["semaine"], route_class=RouteIdempotente)

READ_DAY: Final[LiteralString] = "select public.jour_detail(%s, %s) as day"
CHANGE_LINE: Final[LiteralString] = (
    "select public.change_une_ligne(%s, %s::integer, %s::numeric, %s::text, %s, %s::text) as result"
)
GIVE_VALUES: Final[LiteralString] = (
    "select public.donne_les_valeurs(%s, %s::integer, %s::numeric, %s::numeric, %s, %s::text) as result"
)
REMOVE_LINE: Final[LiteralString] = "select public.retire_une_ligne(%s, %s::integer, %s, %s::text) as result"

# Le statut rendu par la base : le statut HTTP, le code, le texte. Un `409` porte l'état à jour (`today`).
LINE_REFUSALS: Final[Refus] = {
    "aucun_foyer": (403, CODE_AUCUN_FOYER, AUCUN_FOYER),
    "introuvable": (404, "introuvable", "Cette ligne est introuvable."),
    "cible_impossible": (422, "cible_impossible", "Ce jour a plus de 7 jours : il ne se change plus."),
    "ligne_non_modifiable": (
        409,
        "ligne_non_modifiable",
        "Cette ligne ne se change pas : une part, une ligne sans quantité, ou notée par l'ancienne appli.",
    ),
}
CHANGE_REFUSALS: Final[Refus] = {
    **LINE_REFUSALS,
    "donnees_invalides": (
        422,
        "donnees_invalides",
        "Cette quantité ne va pas à la ligne : en grammes ou dans son unité, 5 kg au plus.",
    ),
}
VALUES_REFUSALS: Final[Refus] = {
    **LINE_REFUSALS,
    "ligne_non_modifiable": (
        409,
        "ligne_non_modifiable",
        "Cette ligne ne se change pas : une part, ou notée par l'ancienne appli.",
    ),
    "valeurs_connues": (
        409,
        "valeurs_connues",
        "Les valeurs de cet aliment sont connues : elles suivent sa quantité.",
    ),
    "donnees_invalides": (
        422,
        "donnees_invalides",
        "Ces valeurs ne vont pas : 0 à 5000 kcal entières, 0 à 500 g de protéines au dixième.",
    ),
}
REMOVAL_REFUSALS: Final[Refus] = {
    **REFUS_D_ANNULATION,
    **LINE_REFUSALS,
    "saisie_perimee": (409, "saisie_perimee", "Cette ligne a changé entre-temps."),
}


@router.get(
    "/{day}",
    operation_id="get_day",
    summary="Le détail d'un jour : ses trois blocs, chaque ligne et les jauges",
    description=(
        "Le midi, le soir et le reste du jour, pour moi ou, avec `person_id`, pour l'autre membre du foyer : "
        "chaque ligne avec sa provenance, sa quantité, ses valeurs et la saisie qui l'a notée ; les jauges "
        "contre l'objectif valable ce jour-là (aucune pour un jour à venir). Tout jour se lit ; il se change "
        "jusqu'à 7 jours en arrière. Une personne d'un autre foyer ou inconnue : `404 introuvable`."
    ),
    response_model=Day,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 404, 412, 422),
    },
)
async def read_day(
    request: Request,
    member: PersonneDuFoyer,
    day: Annotated[date, Path(description="Le jour, à Paris.")],
    person_id: Annotated[UUID | None, Query(description="Un membre du foyer ; moi par défaut.")] = None,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_DAY, (person_id or member.personne.id, day))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if row["day"] is None:
        raise Probleme(404, "introuvable", "Cette personne n'est pas de ton foyer.")
    body = Day.model_validate(row["day"]).model_dump(mode="json")
    # Sans l'heure, qui change à chaque lecture : le même jour garde la même étiquette.
    content = {key: value for key, value in body.items() if key != "server_now"}
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(content).body)), body)


@lines_router.patch(
    "/{line_id}",
    operation_id="update_meal_line",
    summary="Changer la quantité d'une ligne notée, ou en donner les vraies valeurs",
    description=(
        "Une ligne d'une saisie, pour moi ou pour l'autre membre du foyer, jusqu'à 7 jours en arrière. "
        "`quantity` : en grammes, ou dans l'unité de la ligne aux grammes du jour où elle a été notée ; ses "
        "valeurs suivent ses grammes (corriger l'aliment depuis ne change pas le repas), et le stock la "
        "différence ; une part ou une ligne sans quantité : `409 ligne_non_modifiable`. `values` (« estimé » "
        "→ « Je les donne ») : les vraies kcal et protéines d'une ligne libre, qui n'est plus estimée ; un "
        "aliment connu : `409 valeurs_connues` ; une part : `409 ligne_non_modifiable`. L'un ou les autres. "
        '`If-Match: "v<line_version>"` ; version périmée : `412` avec la ligne à jour (`current`). Plus de 7 '
        "jours : `422 cible_impossible`. La réponse porte la ligne, les jauges du jour et le morceau "
        "d'« Aujourd'hui »."
    ),
    response_model=LineChanged,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        404: {
            "model": ProblemDetails,
            "description": "Une ligne inconnue ou d'un autre foyer (`introuvable`).",
        },
        409: {
            "model": ProblemeDuRepas,
            "description": "`ligne_non_modifiable`, `valeurs_connues`, ou un envoi en cours.",
        },
        412: {"model": ProblemeDeLignePerimee, "description": "La ligne a changé (`current`)."},
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def update_meal_line(
    line_id: UUID, body: LineChange, request: Request, response: Response, member: PersonneDuFoyer
) -> LineChanged:
    version = exige_une_version(request)
    params: tuple[object, ...]
    if body.values is not None:
        query, refusals = GIVE_VALUES, VALUES_REFUSALS
        params = (line_id, version, body.values.kcal, body.values.protein_g)
    else:
        assert body.quantity is not None  # noqa: S101  # `LineChange` porte l'une ou les autres
        query, refusals = CHANGE_LINE, CHANGE_REFUSALS
        params = (line_id, version, body.quantity.amount, body.quantity.unit)
    result, server_now = await _call(request, member, query, params)
    if result["status"] == "version_perimee":
        current = NotedLine.model_validate(result["line"])
        raise Probleme(
            412,
            "precondition_echouee",
            "Cette ligne a changé depuis que tu l'as lue : relis-la avant de réessayer.",
            headers={"ETag": etag_de_version(current.line_version)},
            extensions={"current": current.model_dump(mode="json")},
        )
    if result["status"] != "ok":
        raise refus_de_la_base(refusals, result, MealPatch, server_now)
    changed = LineChanged.model_validate(
        {
            "line": result["line"],
            "gauges": result["gauges"],
            "patch": result["today"] | {"server_now": server_now},
        }
    )
    response.headers["ETag"] = etag_de_version(changed.line.line_version)
    return changed


@lines_router.post(
    "/{line_id}/removals",
    operation_id="remove_meal_line",
    summary="Retirer une ligne notée",
    description=(
        "La seule ligne d'une saisie, ou la part mangée du repas, annule la saisie (`removed: entry`), comme "
        "`POST /me/meal-entries/{entry_id}/cancellations` : seule la dernière saisie du repas s'annule "
        "(`409 saisie_non_derniere`). Une autre ligne part seule (`removed: line`) ; une part mangée en plus "
        "revient au frigo à son état d'avant, avec ses repas prévus encore libres (`lost_meals` : les "
        "autres). Le stock rend ce que la ligne avait pris. Si la date de la "
        "part revenue est passée, `ask_discarded`. Plus de 7 jours : `422 cible_impossible`. Un `409` porte "
        "l'état à jour dans `today`."
    ),
    response_model=LineRemoved,
    responses={
        200: {"description": "La ligne, ou la saisie entière, est retirée."},
        404: {
            "model": ProblemDetails,
            "description": "Une ligne inconnue ou d'un autre foyer (`introuvable`).",
        },
        409: {
            "model": ProblemeDuRepas,
            "description": (
                "Une autre version (`saisie_perimee`), une saisie plus récente du repas à annuler d'abord "
                "(`saisie_non_derniere`), une part reprise entre-temps (`part_plus_disponible`), une ligne "
                "de l'ancienne appli (`ligne_non_modifiable`), ou un envoi en cours (`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def remove_meal_line(
    line_id: UUID, body: LineRemoval, request: Request, member: PersonneDuFoyer
) -> LineRemoved:
    result, server_now = await _call(request, member, REMOVE_LINE, (line_id, body.line_version))
    if result["status"] != "ok":
        raise refus_de_la_base(REMOVAL_REFUSALS, result, MealPatch, server_now)
    return LineRemoved.model_validate(
        {
            "removed": result["removed"],
            "restored_portion": result["restored_portion"],
            "ask_discarded": result["ask_discarded"],
            "lost_meals": result["lost_meals"],
            "patch": result["today"] | {"server_now": server_now},
        }
    )


async def _call(
    request: Request, member: PersonneDuFoyer, query: LiteralString, params: tuple[object, ...]
) -> tuple[dict[str, Any], datetime]:
    """Le résultat de la fonction, appelée au moment courant, et l'instant de la réponse."""
    instant: datetime = request.app.state.horloge()
    moment = moment_de(instant)
    cursor = member.personne.curseur
    await cursor.execute(query, (*params, moment.day, REPAS_BASE[moment.meal]))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    return result, instant.astimezone(UTC)
