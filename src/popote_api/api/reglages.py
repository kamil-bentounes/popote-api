"""`GET /api/v1/me/settings` (R1) : l'écran des réglages en une lecture.

La base assemble l'état (`public.etat_des_reglages`, 0307) ; la route lui donne la session de la requête, pour
que la carte des notifications sache dire « cet appareil », et calcule l'`ETag` des octets rendus. Ouverte à
une personne sans foyer : elle y lit ses notifications et son aide.
"""

from typing import Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import reponses_erreur
from popote_api.schemas.reglages import SettingsState
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/me/settings", tags=["moi"])

READ_SETTINGS_STATE: Final[LiteralString] = "select public.etat_des_reglages(%s) as etat"


@router.get(
    "",
    operation_id="get_my_settings",
    summary="L'écran des réglages",
    description=(
        "La personne, son foyer (membres, nom choisi, places libres), la ligne d'état des six cartes et "
        "leurs points. Sans foyer : `household` nul, et seules les cartes `notifications` et `help`. La "
        "carte `popote` reste nulle tant que la limite de Popote n'existe pas. Aucune heure dans le corps : "
        "l'`ETag` ne change qu'avec l'écran."
    ),
    response_model=SettingsState,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 412),
    },
)
async def read_my_settings(request: Request, person: PersonneDeLaSession) -> Response:
    await person.curseur.execute(READ_SETTINGS_STATE, (person.session,))
    row = await person.curseur.fetchone()
    assert row is not None  # noqa: S101  # un appel de fonction rend toujours une ligne
    body = SettingsState.model_validate(row["etat"]).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)
