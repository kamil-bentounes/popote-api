"""`GET /api/v1/me/today` : l'écran « Aujourd'hui » en une lecture (plan API « Aujourd'hui », P1).

Le moment (jour, repas, salutation, échéance) se décide ici, sur l'horloge de l'application, et se passe
à la base : elle ne dérive jamais le repas de sa propre heure. Une requête SQL : `public.aujourdhui_etat`
compose le reste.
"""

from typing import Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.moment import REPAS_BASE, moment_de
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.aujourdhui import Today
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["aujourdhui"])

LIT_L_ECRAN: Final[LiteralString] = "select public.aujourdhui_etat(%s, %s) as ecran"


@router.get(
    "/today",
    operation_id="get_today",
    summary="L'écran « Aujourd'hui » : le repas, la journée, la chose à faire, les mondes",
    description=(
        "Tout ce que l'écran « Aujourd'hui » lit, pour le jour et le repas de Paris : la ligne du repas, la "
        "journée et la série de la personne, la chose la plus pressée du foyer, les tuiles Semaine, Frigo, "
        "Budget et Cuisiner, et la disponibilité de Popote. Aucun texte rédigé. De l'autre membre, seul son "
        "prénom sort, et seulement s'il a mangé le plat que la personne a prévu. `valid_until` dit quand "
        "relire. `403 aucun_foyer` sans foyer."
    ),
    response_model=Today,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def lit_l_ecran_d_aujourdhui(request: Request, membre: PersonneDuFoyer) -> Response:
    moment = moment_de(request.app.state.horloge())
    curseur = membre.personne.curseur
    await curseur.execute(LIT_L_ECRAN, (moment.day, REPAS_BASE[moment.meal]))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if ligne["ecran"] is None:
        # Le profil a disparu entre sa lecture et celle de l'écran (un effacement en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    ecran = ligne["ecran"] | {
        "day": moment.day,
        "meal": moment.meal,
        "greeting": moment.greeting,
        "valid_until": moment.valid_until,
    }
    corps = Today.model_validate(ecran).model_dump(mode="json", by_alias=True)
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)
