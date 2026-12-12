"""Le placement des parts (plan « Semaine et Frigo », W11, S2) : les repas qu'une personne remplit.

Le réglage est à la personne connectée, et à elle seule : la lecture passe par la RLS de `meal_fill_setting`
(0271), l'écriture par `public.regle_mes_repas_a_remplir` (0277). `PUT` est idempotent par nature : il
n'exige pas d'`Idempotency-Key` (`tests/unit/test_posts_idempotents.py`).
"""

from typing import Any, Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.placement import FillMeals, PlacementSettings, PlacementSettingsChoice
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["placement"], route_class=RouteIdempotente)

READ_SETTINGS: Final[LiteralString] = (
    "select lunch, dinner from public.meal_fill_setting where person_id = auth.uid()"
)
WRITE_SETTINGS: Final[LiteralString] = "select public.regle_mes_repas_a_remplir(%s, %s) as result"
ETAG_200: Final[dict[int | str, dict[str, Any]]] = {
    200: {"headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}},
    304: REPONSE_304,
}


@router.get(
    "/placement-settings",
    operation_id="get_placement_settings",
    summary="Les repas que je remplis : mes midis, mes soirs",
    description=(
        "Le réglage de la personne connectée, et d'elle seule. `fill_meals` est nul tant qu'elle n'a pas "
        "répondu à « Je remplis quels repas ? » : le placement remplit alors ses soirs, sans rien écrire. "
        "`403 aucun_foyer` sans foyer."
    ),
    response_model=PlacementSettings,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**ETAG_200, **reponses_erreur(400, 403, 412)},
)
async def read_placement_settings(request: Request, member: PersonneDuFoyer) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_SETTINGS)
    row = await cursor.fetchone()
    fill_meals = None if row is None else FillMeals(lunch=row["lunch"], dinner=row["dinner"])
    body = PlacementSettings(fill_meals=fill_meals).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.put(
    "/placement-settings",
    operation_id="put_placement_settings",
    summary="Choisir les repas que je remplis",
    description=(
        "Écrit le réglage de la personne connectée (ni midi ni soir est un choix) et le rend. Le rejouer ne "
        "change rien. `403 aucun_foyer` sans foyer."
    ),
    response_model=PlacementSettings,
    responses=reponses_erreur(403, 422),
)
async def write_placement_settings(
    choice: PlacementSettingsChoice, member: PersonneDuFoyer
) -> PlacementSettings:
    cursor = member.personne.curseur
    await cursor.execute(WRITE_SETTINGS, (choice.fill_meals.lunch, choice.fill_meals.dinner))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result = row["result"]
    if result["status"] == "aucun_foyer":
        # Le profil a disparu entre sa lecture et l'écriture (un départ en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    return PlacementSettings(fill_meals=FillMeals(lunch=result["lunch"], dinner=result["dinner"]))
