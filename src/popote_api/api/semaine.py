"""`GET /api/v1/me/week` : l'écran « Semaine » en une lecture (plan « Semaine et Frigo », W7c, S1).

Une requête SQL : `public.semaine_etat` compose tout, à l'heure de la base, qu'elle rend dans `server_now`.
La route n'ajoute que `valid_until`, tiré de cette même heure (jamais de l'horloge de l'application : la base
et l'application diraient deux semaines différentes), et rend opaque le curseur des parts neuves.
"""

from datetime import datetime
from typing import Any, Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.curseur_des_neuves import opaque_fresh_cursor
from popote_api.domain.meal_schedule import next_change
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.semaine import Week, WeekPatch
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["semaine"])

READ_WEEK: Final[LiteralString] = "select public.semaine_etat() as week"


@router.get(
    "/week",
    operation_id="get_week",
    summary="L'écran « Semaine » : les 14 jours du foyer, leurs cartes et la bulle",
    description=(
        "Les repas de chaque membre du foyer, de 7 jours avant à 6 jours après aujourd'hui (Paris), leurs "
        "cartes, mes jours marqués, la bulle (la première des six situations qui s'applique) et les parts "
        "neuves. Aucun texte rédigé. L'heure est celle du serveur (`server_now`) ; `valid_until` dit quand "
        "relire. `fresh.cursor` est opaque : il se rend tel quel au placement. `403 aucun_foyer` sans foyer."
    ),
    response_model=Week,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def read_week(request: Request, member: PersonneDuFoyer) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_WEEK)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if row["week"] is None:
        # Le profil a disparu entre sa lecture et celle de la semaine (un effacement en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    body = week_of(row["week"]).model_dump(mode="json", by_alias=True)
    # Sans l'heure, qui change à chaque lecture : la même semaine garde la même étiquette.
    content = {key: value for key, value in body.items() if key != "server_now"}
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(content).body)), body)


def week_of(state: dict[str, Any]) -> Week:
    """La semaine que `public.semaine_etat` a rendue, datée de son heure, le curseur rendu opaque."""
    return Week.model_validate(
        state
        | {
            "valid_until": next_change(datetime.fromisoformat(state["server_now"])),
            "fresh": state["fresh"] | {"cursor": opaque_fresh_cursor(state["fresh"]["cursor"])},
        }
    )


def week_patch_of(week: Week) -> WeekPatch:
    """Le morceau de la semaine qu'une écriture change : d'aujourd'hui à aujourd'hui + 6, la bulle."""
    return WeekPatch(
        today=week.today,
        server_now=week.server_now,
        valid_until=week.valid_until,
        people=week.people,
        days=[day for day in week.days if day.day >= week.today],
        bubble=week.bubble,
    )
