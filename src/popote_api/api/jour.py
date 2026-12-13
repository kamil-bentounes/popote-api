"""`GET /api/v1/days/{day}` : le détail d'un jour, pour moi ou pour l'autre membre (plan « Semaine et Frigo »,
W10 ; spec § 6).

`public.jour_detail` range le jour à l'heure de la base et ne rend rien pour une personne hors du foyer.
"""

from datetime import date
from typing import Annotated, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import Probleme, reponses_erreur
from popote_api.schemas.jour import Day
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/days", tags=["semaine"])

READ_DAY: Final[LiteralString] = "select public.jour_detail(%s, %s) as day"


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
