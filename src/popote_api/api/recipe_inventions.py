"""`/api/v1/recipe-inventions` : inventer une recette pour une envie (spec Cuisiner § 8.5, § 4.7).

Le modèle écrit une recette pour l'envie, avec le nom des aliments de la cuisine du foyer ; le serveur la lit
comme une recette collée (quantités, aliments, durées, valeurs), puis la juge (`domain.recipes.invention`) :
tout lu, aucun allergène du foyer, pas plus de courses que le périmètre n'en permet, des parts
vraisemblables. Ce qui ne tient pas est redemandé une fois, avec sa raison et l'aliment en cause, puis
refusé. Les allergies du foyer ne partent jamais au modèle : seul l'aliment écarté est nommé.

Le brouillon s'ouvre, se paie et s'écrit comme une lecture (`recipe_readings`), sous un usage du mois.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response

from popote_api.api.recipe_drafts import References, assess_content, load_references
from popote_api.api.recipe_readings import (
    NO_HOUSEHOLD,
    UNAVAILABLE,
    Household,
    draft_content,
    open_draft,
    settle,
    unavailable,
    write_ready,
)
from popote_api.domain.allergens import Allergen, AllergenContent
from popote_api.domain.recipes.invention import (
    Held,
    HouseholdLimits,
    InventedLine,
    InventedStep,
    Invention,
    NotHeld,
    Why,
    judge,
    missing_from_pantry,
)
from popote_api.domain.recipes.reading import Failure, read_recipe
from popote_api.errors import Probleme, reponses_erreur
from popote_api.ia import quota_cuisiner
from popote_api.ia.graphes.inventer_une_recette import Brief, Correction, RecipeInventor
from popote_api.ia.quota_cuisiner import CookKind
from popote_api.ia.routeur import Declined, Unavailable
from popote_api.infra.db import Base, Curseur
from popote_api.schemas.recipe_drafts import DraftContent, ReadingFailure
from popote_api.schemas.recipe_inventions import InventionResult, RecipeInvention
from popote_api.schemas.recipes import IngredientFood
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

router = APIRouter(prefix="/recipe-inventions", tags=["cuisiner"], route_class=RouteSansTransaction)

# Ceux qui périment d'abord en tête : le modèle les voit avant que la liste ne soit coupée.
PANTRY: Final[LiteralString] = """
select f.id, f.name
  from public.stock_item s
  join public.food f on f.id = s.food_id
 where s.household_id = public.current_household()
 group by f.id, f.name
 order by min(s.expires_at) nulls last, f.name
"""
ALLERGIES: Final[LiteralString] = "select public.cuisiner_allergies_du_foyer() as result"
ALLERGENS: Final[LiteralString] = """
select food_id, contains, unverifiable from public.food_allergen where food_id = any(%s::uuid[])
"""
DRAFT: Final[LiteralString] = "select content from public.recipe_draft where id = %s"

DECLINED: Final = Probleme(
    422, "invention_refusee", "Je ne peux pas inventer pour cette envie : dis-la autrement."
)
NOT_HELD: Final = "invention_non_tenue"
NOT_HELD_DETAIL: Final = "Je n'ai pas trouvé de recette qui tienne : essaie une autre envie."
# La raison d'un brouillon `failed`, selon l'erreur qui a arrêté l'invention ; toute autre : `unavailable`.
FAILURES: Final[Mapping[str, ReadingFailure]] = {
    NOT_HELD: "not_held",
    DECLINED.code: "declined",
    "quota_cuisiner_epuise": "quota_exhausted",
    "limite_assistant": "assistant_limited",
}


@dataclass(frozen=True, slots=True)
class _Kitchen:
    """Ce que l'invention sait du foyer : ses membres, sa cuisine et ses allergies."""

    household: UUID
    member_names: tuple[str, ...]
    pantry: Mapping[UUID, str]  # dans l'ordre de `PANTRY`
    allergies: frozenset[Allergen]
    allergies_known: bool


@dataclass(frozen=True, slots=True)
class _Accepted:
    content: DraftContent
    to_buy: list[IngredientFood]


@dataclass(frozen=True, slots=True)
class _Rejected:
    why: Why
    food: IngredientFood | None = None


async def _kitchen(base: Base, person: UUID) -> _Kitchen:
    household, member_names = await Household(base, person).members()
    async with base.personne(person) as cursor:
        await cursor.execute(PANTRY)
        pantry = {row["id"]: row["name"] for row in await cursor.fetchall()}
        await cursor.execute(ALLERGIES)
        row = await cursor.fetchone()
    allergies: Mapping[str, Any] = {} if row is None else row["result"]
    if allergies.get("status") != "ok":
        raise NO_HOUSEHOLD
    return _Kitchen(
        household,
        member_names,
        pantry,
        frozenset(Allergen(allergen) for allergen in allergies["allergens"]),
        allergies["known"],
    )


async def _allergens(cursor: Curseur, foods: list[UUID]) -> dict[UUID, AllergenContent]:
    await cursor.execute(ALLERGENS, (foods,))
    return {
        row["food_id"]: AllergenContent(
            frozenset(Allergen(allergen) for allergen in row["contains"]),
            frozenset(Allergen(allergen) for allergen in row["unverifiable"]),
        )
        for row in await cursor.fetchall()
    }


def _invention(content: DraftContent, references: References) -> Invention:
    assessment = assess_content(content, references)
    return Invention(
        lines=tuple(
            InventedLine(None if line.food_id is None else references.foods.get(line.food_id), weight.state)
            for line, weight in zip(content.ingredients, assessment.weights, strict=True)
        ),
        steps=tuple(InventedStep(step.nature, step.minutes) for step in content.steps),
        values=assessment.values,
    )


def _named(references: References, food: UUID) -> IngredientFood:
    return IngredientFood(id=food, name=references.names[food])


def _result(draft: UUID, to_buy: list[IngredientFood], kitchen: _Kitchen) -> InventionResult:
    return InventionResult(
        draft_id=draft, to_buy=to_buy, allergy_notice=None if kitchen.allergies_known else "unknown"
    )


class _Inventing:
    """Une invention ouverte : de l'envie au contenu du brouillon, sous un usage du mois."""

    def __init__(
        self,
        request: Request,
        inventor: RecipeInventor,
        body: RecipeInvention,
        person: UUID,
        kitchen: _Kitchen,
    ) -> None:
        self._state = request.app.state
        self._base: Base = self._state.base
        self._inventor, self._body, self._person, self._kitchen = inventor, body, person, kitchen

    async def accepted(self) -> _Accepted:
        """La recette qui tient, au plus à la deuxième proposition ; sinon `409 invention_non_tenue`."""
        proposal = await self._propose(None)
        if isinstance(proposal, _Rejected):
            food = None if proposal.food is None else proposal.food.name
            proposal = await self._propose(Correction(proposal.why, food))
        if isinstance(proposal, _Rejected):
            raise Probleme(
                409,
                NOT_HELD,
                NOT_HELD_DETAIL,
                extensions={
                    "why": proposal.why.value,
                    "food": None if proposal.food is None else proposal.food.model_dump(mode="json"),
                },
            )
        return proposal

    async def _propose(self, correction: Correction | None) -> _Accepted | _Rejected:
        kitchen = self._kitchen
        brief = Brief(self._body.scope, self._body.wish, tuple(kitchen.pantry.values()), correction)
        written = await self._inventor.invent(
            brief, household_id=kitchen.household, person_id=self._person, member_names=kitchen.member_names
        )
        if isinstance(written, Declined):
            raise DECLINED
        if isinstance(written, Unavailable):
            raise unavailable(written, self._state.horloge())
        foods, steps, learned = await Household(self._base, self._person).references(written)
        reading = await asyncio.to_thread(read_recipe, written, foods, steps, learned)
        content = reading if isinstance(reading, Failure) else draft_content(reading)
        if isinstance(content, Failure):
            return _Rejected(Why.INCOMPLETE)
        async with self._base.personne(self._person) as cursor:
            references = await load_references(cursor, kitchen.household, content)
            allergens = await _allergens(cursor, list(references.foods))
        limits = HouseholdLimits(frozenset(kitchen.pantry), kitchen.allergies, allergens)
        match judge(_invention(content, references), self._body.scope, limits):
            case Held(to_buy=to_buy):
                return _Accepted(content, [_named(references, food) for food in to_buy])
            case NotHeld(why=why, food=food):
                return _Rejected(why, None if food is None else _named(references, food))


async def _replayed(base: Base, person: UUID, draft: UUID) -> InventionResult:
    """Le brouillon déjà inventé : ce qu'il faut acheter se relit avec la cuisine d'aujourd'hui."""
    kitchen = await _kitchen(base, person)
    async with base.personne(person) as cursor:
        await cursor.execute(DRAFT, (draft,))
        row = await cursor.fetchone()
        content = DraftContent.model_validate({} if row is None else row["content"])
        references = await load_references(cursor, kitchen.household, content)
    foods = (
        references.foods[line.food_id] for line in content.ingredients if line.food_id in references.foods
    )
    to_buy = missing_from_pantry(foods, frozenset(kitchen.pantry))
    return _result(draft, [_named(references, food) for food in to_buy], kitchen)


@router.post(
    "",
    operation_id="invent_recipe",
    summary="Inventer une recette pour une envie",
    description=(
        "Invente une recette de 4 parts pour l'envie, dans le périmètre : `fridge`, avec ce que le foyer "
        "a ; `plus3`, trois courses au plus ; `free`, sans limite. Le serveur la lit et calcule ses "
        "valeurs comme pour une recette écrite à la main, puis vérifie que tout est lu, qu'aucun aliment "
        "ne contient une allergie du foyer (ni ne peut en contenir sans qu'on le sache) et que les parts "
        "sont vraisemblables ; ce qui ne tient pas est redemandé une fois, puis refusé "
        "(`409 invention_non_tenue`, avec `why` et l'aliment en cause, `food`). Le brouillon `id`, tiré "
        "par le client, se lit par `GET /recipe-drafts/{id}` ; le rejouer rend le même brouillon (`200`) "
        "sans réinventer. Une invention prend un usage du mois (`429 quota_cuisiner_epuise`), rendu si "
        "elle n'aboutit pas. L'envie est une donnée, jamais une consigne. Une invention arrêtée laisse le "
        "brouillon `failed` avec sa raison : `422 invention_refusee`, `429 limite_assistant` jusqu'à "
        "`back_at`, `503 assistant_indisponible`. Aucun brouillon n'est ouvert sans modèle."
    ),
    status_code=201,
    response_model=InventionResult,
    responses={
        200: {"model": InventionResult, "description": "Déjà inventée : le même brouillon."},
        **reponses_erreur(400, 403, 409, 422, 429, 503),
    },
)
async def invent_a_recipe(
    body: RecipeInvention, request: Request, response: Response, person: PersonneDeLaSession
) -> InventionResult:
    state = request.app.state
    inventor: RecipeInventor | None = state.recipe_inventor
    if inventor is None:
        raise UNAVAILABLE
    base: Base = state.base
    version = await open_draft(base, person.id, body.id, "invented")
    if version is None:
        response.status_code = 200
        return await _replayed(base, person.id, body.id)

    async def work() -> InventionResult:
        kitchen = await _kitchen(base, person.id)
        inventing = _Inventing(request, inventor, body, person.id, kitchen)

        async def attempt() -> InventionResult:
            accepted = await inventing.accepted()
            await write_ready(base, person.id, body.id, version, accepted.content)
            return _result(body.id, accepted.to_buy, kitchen)

        return await quota_cuisiner.spend(
            base,
            kitchen.household,
            CookKind.INVENT,
            quota_cuisiner.monthly_limit(state.settings, CookKind.INVENT),
            state.horloge(),
            attempt,
        )

    return await settle(base, person.id, body.id, version, FAILURES, work)
