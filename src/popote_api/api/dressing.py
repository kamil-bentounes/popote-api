"""Le dressage d'une session à ranger (spec § 12.1, § 12.3 ; plan Cuisiner C6 ; A22, T6).

`GET …/dressing` dérive les barquettes de l'instantané posé à « C'est cuit ! » : le poids cuit estimé et
les valeurs de chaque recette se calculent comme la fiche (R1), aux parts cuisinées. Les objectifs des
membres, lus par `public.cuisiner_cibles_du_dressage` (réservée à `popote_api`, d'où une connexion à part),
ne vont qu'au calcul : la réponse est la vue de l'appelant, `Dressing.for_member`.

`PUT …/dressing` (`If-Match`, `Idempotency-Key`) pose le nombre de barquettes et leur partage ;
`POST …/dressing/weighings` pose le poids pesé, confirmé hors de la moitié au double de l'estimation. Chaque
écriture incrémente la version du dressage sous le verrou de la session.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Request, Response
from psycopg.types.json import Jsonb

from popote_api.api.plans import NOT_FOUND
from popote_api.api.recipes import weight_of
from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_version,
    exige_une_version,
    repond_ou_304,
)
from popote_api.domain import dressing
from popote_api.domain.recipes import nutrition
from popote_api.domain.recipes.quantity import LineState, Weight
from popote_api.domain.recipes.servings import scale_factor
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Base, Curseur
from popote_api.schemas.dressing import (
    DressedRecipe,
    Dressing,
    DressingChange,
    DressingComplement,
    DressingDiagnosis,
    DressingShare,
    DressingStored,
    Weighing,
    WeighingAccepted,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

# Une requête : la version et l'état des recettes se lisent ensemble, l'`ETag` ne précède jamais le contenu.
RECIPES: Final[LiteralString] = """
select s.state, s.dressing_version, d.recipe_id, d.containers, d.split, d.weighed_g, d.freezer,
       d.snapshot ->> 'title' as title, (d.snapshot ->> 'servings')::int as servings,
       (d.snapshot ->> 'recipe_servings')::int as recipe_servings,
       cardinality(c.portion_ids) as stored_portions, c.cooked_on as stored_cooked_on,
       -- Personne n'est nommé quand c'est soi : « Léa a déjà tout rangé » parle de l'autre.
       case when c.stored_by <> auth.uid() then nullif(btrim(p.display_name), '') end as stored_by
  from public.cook_session s
  left join public.cook_storage c on c.session_id = s.id
  left join public.user_profile p on p.id = c.stored_by
  left join public.cook_dressing_recipe d on d.session_id = s.id and d.cooked
  left join public.cook_session_recipe r on r.session_id = d.session_id and r.recipe_id = d.recipe_id
 where s.id = %s
 order by r.position
"""
# Les lignes gelées, sous la forme de `recipes.INGREDIENTS` : `weight_of` les lit telles quelles.
LINES: Final[LiteralString] = """
select d.recipe_id, line.*
  from public.cook_dressing_recipe d
 cross join lateral jsonb_to_recordset(d.snapshot -> 'lines')
       as line(ingredient_id uuid, food_id uuid, ciqual_subgroup text, qty numeric, unit text, state text,
               grams_reference numeric, confidence numeric, nutrients jsonb, cooking_yield numeric)
 where d.session_id = %s and d.cooked
"""
# L'ordre du foyer (`api/foyer.py`) : il départage les grammes et fait tourner les barquettes de reste.
MEMBERS: Final[LiteralString] = (
    "select id from public.user_profile order by (role = 'owner') desc, created_at, id"
)
TARGETS: Final[LiteralString] = (
    "select person_id, kcal, protein_g from public.cuisiner_cibles_du_dressage(%s, %s)"
)
DRESS: Final[LiteralString] = "select public.cuisiner_dresse(%s, %s, %s) as result"
WEIGH: Final[LiteralString] = "select public.cuisiner_pese(%s, %s, %s) as result"

READABLE_STATES: Final = frozenset({"to_store", "stored"})
WHOLE: Final = Decimal(1)

NOT_DRESSED: Final = Probleme(
    422, "recette_non_dressee", "Cette recette n'a pas été cuite dans cette session : elle ne se dresse pas."
)
REFUSALS: Final[dict[str, Probleme]] = {
    "session_introuvable": NOT_FOUND,
    "recette_non_dressee": NOT_DRESSED,
    "partage_hors_du_foyer": Probleme(
        409, "partage_hors_du_foyer", "Une personne du partage n'est pas du foyer : relis le dressage."
    ),
    "aucun_foyer": Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER),
}


@router.get(
    "/{id}/dressing",
    operation_id="get_cooking_dressing",
    summary="Les barquettes de chacun",
    description=(
        "Pour chaque recette cuite, dans l'ordre du menu : le nombre de barquettes, le poids estimé ou pesé, "
        "et les barquettes de chacun avec leur poids, au prorata du repas visé de chacun quand les valeurs "
        "de la recette sont connues, à parts égales sinon. `diagnosis` et `complement` sont ceux de "
        "l'appelant seul. Aucun objectif n'y figure. `ETag` et `version` portent la version du dressage, "
        "à rendre dans `If-Match` pour le changer ; `304` si elle n'a pas bougé. "
        "`409 session_etat_incompatible` (avec `state`) avant la fin de la cuisine ; "
        "`404 session_introuvable` hors du foyer."
    ),
    response_model=Dressing,
    responses={
        200: {"headers": {"ETag": {"description": "La version du dressage.", "schema": {"type": "string"}}}},
        304: REPONSE_304,
        **reponses_erreur(403, 404, 409, 412, 422),
    },
)
async def get_cooking_dressing(
    request: Request, member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")]
) -> Response:
    body = await current_dressing(request.app.state.base, member, session_id)
    return repond_ou_304(request, etag_de_version(body.version), body.model_dump(mode="json"))


@router.put(
    "/{id}/dressing",
    operation_id="set_cooking_dressing",
    summary="Poser le nombre de barquettes et leur partage",
    description=(
        "Pour les recettes données : le nombre de barquettes, et leur partage (« 3 pour moi, 1 pour Léa ») "
        "ou `null` pour des parts égales. Les autres recettes ne changent pas. Rend le dressage à jour. "
        '`If-Match: "v<version>"` porte la version lue ; version périmée : `412` avec la version à jour. '
        "Reposer le même dressage ne change pas la version. `409 partage_hors_du_foyer` pour une personne "
        "qui n'est pas du foyer ; `422 recette_non_dressee` pour une recette qui n'a pas été cuite ; "
        "`409 session_etat_incompatible` (avec `state`) hors du rangement."
    ),
    response_model=Dressing,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        **reponses_erreur(400, 403, 404, 409, 412, 422, 428),
    },
)
async def set_cooking_dressing(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    change: DressingChange,
) -> Dressing:
    version = exige_une_version(request)
    recipes = [recipe.model_dump(mode="json") for recipe in change.recipes]
    result = await write_dressing(member, DRESS, (session_id, version, Jsonb(recipes)))
    if result["status"] == "version_perimee":
        raise stale_dressing(result["version"])
    body = await current_dressing(request.app.state.base, member, session_id)
    response.headers["ETag"] = etag_de_version(body.version)
    return body


@router.post(
    "/{id}/dressing/weighings",
    operation_id="post_cooking_dressing_weighing",
    summary="Peser un plat",
    description=(
        "Pose le poids du plat entier, sans le récipient : les barquettes se partagent ce poids, leurs "
        "valeurs ne changent pas. Moins de la moitié ou plus du double du poids estimé : `422 "
        "poids_hors_bornes` avec `confirm_required`, à renvoyer avec `confirm: true` (« 1 180 g, sans le "
        "récipient ? »). Sans estimation, la même question vient d'une barquette qui pèserait moins de 80 g "
        "ou plus de 1 200 g, les bornes d'une part. Rend la nouvelle version ; l'écran relit le dressage. "
        "`422 recette_non_dressee` pour une recette qui n'a pas été cuite ; `409 session_etat_incompatible` "
        "(avec `state`) hors du rangement ; `404 session_introuvable` hors du foyer."
    ),
    response_model=WeighingAccepted,
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        **reponses_erreur(403, 404, 409, 422),
    },
)
async def post_cooking_dressing_weighing(
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    weighing: Weighing,
) -> WeighingAccepted:
    if not weighing.confirm:
        estimated_g, containers = await _estimate(member, session_id, weighing.recipe_id)
        if dressing.needs_confirmation(weighing.grams, estimated_g=estimated_g, containers=containers):
            raise Probleme(
                422,
                "poids_hors_bornes",
                "Ce poids est loin de l'estimation : est-ce bien sans le récipient ?",
                extensions={"confirm_required": True},
            )
    result = await write_dressing(member, WEIGH, (session_id, weighing.recipe_id, weighing.grams))
    response.headers["ETag"] = etag_de_version(result["version"])
    return WeighingAccepted(version=result["version"], weighed_g=weighing.grams)


@dataclass(frozen=True, slots=True)
class DressingRead:
    """Le dressage lu dans la transaction de la personne : l'écran en tire sa vue, le rangement ses lots.

    `rows` : les recettes cuites, dans l'ordre du menu ; `dressed` ne porte que celles qui ont un poids.
    """

    state: str
    version: int
    stored: DressingStored | None
    rows: list[dict[str, Any]]
    lines: Mapping[UUID, list[dict[str, Any]]]
    people: list[UUID]
    estimates: Mapping[UUID, Decimal | None]
    splits: Mapping[UUID, dict[UUID, int] | None]
    values: Mapping[UUID, nutrition.ServingValues | None]
    dressed: dressing.Dressing

    @property
    def unweighed(self) -> list[UUID]:
        """Les recettes qui attendent la balance : ni estimation ni pesée."""
        return [
            row["recipe_id"]
            for row in self.rows
            if self.estimates[row["recipe_id"]] is None and row["weighed_g"] is None
        ]


async def read_dressing(base: Base, member: MembreDuFoyer, session_id: UUID) -> DressingRead:
    cursor = member.personne.curseur
    state, version, stored, rows = await _recipes(cursor, session_id)
    lines = await _lines(cursor, session_id)
    await cursor.execute(MEMBERS)
    people = [row["id"] for row in await cursor.fetchall()]
    targets = await _targets(base, session_id, member.personne.id)
    members = [dressing.Member(person, rank, targets.get(person)) for rank, person in enumerate(people)]

    cooked: list[dressing.CookedRecipe] = []
    estimates: dict[UUID, Decimal | None] = {}
    splits: dict[UUID, dict[UUID, int] | None] = {}
    values: dict[UUID, nutrition.ServingValues | None] = {}
    for row in rows:
        recipe_lines = lines[row["recipe_id"]]
        estimates[row["recipe_id"]] = estimated_g = _estimated_g(row, recipe_lines)
        splits[row["recipe_id"]] = split = _split(row, people)
        values[row["recipe_id"]] = recipe_values = _values(row, recipe_lines)
        if estimated_g is None and row["weighed_g"] is None:
            continue  # « Pèse le plat » : sans poids, rien à partager.
        cooked.append(
            dressing.CookedRecipe(
                recipe_id=row["recipe_id"],
                containers=row["containers"],
                estimated_g=estimated_g or Decimal(row["weighed_g"]),
                weighed_g=row["weighed_g"],
                totals=None if recipe_values is None else _nutrients(recipe_values),
                split=split,
            )
        )
    advice = dressing.dress(cooked, members)
    return DressingRead(state, version, stored, rows, lines, people, estimates, splits, values, advice)


async def current_dressing(base: Base, member: MembreDuFoyer, session_id: UUID) -> Dressing:
    read = await read_dressing(base, member, session_id)
    views = {view.recipe_id: view for view in read.dressed.for_member(member.personne.id)}
    return Dressing(
        version=read.version,
        stored=read.stored,
        recipes=[
            _dressed(
                row,
                read.splits[row["recipe_id"]],
                read.estimates[row["recipe_id"]],
                views.get(row["recipe_id"]),
            )
            for row in read.rows
        ],
    )


async def _recipes(
    cursor: Curseur, session_id: UUID
) -> tuple[str, int, DressingStored | None, list[dict[str, Any]]]:
    await cursor.execute(RECIPES, (session_id,))
    rows = await cursor.fetchall()
    if not rows:
        raise NOT_FOUND
    session = rows[0]
    if session["state"] not in READABLE_STATES:
        raise incompatible(session["state"])
    stored = (
        None
        if session["stored_portions"] is None
        else DressingStored(
            portions=session["stored_portions"],
            cooked_on=session["stored_cooked_on"],
            stored_by=session["stored_by"],
        )
    )
    return (
        session["state"],
        session["dressing_version"],
        stored,
        [row for row in rows if row["recipe_id"] is not None],
    )


async def _lines(cursor: Curseur, session_id: UUID) -> defaultdict[UUID, list[dict[str, Any]]]:
    await cursor.execute(LINES, (session_id,))
    lines: defaultdict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for row in await cursor.fetchall():
        lines[row["recipe_id"]].append(row)
    return lines


async def _targets(base: Base, session_id: UUID, person_id: UUID) -> dict[UUID, dressing.DailyTargets]:
    async with base.connexion() as cursor:
        await cursor.execute(TARGETS, (session_id, person_id))
        rows = await cursor.fetchall()
    return {row["person_id"]: dressing.DailyTargets(row["kcal"], row["protein_g"]) for row in rows}


async def _estimate(member: MembreDuFoyer, session_id: UUID, recipe_id: UUID) -> tuple[Decimal | None, int]:
    """Le poids estimé du plat, s'il en a un, et ses barquettes."""
    cursor = member.personne.curseur
    *_, rows = await _recipes(cursor, session_id)
    row = next((row for row in rows if row["recipe_id"] == recipe_id), None)
    if row is None:
        raise NOT_DRESSED
    return _estimated_g(row, (await _lines(cursor, session_id))[recipe_id]), row["containers"]


def recipe_factor(row: Mapping[str, Any]) -> Fraction:
    """Les parts cuisinées sur les parts écrites ; 1 quand la recette ne les écrit pas."""
    written = row["recipe_servings"]
    return Fraction(1) if written is None else scale_factor(servings=row["servings"], recipe_servings=written)


def scaled_weights(row: Mapping[str, Any], lines: Sequence[Mapping[str, Any]]) -> list[Weight]:
    """Le poids de chaque ligne gelée, aux parts cuisinées."""
    factor = recipe_factor(row)

    def scaled(grams: Decimal | None) -> Decimal | None:
        return None if grams is None else grams * factor.numerator / factor.denominator

    return [
        replace(weight, grams=scaled(weight.grams), low=scaled(weight.low), high=scaled(weight.high))
        for weight in map(weight_of, lines)
    ]


def _estimated_g(row: Mapping[str, Any], lines: Sequence[Mapping[str, Any]]) -> Decimal | None:
    """Le poids cuit des ingrédients ; nul sous un gramme, et quand une quantité écrite n'a pas de poids.
    L'assaisonnement et ce qui se met sans mesure (« un peu de sel ») n'y comptent pas."""
    estimated = dressing.estimate_weight(
        dressing.IngredientWeight(weight.grams, line["cooking_yield"])
        for weight, line in zip(scaled_weights(row, lines), lines, strict=True)
        if weight.grams is not None or _measured(weight, line)
    )
    return estimated if estimated is not None and estimated.quantize(WHOLE, ROUND_HALF_UP) >= 1 else None


def _measured(weight: Weight, line: Mapping[str, Any]) -> bool:
    return line["qty"] is not None and weight.state is not LineState.SEASONING


def _values(row: Mapping[str, Any], lines: Sequence[Mapping[str, Any]]) -> nutrition.ServingValues | None:
    """Les valeurs de la recette entière, aux parts cuisinées, avec leurs bornes ; inconnues comme sur la
    fiche (R1)."""
    if row["recipe_servings"] is None:
        return None
    computed = nutrition.values_per_serving(
        [
            (weight, None if line["nutrients"] is None else nutrition.per_100g(line["nutrients"]))
            for weight, line in zip(scaled_weights(row, lines), lines, strict=True)
        ],
        servings=1,
    )
    return computed if isinstance(computed, nutrition.ServingValues) else None


def _nutrients(values: nutrition.ServingValues) -> dressing.Nutrients:
    return dressing.Nutrients(
        kcal=values.kcal.value,
        protein_g=values.protein_g.value,
        fiber_g=values.fiber_g.value,
        carb_g=values.carb_g.value,
        fat_g=values.fat_g.value,
    )


def _split(row: Mapping[str, Any], people: Sequence[UUID]) -> dict[UUID, int] | None:
    """Le partage posé ; s'il nomme quelqu'un qui a quitté le foyer depuis, les parts redeviennent égales."""
    if row["split"] is None:
        return None
    split = {UUID(person): count for person, count in row["split"].items()}
    return split if split.keys() <= set(people) else None


def _dressed(
    row: Mapping[str, Any],
    split: dict[UUID, int] | None,
    estimated_g: Decimal | None,
    view: dressing.RecipeView | None,
) -> DressedRecipe:
    return DressedRecipe(
        recipe_id=row["recipe_id"],
        title=row["title"],
        containers=row["containers"],
        split=split,
        estimated_g=None if estimated_g is None else int(estimated_g.quantize(WHOLE, ROUND_HALF_UP)),
        weighed_g=row["weighed_g"],
        values_unknown=view is None or view.values_unknown,
        by_goals=view is not None and view.by_goals,
        shares=[]
        if view is None
        else [DressingShare(person_id=share.person_id, grams=list(share.grams)) for share in view.shares],
        diagnosis=None
        if view is None or view.diagnosis is None
        else DressingDiagnosis(kind=view.diagnosis.kind, proposed_count=view.diagnosis.proposed_count),
        complement=None
        if view is None or view.complement is None
        else DressingComplement(food="skyr", grams=view.complement.grams),
    )


async def write_dressing(
    member: MembreDuFoyer, sql: LiteralString, parameters: tuple[Any, ...]
) -> dict[str, Any]:
    """Une écriture du dressage au nom de la personne : rend `ok` ou `version_perimee`, lève les refus."""
    cursor = member.personne.curseur
    await cursor.execute(sql, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    status = result["status"]
    if status in REFUSALS:
        raise REFUSALS[status]
    if status == "session_etat_incompatible":
        raise incompatible(result["state"])
    if status not in {"ok", "version_perimee"}:
        msg = f"Statut inattendu de la base : {status}."
        raise RuntimeError(msg)
    return result


def stale_dressing(version: int) -> Probleme:
    return Probleme(
        412,
        "precondition_echouee",
        "Le dressage a changé depuis que tu l'as lu : relis-le avant de réessayer.",
        headers={"ETag": etag_de_version(version)},
    )


def incompatible(state: str) -> Probleme:
    return Probleme(
        409,
        "session_etat_incompatible",
        "Le dressage se fait une fois la cuisine finie, jusqu'au rangement.",
        extensions={"state": state},
    )
