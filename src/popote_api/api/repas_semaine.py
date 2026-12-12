"""Changer un repas de la semaine (plan « Semaine et Frigo », W12, S3 ; spec § 5.2).

« Un autre plat » : `public.plats_pour_un_repas` (0280) rend en une requête, à l'heure de la base, les plats
qu'on peut poser sur un repas d'un membre du foyer, avec la part que le serveur poserait. Le repas d'une
personne d'un autre foyer se lit comme celui d'une inconnue : `404`, sans rien révéler.
"""

from collections.abc import Mapping
from datetime import date
from typing import Annotated, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.moment import Repas
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.repas_semaine import MealChoices
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(tags=["semaine"])

READ_CHOICES: Final[LiteralString] = "select public.plats_pour_un_repas(%s, %s, %s) as result"
CHOICE_REFUSALS: Final[Mapping[str, Probleme]] = {
    "aucun_foyer": Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER),
    "introuvable": Probleme(404, "introuvable", "Cette personne n'est pas de ton foyer."),
    "cible_impossible": Probleme(
        422, "cible_impossible", "Ce repas ne se change plus : il est passé, ou au-delà de la semaine."
    ),
}


@router.get(
    "/meal-choices",
    operation_id="get_meal_choices",
    summary="Les plats qu'on peut poser sur un repas de la semaine",
    description=(
        "Un plat par entrée, s'il a une part libre et encore bonne ce jour-là : le frigo d'abord, avec le "
        "mot d'urgence ; une part du congélateur dit le jour où la sortir (`take_out_on`), ou qu'elle sera "
        "encore congelée sur un repas d'aujourd'hui (`still_frozen`). `portion_id` est la part que le "
        "serveur poserait. `person_id` (soi par défaut) : un membre du foyer ; une autre personne, `404`. "
        "Un repas passé ou au-delà d'aujourd'hui + 6 : `422 cible_impossible`."
    ),
    response_model=MealChoices,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 404, 412, 422),
    },
)
async def read_meal_choices(
    request: Request,
    member: PersonneDuFoyer,
    day: Annotated[date, Query(description="Le jour du repas (Paris).")],
    meal: Annotated[Repas, Query(description="Le repas.")],
    person_id: Annotated[
        UUID | None, Query(description="Le convive ; la personne connectée par défaut.")
    ] = None,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_CHOICES, (day, meal, person_id))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result = row["result"]
    if result["status"] != "ok":
        raise CHOICE_REFUSALS[result["status"]]
    body = MealChoices.model_validate(result).model_dump(mode="json", by_alias=True)
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)
