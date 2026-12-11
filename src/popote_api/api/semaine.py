"""`GET /api/v1/me/week` : l'écran « Semaine » en une lecture (plan « Semaine et Frigo », W7c, S1).

Une requête SQL : `public.semaine_etat` compose tout, à l'heure de la base, qu'elle rend dans `server_now`.
La route n'ajoute que `valid_until`, tiré de cette même heure (jamais de l'horloge de l'application : la base
et l'application diraient deux semaines différentes), et rend opaque le curseur des parts neuves.
"""

from base64 import urlsafe_b64encode
from datetime import datetime
from typing import Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.meal_schedule import next_change
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.semaine import Week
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
    week = row["week"]
    week |= {
        "valid_until": next_change(datetime.fromisoformat(week["server_now"])),
        "fresh": week["fresh"] | {"cursor": _opaque(week["fresh"]["cursor"])},
    }
    body = Week.model_validate(week).model_dump(mode="json", by_alias=True)
    # Sans l'heure, qui change à chaque lecture : la même semaine garde la même étiquette.
    content = {key: value for key, value in body.items() if key != "server_now"}
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(content).body)), body)


def _opaque(instant: str | None) -> str | None:
    """L'instant que la base a rendu, encodé tel quel : la base le relira et le bornera elle-même."""
    if instant is None:
        return None
    return urlsafe_b64encode(instant.encode()).decode().rstrip("=")
