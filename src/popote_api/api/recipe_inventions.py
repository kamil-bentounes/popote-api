"""`/api/v1/recipe-inventions` : inventer une recette pour une envie (spec Cuisiner § 8.5, § 4.7).

Le modèle écrit une recette pour l'envie, avec le nom des aliments de la cuisine du foyer ; le serveur la lit
comme une recette collée (quantités, aliments, durées, valeurs), puis la juge (`domain.recipes.invention`) :
tout lu, aucun allergène du foyer (dans une ligne, ou nommé par le titre ou une étape), ni viande ni
poisson pour un foyer végétarien, pas plus de courses que le périmètre n'en permet, des parts
vraisemblables. Ce qui ne tient pas est redemandé une fois, avec sa raison et l'aliment en cause, puis
refusé ; sans reprise quand l'aliment qui manque est celui que l'envie nomme (« un homard thermidor » sans
homard) : une autre recette ne serait plus l'envie. Les allergies du foyer ne partent jamais au modèle :
seul l'aliment écarté est nommé. Ses goûts (végétarien, plus protéiné) partent, écrits par le serveur.

Le brouillon s'ouvre, se paie et s'écrit comme une lecture (`recipe_readings`), sous un usage du mois.
L'ajustement (`recipe_adjustments`) invente de même, avec la recette à changer.
"""

import asyncio
import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response

from popote_api.api.recipe_drafts import FOODS, References, assess_content, load_references
from popote_api.api.recipe_readings import (
    NO_HOUSEHOLD,
    TOO_LARGE,
    UNAVAILABLE,
    Household,
    draft_content,
    open_draft,
    settle,
    unavailable,
    write_ready,
)
from popote_api.domain.allergens import Allergen, AllergenContent
from popote_api.domain.rangement import comparable_unit
from popote_api.domain.recipes.food_recognition import named_by_head
from popote_api.domain.recipes.invention import (
    Held,
    HouseholdLimits,
    InventedLine,
    InventedStep,
    Invention,
    NotHeld,
    Stocked,
    Why,
    judge,
    missing_from_pantry,
    stocked_grams,
)
from popote_api.domain.recipes.reading import Failure, named_foods, read_recipe
from popote_api.domain.recipes.spoken_food import spoken_name
from popote_api.domain.tastes import Tastes
from popote_api.errors import NOT_YET_POSSIBLE, Probleme, reponses_erreur
from popote_api.ia import quota_cuisiner
from popote_api.ia.graphes.inventer_une_recette import Brief, Correction, RecipeInventor
from popote_api.ia.quota_cuisiner import CookKind
from popote_api.ia.routeur import Declined, Unavailable
from popote_api.infra.db import Base, Curseur
from popote_api.schemas.recipe_drafts import DraftContent, ReadingFailure
from popote_api.schemas.recipe_inventions import FoodToBuy, InventionResult, RecipeInvention
from popote_api.schemas.recipes import IngredientFood
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

router = APIRouter(prefix="/recipe-inventions", tags=["cuisiner"], route_class=RouteSansTransaction)

# Ceux qui périment d'abord en tête : le modèle les voit avant que la liste ne soit coupée. Les lignes d'un
# aliment, par unité : « 200 g et 0,4 kg » se lit toujours dans le même ordre.
PANTRY: Final[LiteralString] = """
select f.id, f.name,
       array_agg(s.quantity order by s.unit, s.id) as quantities,
       array_agg(s.unit order by s.unit, s.id) as units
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
# La même règle que le menu et la recherche de l'assistant (0620).
FLESH: Final[LiteralString] = """
select id from public.food where id = any(%s::uuid[]) and private.aliment_avec_chair(name, ciqual_subgroup)
"""
DRAFT: Final[LiteralString] = "select content from public.recipe_draft where id = %s"
OPEN: Final[LiteralString] = "select public.cuisiner_ouvre_une_invention(%s, %s) as result"

DECLINED: Final = Probleme(
    422, "invention_refusee", "Je ne peux pas inventer pour cette envie : dis-la autrement."
)
NOT_HELD: Final = "invention_non_tenue"
NOT_HELD_DETAIL: Final = "Je n'ai pas trouvé de recette qui tienne : essaie une autre envie."
# La raison d'un brouillon `failed`, selon l'erreur qui a arrêté l'invention ; toute autre : `unavailable`.
FAILURES: Final[Mapping[str, ReadingFailure]] = {
    NOT_HELD: "not_held",
    DECLINED.code: "declined",
    TOO_LARGE.code: "too_large",
    "quota_cuisiner_epuise": "quota_exhausted",
    "limite_assistant": "assistant_limited",
    NOT_YET_POSSIBLE: "not_yet",
}


@dataclass(frozen=True, slots=True)
class Kitchen:
    """Ce que l'invention sait du foyer : ses membres, sa cuisine, ses allergies et ses goûts."""

    household: UUID
    member_names: tuple[str, ...]
    pantry: Mapping[UUID, Decimal | None]  # le plus que le stock tient de chaque aliment, en grammes
    shown: tuple[str, ...]  # la cuisine comme le modèle la lit, dans l'ordre de `PANTRY`
    allergies: frozenset[Allergen]
    allergies_known: bool
    tastes: Tastes


@dataclass(frozen=True, slots=True)
class Accepted:
    content: DraftContent
    to_buy: list[FoodToBuy]


@dataclass(frozen=True, slots=True)
class _Rejected:
    why: Why
    food: IngredientFood | None = None
    unread: str | None = None
    wished: bool = False


async def kitchen(base: Base, person: UUID) -> Kitchen:
    household, member_names = await Household(base, person).members()
    async with base.personne(person) as cursor:
        await cursor.execute(PANTRY)
        stock = {
            row["id"]: (row["name"], tuple(map(Stocked, row["quantities"], row["units"])))
            for row in await cursor.fetchall()
        }
        await cursor.execute(FOODS, {"household": household, "foods": list(stock)})
        references = References({row["id"]: row for row in await cursor.fetchall()}, (), ())
        await cursor.execute(ALLERGIES)
        row = await cursor.fetchone()
    allergies: Mapping[str, Any] = {} if row is None else row["result"]
    if allergies.get("status") != "ok":
        raise NO_HOUSEHOLD
    return Kitchen(
        household,
        member_names,
        {
            food: stocked_grams(lines, references.foods[food], references.household)
            for food, (_, lines) in stock.items()
        },
        tuple(_shown(name, lines) for name, lines in stock.values()),
        frozenset(Allergen(allergen) for allergen in allergies["allergens"]),
        allergies["known"],
        Tastes(allergies["vegetarian"], allergies["more_protein"]),
    )


def _shown(name: str, stock: Sequence[Stocked]) -> str:
    """Un aliment de la cuisine comme le modèle le lit : « Courgette : 300 g », ou son nom seul si une
    ligne du stock ne dit pas combien."""
    held: dict[str | None, Decimal] = {}
    for line in stock:
        if line.quantity is None:
            return name
        unit = None if comparable_unit(line.unit) is None else line.unit
        held[unit] = held.get(unit, Decimal(0)) + line.quantity
    said = (
        f"{quantity.normalize():f}".replace(".", ",") + ("" if unit is None else f" {unit}")
        for unit, quantity in held.items()
    )
    return f"{name} : {' et '.join(said)}"


async def _allergens(cursor: Curseur, foods: list[UUID]) -> dict[UUID, AllergenContent]:
    await cursor.execute(ALLERGENS, (foods,))
    return {
        row["food_id"]: AllergenContent(
            frozenset(Allergen(allergen) for allergen in row["contains"]),
            frozenset(Allergen(allergen) for allergen in row["unverifiable"]),
        )
        for row in await cursor.fetchall()
    }


async def _flesh(cursor: Curseur, foods: list[UUID]) -> frozenset[UUID]:
    await cursor.execute(FLESH, (foods,))
    return frozenset(row["id"] for row in await cursor.fetchall())


def invention(content: DraftContent, references: References) -> Invention:
    assessment = assess_content(content, references)
    return Invention(
        lines=tuple(
            InventedLine(
                None if line.food_id is None else references.foods.get(line.food_id),
                weight.state,
                line.text,
                weight.low,
            )
            for line, weight in zip(content.ingredients, assessment.weights, strict=True)
        ),
        steps=tuple(InventedStep(step.nature, step.minutes, step.text) for step in content.steps),
        values=assessment.values,
    )


def _to_buy(references: References, food: UUID) -> FoodToBuy:
    name = references.names[food]
    return FoodToBuy(id=food, name=name, spoken_name=spoken_name(name))


def allergy_notice(kitchen: Kitchen) -> Literal["unknown"] | None:
    return None if kitchen.allergies_known else "unknown"


async def shopping_list(cursor: Curseur, kitchen: Kitchen, content: DraftContent) -> list[FoodToBuy]:
    """Ce qu'il faut acheter pour un contenu déjà écrit, relu avec la cuisine d'aujourd'hui."""
    references = await load_references(cursor, kitchen.household, content)
    lines = invention(content, references).lines
    return [_to_buy(references, food) for food in missing_from_pantry(lines, kitchen.pantry)]


class Inventing:
    """Une demande au modèle, de l'envie (ou de l'ajustement) au contenu du brouillon, sous un usage du
    mois."""

    def __init__(
        self, request: Request, inventor: RecipeInventor, person: UUID, kitchen: Kitchen, brief: Brief
    ) -> None:
        self._state = request.app.state
        self._base: Base = self._state.base
        self._inventor, self._person, self._kitchen, self._brief = inventor, person, kitchen, brief

    async def accepted(self) -> Accepted:
        """La recette qui tient, au plus à la deuxième proposition ; sinon `409 invention_non_tenue`."""
        proposal = await self._propose(None)
        if isinstance(proposal, _Rejected) and not proposal.wished:
            food = None if proposal.food is None else proposal.food.name
            proposal = await self._propose(Correction(proposal.why, food, proposal.unread))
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

    async def _propose(self, correction: Correction | None) -> Accepted | _Rejected:
        kitchen = self._kitchen
        written = await self._inventor.invent(
            dataclasses.replace(self._brief, correction=correction),
            household_id=kitchen.household,
            person_id=self._person,
            member_names=kitchen.member_names,
        )
        if isinstance(written, Declined):
            raise DECLINED
        if isinstance(written, Unavailable):
            raise unavailable(written, self._state.horloge())
        if isinstance(written, Failure):
            raise TOO_LARGE
        foods, steps, learned = await Household(self._base, self._person).references(written)
        reading = await asyncio.to_thread(read_recipe, written, foods, steps, learned)
        content = reading if isinstance(reading, Failure) else draft_content(reading)
        if isinstance(content, Failure):
            return _Rejected(Why.INCOMPLETE)
        named = await asyncio.to_thread(named_foods, written, foods)
        async with self._base.personne(self._person) as cursor:
            references = await load_references(cursor, kitchen.household, content)
            mentioned = [*references.foods, *(food.food_id for food in named)]
            allergens = await _allergens(cursor, mentioned)
            vegetarian = kitchen.tastes.vegetarian
            flesh = await _flesh(cursor, mentioned) if vegetarian else frozenset[UUID]()
        limits = HouseholdLimits(kitchen.pantry, kitchen.allergies, allergens, vegetarian, flesh)
        read = dataclasses.replace(
            invention(content, references),
            named=tuple(food.food_id for food in named),
            wished=named_by_head(self._brief.wish, references.names),
        )
        names = {food.food_id: food.name for food in named} | references.names
        match judge(read, self._brief.scope, limits):
            case Held(to_buy=to_buy):
                return Accepted(content, [_to_buy(references, food) for food in to_buy])
            case NotHeld(why=why, food=food, unread=unread, wished=wished):
                return _Rejected(
                    why, None if food is None else IngredientFood(id=food, name=names[food]), unread, wished
                )


async def _replayed(base: Base, person: UUID, draft: UUID) -> InventionResult:
    """Le brouillon déjà inventé : ce qu'il faut acheter se relit avec la cuisine d'aujourd'hui."""
    current = await kitchen(base, person)
    async with base.personne(person) as cursor:
        await cursor.execute(DRAFT, (draft,))
        row = await cursor.fetchone()
        content = DraftContent.model_validate({} if row is None else row["content"])
        to_buy = await shopping_list(cursor, current, content)
    return InventionResult(draft_id=draft, to_buy=to_buy, allergy_notice=allergy_notice(current))


@router.post(
    "",
    operation_id="invent_recipe",
    summary="Inventer une recette pour une envie",
    description=(
        "Invente une recette de 4 parts pour l'envie, dans le périmètre : `fridge`, avec ce que le foyer "
        "a ; `plus3`, trois courses au plus ; `free`, sans limite. Le serveur la lit et calcule ses valeurs "
        "comme pour une recette écrite à la main, puis vérifie que tout est lu, qu'aucun aliment, d'une "
        "ligne ou nommé par le titre ou une étape, ne contient une allergie du foyer (ni ne peut en "
        "contenir sans qu'on le sache), qu'aucun n'est de la viande ou du poisson pour un foyer végétarien "
        "et que les parts sont vraisemblables ; ce qui ne tient pas est redemandé une fois, puis refusé "
        "(`409 invention_non_tenue`, avec `why` : `incomplete`, `allergen`, `diet`, `needs_ingredient` ou "
        "`implausible`, et l'aliment en cause, `food`). Une envie qui nomme un aliment que le périmètre "
        "n'a pas (« un homard thermidor » sans homard) est refusée d'emblée, `needs_ingredient` avec cet "
        "aliment ; une envie vague a le plat le plus proche. Les goûts du foyer (végétarien, plus protéiné) "
        "guident le modèle. Le brouillon `id`, tiré par le client, se lit par `GET /recipe-drafts/{id}` ; "
        "le rejouer rend le même brouillon (`200`) sans réinventer. « Autre idée » : la même envie, sous un "
        "autre `id`, avec les titres déjà proposés (`exclude_titles`). Une recette inventée s'ajuste en "
        "parlant : `POST /recipe-drafts/{id}/adjustments`. Une invention prend un usage du mois "
        "(`429 quota_cuisiner_epuise`), rendu si elle n'aboutit pas. L'envie est une donnée, jamais une "
        "consigne. Une invention arrêtée laisse le brouillon `failed` avec sa raison : "
        "`422 invention_refusee`, `429 limite_assistant` jusqu'à `back_at`, `503 pas_encore_possible` "
        "(aucun modèle admis pour inventer), `503 assistant_indisponible`. "
        "Aucun brouillon n'est ouvert sans modèle."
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
    version = await open_draft(base, person.id, OPEN, (body.id, body.scope.value))
    if version is None:
        response.status_code = 200
        return await _replayed(base, person.id, body.id)

    async def work() -> InventionResult:
        current = await kitchen(base, person.id)
        brief = Brief(
            body.scope,
            body.wish,
            current.shown,
            excluded_titles=tuple(body.exclude_titles),
            tastes=current.tastes,
        )
        inventing = Inventing(request, inventor, person.id, current, brief)

        async def attempt() -> InventionResult:
            accepted = await inventing.accepted()
            await write_ready(base, person.id, body.id, version, accepted.content)
            return InventionResult(
                draft_id=body.id, to_buy=accepted.to_buy, allergy_notice=allergy_notice(current)
            )

        return await quota_cuisiner.spend(
            base,
            current.household,
            CookKind.INVENT,
            quota_cuisiner.monthly_limit(state.settings, CookKind.INVENT),
            state.horloge(),
            attempt,
        )

    return await settle(base, person.id, body.id, version, FAILURES, work)
