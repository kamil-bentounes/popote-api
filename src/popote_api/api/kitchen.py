"""`GET /api/v1/cooking-sessions/{id}/kitchen` : l'écran d'un cuisinier (spec § 11.1, § 11.2, K11).

Une requête : `public.cuisiner_cuisine` dérive les cartes des étapes copiées à « C'est parti ! », à l'heure de
la base. L'écran la relit toutes les 3 s : `ETag` fort sur l'état sans l'heure du serveur, qui change à
chaque lecture, et `304`.
"""

from typing import Annotated, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.plans import NOT_FOUND
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.kitchen import Kitchen
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"])

KITCHEN: Final[LiteralString] = "select public.cuisiner_cuisine(%s, %s) as result"
FOREIGN_COOK: Final = Probleme(
    403,
    "geste_d_un_autre_compte",
    "Ce cuisinier n'est pas le tien ni un cuisinier sans compte que tu as ajouté.",
)


@router.get(
    "/{id}/kitchen",
    operation_id="get_cooking_kitchen",
    summary="La cuisine d'un cuisinier : sa carte, la suite, les autres, les minuteurs",
    description=(
        "Le cuisinier lu est celui de la personne, ou `cook_id`, un cuisinier sans compte qu'elle a "
        "ajouté (« On partage cet écran »). Sa carte en cours est sa première étape à faire dont tout ce "
        "qu'elle attend est fini ; sans elle, `waiting_for` dit ce qui manque. Le prénom d'un cuisinier sans "
        "compte n'est rendu qu'à qui l'a ajouté. Une personne du foyer hors de l'équipage lit la session "
        "sans carte. À relire toutes les 3 s avec `If-None-Match`. `403 geste_d_un_autre_compte` pour un "
        "autre `cook_id`, `404 session_introuvable` hors du foyer."
    ),
    response_model=Kitchen,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {
                "ETag": {
                    "description": "Empreinte du contenu, sans `server_now` (fort).",
                    "schema": {"type": "string"},
                }
            }
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 404, 412, 422),
    },
)
async def read_kitchen(
    request: Request,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    cook_id: Annotated[
        UUID | None, Query(description="Un cuisinier sans compte ajouté par la personne.")
    ] = None,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(KITCHEN, (session_id, cook_id))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result = row["result"]
    match result["status"]:
        case "ok":
            pass
        case "session_introuvable":
            raise NOT_FOUND
        case "geste_d_un_autre_compte":
            raise FOREIGN_COOK
        case "aucun_foyer":
            # La personne a quitté le foyer depuis le contrôle de sa session.
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case status:
            raise RuntimeError(f"Statut inattendu de la base : {status}.")
    body = Kitchen.model_validate(result["kitchen"] | {"server_now": result["server_now"]}).model_dump(
        mode="json"
    )
    state = {key: value for key, value in body.items() if key != "server_now"}
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(state).body)), body)
