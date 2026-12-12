"""Le placement des parts (plan « Semaine et Frigo », W11, S2) : le réglage de chacun, la proposition.

Le réglage est à la personne connectée, et à elle seule : la lecture passe par la RLS de `meal_fill_setting`
(0271), l'écriture par `public.regle_mes_repas_a_remplir` (0277). `PUT` est idempotent par nature : il
n'exige pas d'`Idempotency-Key` (`tests/unit/test_posts_idempotents.py`).

La proposition n'écrit rien : `public.placement_etat` (0278) rend les faits du foyer à l'heure de la base,
et `domain.placement.place` les place.
"""

from datetime import date
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.curseur_des_neuves import opaque_fresh_cursor
from popote_api.domain.placement import MealToFill, Portion, place
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.placement import (
    DefaultMember,
    FillMeals,
    FreePortions,
    PlacementProposal,
    PlacementSettings,
    PlacementSettingsChoice,
    PortionsThatWontLast,
    ProposedAssignment,
    ProposedDish,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["placement"], route_class=RouteIdempotente)

READ_SETTINGS: Final[LiteralString] = (
    "select lunch, dinner from public.meal_fill_setting where person_id = auth.uid()"
)
WRITE_SETTINGS: Final[LiteralString] = "select public.regle_mes_repas_a_remplir(%s, %s) as result"
READ_FACTS: Final[LiteralString] = "select public.placement_etat(%s) as facts"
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


@router.get(
    "/placement-proposal",
    operation_id="get_placement_proposal",
    summary="Où placer les parts : la proposition, sans rien écrire",
    description=(
        "Les parts bonnes et libres du foyer, placées sur les repas vides de chaque membre, du prochain "
        "repas à aujourd'hui + 6 (Paris), selon les repas que chacun remplit (sans réglage, ses soirs : "
        "`defaults_for`). `needs_meals` tant que la personne connectée n'a pas réglé les siens. `dish_id` ne "
        "place que ce plat ; un plat inconnu n'a rien à placer. `403 aucun_foyer` sans foyer."
    ),
    response_model=PlacementProposal,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**ETAG_200, **reponses_erreur(400, 403, 412, 422)},
)
async def read_placement_proposal(
    request: Request,
    member: PersonneDuFoyer,
    dish_id: Annotated[UUID | None, Query(description="Ne placer que les parts de ce plat.")] = None,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_FACTS, (dish_id,))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if row["facts"] is None:
        # Le profil a disparu entre sa lecture et celle des faits (un départ en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    body = propose(row["facts"]).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


def propose(facts: dict[str, Any]) -> PlacementProposal:
    """La proposition tirée des faits de `private.donnees_de_placement`, tels que la base les rend."""
    people = facts["people"]
    horizon_end = date.fromisoformat(facts["horizon_end"])
    cursor = opaque_fresh_cursor(facts["cursor"])
    defaults_for = [
        DefaultMember(person_id=person["person_id"], first_name=person["first_name"])
        for person in people
        if not person["has_setting"] and person["person_id"] != facts["me"]
    ]
    if not any(person["person_id"] == facts["me"] and person["has_setting"] for person in people):
        return PlacementProposal(
            state="needs_meals",
            defaults_for=defaults_for,
            assignments=[],
            left_free=[],
            wont_last=[],
            horizon=horizon_end,
            fresh_cursor=cursor,
        )
    dishes = {
        UUID(portion["dish_id"]): ProposedDish(
            dish_id=portion["dish_id"], short_name=portion["dish_short_name"]
        )
        for portion in facts["portions"]
    }
    placement = place(
        [_portion(portion) for portion in facts["portions"]],
        [_meal(meal) for meal in facts["meals"]],
        today=date.fromisoformat(facts["today"]),
        person_rank={UUID(person["person_id"]): person["rank"] for person in people},
        horizon_end=horizon_end,
    )
    return PlacementProposal(
        state="ready" if placement.assignments else "nothing_to_place",
        defaults_for=defaults_for,
        assignments=[
            ProposedAssignment(
                day=a.meal.day,
                meal=a.meal.meal,
                person_id=a.meal.person_id,
                slot_version=a.meal.slot_version,
                portion_id=a.portion.portion_id,
                portion_version=a.portion.version,
                dish=dishes[a.portion.dish_id],
                portion_state=a.portion.state,
                kind=a.kind,
                for_person_id=a.portion.for_person_id,
            )
            for a in placement.assignments
        ],
        left_free=[
            FreePortions(dish=dishes[dish], state=state, count=count)
            for dish, state, count in placement.left_free
        ],
        wont_last=[
            PortionsThatWontLast(dish=dishes[dish], count=count, due_on=due_on, freezable=freezable)
            for dish, count, due_on, freezable in placement.wont_last
        ],
        horizon=horizon_end,
        fresh_cursor=cursor,
    )


def _portion(fact: dict[str, Any]) -> Portion:
    return Portion(
        portion_id=UUID(fact["portion_id"]),
        version=fact["version"],
        dish_id=UUID(fact["dish_id"]),
        dish_name=fact["dish_name"],
        state=fact["state"],
        due_on=date.fromisoformat(fact["due_on"]),
        for_person_id=None if fact["for_person_id"] is None else UUID(fact["for_person_id"]),
        age_on=date.fromisoformat(fact["age_on"]),
        freezable=fact["freezable"],
    )


def _meal(fact: dict[str, Any]) -> MealToFill:
    return MealToFill(
        day=date.fromisoformat(fact["day"]),
        meal=fact["meal"],
        person_id=UUID(fact["person_id"]),
        slot_version=fact["slot_version"],
    )
