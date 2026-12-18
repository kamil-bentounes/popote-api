"""Arrêter la session (spec § 11.6 et § 12.4 ; S12a2 ; critères 22 et 33).

`GET …/stop-preview` dit, pour chaque recette pas finie, si elle est commencée, et la carte du placard
des recettes commencées que le client dit pas cuites (`not_cooked`) ; `POST …/stops` arrête la session :
les cuites vont au rangement, et ce que les commencées pas cuites ont pris est retiré du placard. La route
ne garde du client que ses réponses : la carte et ses retraits se recalculent ici, et
`public.cuisiner_arrete_la_session` (réservée à `popote_api`, d'où une connexion à part) revérifie sous
verrou les recettes demandées et celles à débiter avant d'écrire, tout ou rien. Deux téléphones qui
arrêtent ensemble font un arrêt : le second trouve la session hors de la cuisine.
"""

from collections import defaultdict
from collections.abc import Collection, Sequence
from typing import Annotated, Any, Final, LiteralString, NoReturn
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request
from psycopg.types.json import Jsonb

from popote_api.api.plans import NOT_FOUND
from popote_api.api.rangement import pantry_card, pantry_debits, pantry_view
from popote_api.domain import rangement
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Base, Curseur
from popote_api.schemas.kitchen import SessionEnded, SessionStop, StopPreview, StopQuestion
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"])
stops_router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

MAX_RECIPES: Final = 8

ASK: Final[LiteralString] = "select public.cuisiner_avant_l_arret(%s) as result"
# Les parts de la session et les parts écrites, comme l'instantané du dressage (0410) les gèle.
RECIPES: Final[LiteralString] = """
select r.recipe_id, r.servings, recipe.yield_servings as recipe_servings
  from public.cook_session_recipe r
  left join public.recipe recipe on recipe.id = r.recipe_id
 where r.session_id = %s and r.recipe_id = any(%s)
"""
# Les lignes de `recipes.INGREDIENTS`, que `weight_of` lit.
LINES: Final[LiteralString] = """
select i.recipe_id, i.id as ingredient_id, i.food_id, f.ciqual_subgroup, i.qty, i.unit, i.state,
       i.grams_reference, i.confidence
  from public.recipe_ingredient i
  left join public.food f on f.id = i.food_id
 where i.recipe_id = any(%s)
 order by i.recipe_id, i.ordinal
"""
STOP: Final[LiteralString] = "select public.cuisiner_arrete_la_session(%s, %s, %s, %s, %s) as result"


@router.get(
    "/{id}/stop-preview",
    operation_id="get_cooking_stop_preview",
    summary="Avant d'arrêter la session : « il est cuit ? » et le placard",
    description=(
        "`recipes` : les recettes pas finies, dans l'ordre du menu, à demander une par une, et si chacune "
        "est commencée (une de ses étapes finie, en cours, ou au four). `pantry` : ce que les recettes "
        "commencées parmi `not_cooked` ont pris au placard, aliment par aliment, retiré à l'arrêt ; une "
        "recette pas commencée laisse ses ingrédients. `409 recettes_a_revoir` (avec `recipes`) quand "
        "`not_cooked` nomme une recette qui n'est pas à demander ; `409 session_etat_incompatible` (avec "
        "`state`) hors de la cuisine et de la pause ; `404 session_introuvable` hors du foyer."
    ),
    response_model=StopPreview,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def get_cooking_stop_preview(
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    not_cooked: Annotated[
        list[UUID] | None,
        Query(max_length=MAX_RECIPES, description="Les recettes que le client dit pas cuites."),
    ] = None,
) -> StopPreview:
    cursor = member.personne.curseur
    questions = await _questions(cursor, session_id)
    answered = set(not_cooked or ())
    if not answered <= {question.recipe_id for question in questions}:
        raise _to_review(questions)
    card = await _card(cursor, session_id, _begun_among(questions, answered))
    return StopPreview(recipes=questions, pantry=pantry_view(card))


@stops_router.post(
    "/{id}/stops",
    operation_id="post_cooking_stop",
    summary="Arrêter la session",
    description=(
        "En cuisine ou en pause. `cooked` répond pour chaque recette de `recipes` (`stop-preview`) : les "
        "cuites vont au rangement avec les recettes finies, les autres ne sont pas dressées ; sans recette "
        "cuite, la session est arrêtée, sans bilan, et une nouvelle session est possible. Ce que les "
        "recettes commencées et pas cuites ont pris est retiré du placard : `pantry_corrections` dit ce "
        "qu'il reste d'un aliment de leur carte, `touch_pantry: false` n'y touche pas. La pause ouverte se "
        "ferme et les minuteurs s'arrêtent. `409 recettes_a_revoir` (avec `recipes`, à jour) quand les "
        "réponses ne sont pas celles des recettes à demander, ou qu'une recette a commencé depuis la "
        "lecture : rien n'est arrêté ; `422 correction_hors_carte` ; `422 correction_au_dela_du_placard` "
        "(il en resterait plus que le placard n'en avait) ; `409 session_etat_incompatible` (avec "
        "`state`) hors de la cuisine et de la pause, comme pour un second arrêt ; `404 session_introuvable` "
        "hors du foyer."
    ),
    response_model=SessionEnded,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_stop(
    request: Request,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    stop: SessionStop,
) -> SessionEnded:
    cursor = member.personne.curseur
    questions = await _questions(cursor, session_id)
    to_debit = _begun_among(questions, {recipe for recipe, cooked in stop.cooked.items() if not cooked})
    debits = pantry_debits(await _card(cursor, session_id, to_debit), stop) if stop.touch_pantry else []
    base: Base = request.app.state.base
    async with base.connexion() as stopping:
        await stopping.execute(
            STOP,
            (
                member.personne.id,
                session_id,
                Jsonb({str(recipe): cooked for recipe, cooked in stop.cooked.items()}),
                to_debit,
                Jsonb(debits),
            ),
        )
        row = await stopping.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] == "ok":
        return SessionEnded(state=result["state"], finished=result["finished"])
    if result["status"] == "recettes_a_revoir":
        raise _to_review(await _questions(cursor, session_id))
    _refuse(result)


async def _questions(cursor: Curseur, session_id: UUID) -> list[StopQuestion]:
    await cursor.execute(ASK, (session_id,))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] != "ok":
        _refuse(result)
    return [StopQuestion.model_validate(question) for question in result["recipes"]]


def _begun_among(questions: Sequence[StopQuestion], not_cooked: Collection[UUID]) -> list[UUID]:
    return [
        question.recipe_id for question in questions if question.started and question.recipe_id in not_cooked
    ]


async def _card(cursor: Curseur, session_id: UUID, recipe_ids: list[UUID]) -> rangement.PantryCard:
    await cursor.execute(RECIPES, (session_id, recipe_ids))
    rows = await cursor.fetchall()
    await cursor.execute(LINES, (recipe_ids,))
    lines: defaultdict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for line in await cursor.fetchall():
        lines[line["recipe_id"]].append(line)
    return await pantry_card(cursor, rows, lines)


def _to_review(questions: Sequence[StopQuestion]) -> Probleme:
    return Probleme(
        409,
        "recettes_a_revoir",
        "La cuisine a changé : regarde les recettes à demander, puis arrête.",
        extensions={"recipes": [question.model_dump(mode="json") for question in questions]},
    )


def _refuse(result: dict[str, Any]) -> NoReturn:
    match result["status"]:
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "La session n'est ni en cuisine ni en pause.",
                extensions={"state": result["state"]},
            )
        case "session_introuvable":
            raise NOT_FOUND
        case "aucun_foyer":
            # La personne a quitté le foyer depuis le contrôle de sa session.
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case status:
            raise RuntimeError(f"Statut inattendu de la base : {status}.")
