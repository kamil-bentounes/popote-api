"""`/api/v1/recipes` : la liste des recettes du foyer, la fiche d'une recette à l'échelle (spec Cuisiner § 7).

La liste appelle `public.cuisiner_recettes` sous la RLS de la personne ; la route valide tout paramètre
avant : la fonction lève `invalid_parameter_value` sur un paramètre hors liste, qui serait un `500`. Elle
rend dix recettes au plus, et non cent comme les autres listes : la spec en montre dix. Une recette d'un
autre foyer, même publique, n'existe pas pour la fiche.
"""

from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_contenu,
    etag_de_version,
    exige_une_version,
    repond_ou_304,
)
from popote_api.domain.recipes import list_cursor, nutrition
from popote_api.domain.recipes.durations import (
    ScaleRule,
    TimeOrigin,
    nature_from_load_type,
    time_origin_from_duration_source,
)
from popote_api.domain.recipes.ingredient_line import read_line
from popote_api.domain.recipes.list_cursor import ListPosition, Position, SearchPosition
from popote_api.domain.recipes.quantity import LineState, Weight, catalogue_weight, stored_or_derived
from popote_api.domain.recipes.servings import (
    SheetStep,
    hands_minutes,
    recipe_times,
    scale_factor,
    scaled_quantity,
    step_minutes,
)
from popote_api.domain.recipes.step_reading import meanwhile_steps
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.pagination import CurseurInvalide, Page, curseur_invalide
from popote_api.schemas.recipes import (
    LineFood,
    Preference,
    PreferenceChange,
    Provenance,
    RecentRecipes,
    RecipeItem,
    RecipeSheet,
    RecipeStep,
    RecipeTimes,
    ServingValues,
    SheetIngredient,
    StalePreference,
    ValuesUnknown,
    named_appliance,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/recipes", tags=["cuisiner"], route_class=RouteIdempotente)

PAGE_MAX: Final = 10
RECENT_MAX: Final = 4
SERVINGS_MAX: Final = 20
# Un caractère de contrôle n'est pas du texte tapé (le NUL ferait refuser la requête par Postgres) ;
# la tabulation et le saut de ligne d'un texte collé sont des espaces comme les autres.
TYPED_TEXT: Final = r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]*$"
# Une ligne que l'ingestion n'a pas notée vaut ce qu'elle a écrit.
UNSCORED: Final = Decimal(1)
WHOLE: Final = Decimal(1)
TENTH: Final = Decimal("0.1")

LIST: Final[LiteralString] = """
select id, title, image_url is not null as pictured, active_time_min, kcal, protein_g, freezable,
       missing_count, origin, own, (sort_key ->> 'bucket')::int as bucket,
       (sort_key ->> 'untimed')::boolean as untimed,
       (sort_key ->> 'time')::numeric as sort_time, (sort_key ->> 'relevance')::int as relevance,
       sort_key ->> 'title' as sort_title, has_more
  from public.cuisiner_recettes(
         %(query)s, %(filters)s::text[],
         case when %(after)s::uuid is null then null
              when %(query)s::text is null
                then jsonb_build_object('bucket', %(bucket)s::int, 'untimed', %(untimed)s::boolean,
                                        'time', %(time)s::numeric, 'title', %(title)s::text,
                                        'id', %(after)s::uuid)
              else jsonb_build_object('relevance', %(relevance)s::int, 'title', %(title)s::text,
                                      'id', %(after)s::uuid) end,
         %(limit)s)
"""
# Les recettes ajoutées par le foyer et celles de ses sessions rangées : jamais tout le catalogue.
RECENT: Final[LiteralString] = """
with moments as (
  select r.id as recipe_id, r.created_at as at
    from public.recipe r
   where r.owner_household_id = %(household)s
  union all
  select sr.recipe_id, coalesce(s.ended_at, s.last_activity_at)
    from public.cook_session s
    join public.cook_session_recipe sr on sr.session_id = s.id and sr.dropped_at is null
   where s.household_id = %(household)s and s.state = 'stored'
),
latest as (select recipe_id, max(at) as at from moments group by recipe_id)
select r.id, r.title, r.image_url is not null as pictured, r.for_you_min as active_time_min,
       n.kcal, n.protein_g, r.freezable, null::int as missing_count, r.origin,
       r.owner_household_id is not null as own
  from latest l
  join public.recipe r on r.id = l.recipe_id
  left join public.recipe_preference p on p.household_id = %(household)s and p.recipe_id = r.id
  left join public.recipe_nutrition n on n.recipe_id = r.id
 where (r.owner_household_id = %(household)s or (r.owner_household_id is null and r.yield_servings >= 1))
   and p.kind is distinct from 'never'
   and not exists (select 1 from public.household_recipe_override o
                    where o.household_id = %(household)s and o.catalogue_recipe_id = r.id)
 order by l.at desc, r.title, r.id
 limit %(limit)s
"""
RECIPE: Final[LiteralString] = """
select r.id, r.title, r.image_url is not null as pictured, r.owner_household_id is not null as own, r.origin,
       r.yield_servings, r.servings_origin, r.freezable, r.version, p.kind as preference,
       coalesce(p.version, 0) as preference_version
  from public.recipe r
  left join public.recipe_preference p on p.recipe_id = r.id and p.household_id = %(household)s
 where r.id = %(recipe)s and (r.owner_household_id is null or r.owner_household_id = %(household)s)
"""
INGREDIENTS: Final[LiteralString] = """
select i.ordinal, i.raw_text, i.qty, i.unit, i.state, i.grams_reference, i.confidence, i.food_id,
       f.name as food_name, private.cuisiner_nom_d_un_aliment(f.name) as food_everyday_name,
       f.ciqual_subgroup, f.nutrients
  from public.recipe_ingredient i
  left join public.food f on f.id = i.food_id
 where i.recipe_id = %s
 order by i.ordinal
"""
STEPS: Final[LiteralString] = """
select s.ordinal, s.text, s.verb, s.load_type, s.duration_min, s.duration_source, s.time_origin, s.scale_rule,
       s.appliance_type, s.temperature_c, s.needs_check, s.hands_min,
       h.minutes as household_minutes, h.origin as household_origin, h.learned_from,
       array(select b.ordinal
               from public.recipe_step_dependency d
               join public.recipe_step b on b.id = d.before_id and b.recipe_id = s.recipe_id
              where d.after_id = s.id
              order by b.ordinal) as depends_on
  from public.recipe_step s
  left join public.household_step_duration h on h.recipe_step_id = s.id and h.household_id = %(household)s
 where s.recipe_id = %(recipe)s
 order by s.ordinal
"""

INTROUVABLE: Final = Probleme(404, "recette_introuvable", "Cette recette n'existe pas.")
SANS_PARTS: Final = Probleme(
    422,
    "recette_sans_parts",
    "Cette recette n'écrit pas ses parts : elle ne se lit que telle qu'elle est écrite.",
)

PREFER: Final[LiteralString] = "select public.cuisiner_prefere_une_recette(%s, %s, %s) as result"
DELETE: Final[LiteralString] = "select public.cuisiner_supprime_une_recette(%s, %s) as result"
# Les refus que la base rend ; tout autre statut que `ok` ou `version_perimee` est une faute de programmation.
REFUSALS: Final[dict[str, Probleme]] = {
    "aucun_foyer": Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER),
    "recette_introuvable": INTROUVABLE,
    "recette_du_catalogue": Probleme(
        403,
        "recette_du_catalogue",
        "Une recette du catalogue ne se supprime pas : « Plus jamais » la retire de ta liste.",
    ),
    "deja_cuisinee": Probleme(
        409,
        "recette_deja_cuisinee",
        "Cette recette a déjà été cuisinée : « Plus jamais » la retire de ta liste sans effacer ce que tu en "
        "as fait.",
    ),
    "au_menu": Probleme(
        409,
        "recette_au_menu",
        "Cette recette est au menu d'une session qui n'a pas commencé : retire-la du menu, puis supprime-la.",
    ),
}

LUE: Final[dict[int | str, dict[str, Any]]] = {
    200: {"headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}},
    304: REPONSE_304,
}


class Filter(StrEnum):
    QUICK = "quick"
    PROTEIN = "protein"
    FREEZABLE = "freezable"
    WITH_FRIDGE = "with_fridge"
    NEVER_COOKED = "never_cooked"
    LIKED = "liked"
    MINE = "mine"


def _provenance(own: bool, origin: str) -> Provenance:
    if not own:
        return "catalogue"
    return "invented" if origin == "generee" else "added"


def _rounded(value: Decimal | None, quantum: Decimal) -> Decimal | None:
    return None if value is None else value.quantize(quantum, ROUND_HALF_UP)


def _item(row: Mapping[str, Any]) -> RecipeItem:
    active, kcal, protein = (
        _rounded(row["active_time_min"], WHOLE),
        _rounded(row["kcal"], WHOLE),
        _rounded(row["protein_g"], TENTH),
    )
    return RecipeItem(
        id=row["id"],
        title=row["title"],
        image_id=row["id"] if row["pictured"] else None,
        active_min=None if active is None else int(active),
        kcal=None if kcal is None else int(kcal),
        protein_g=None if protein is None else float(protein),
        freezable=row["freezable"],
        missing_count=row["missing_count"],
        provenance=_provenance(row["own"], row["origin"]),
    )


def _position(row: Mapping[str, Any], *, search: bool) -> Position:
    if search:
        return SearchPosition(row["relevance"], row["sort_title"], row["id"])
    return ListPosition(row["bucket"], row["untimed"], row["sort_time"], row["sort_title"], row["id"])


def _after(position: Position | None) -> dict[str, Any]:
    after: dict[str, Any] = dict.fromkeys(("after", "bucket", "untimed", "time", "relevance", "title"))
    match position:
        case ListPosition():
            after |= {
                "bucket": position.bucket,
                "untimed": position.untimed,
                "time": position.time,
                "title": position.title,
                "after": position.id,
            }
        case SearchPosition():
            after |= {"relevance": position.relevance, "title": position.title, "after": position.id}
    return after


@router.get(
    "",
    operation_id="list_recipes",
    summary="Les recettes du foyer",
    description=(
        "Le catalogue (sauf ce que le foyer a remplacé) et les recettes du foyer ; « Plus jamais » en sort, "
        "sauf avec `mine`, qui la garde même venue du catalogue. `q` cherche chaque mot, sans accent ni "
        "casse, dans le titre ou les ingrédients, et au singulier un mot qui finit par s ou x (« oeufs » "
        "trouve « 1 oeuf ») ; l'ordre est alors le nombre de mots trouvés dans le titre, puis le titre. "
        "Sans `q` : les aimées, "
        "puis les jamais essayées, puis le reste ; par temps actif (inconnu à la fin), puis titre. Les "
        "filtres se cumulent. Dix recettes par page au plus."
    ),
    response_model=Page[RecipeItem],
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**LUE, **reponses_erreur(400, 403, 412, 422)},
)
async def list_recipes(
    request: Request,
    member: PersonneDuFoyer,
    q: Annotated[
        str | None,
        Query(
            max_length=list_cursor.QUERY_MAX_LENGTH,
            pattern=TYPED_TEXT,
            description="Les mots cherchés ; vide : pas de recherche.",
        ),
    ] = None,
    filters: Annotated[
        list[Filter] | None, Query(description="Répétable : `filters=quick&filters=mine`.")
    ] = None,
    cursor: Annotated[str | None, Query(description="Curseur opaque rendu par la page précédente.")] = None,
    limit: Annotated[
        int, Query(ge=1, le=PAGE_MAX, description="De 1 à 10 recettes (10 par défaut).")
    ] = PAGE_MAX,
) -> Response:
    query = " ".join((q or "").split()) or None
    search = query is not None
    try:
        position = None if cursor is None else list_cursor.decode(cursor, search=search)
    except CurseurInvalide as error:
        raise curseur_invalide() from error
    await member.personne.curseur.execute(
        LIST,
        {"query": query, "filters": sorted(set(filters or ())), "limit": limit} | _after(position),
    )
    rows = await member.personne.curseur.fetchall()
    next_cursor = (
        list_cursor.encode(_position(rows[-1], search=search)) if rows and rows[-1]["has_more"] else None
    )
    page = Page[RecipeItem](items=[_item(row) for row in rows], next_cursor=next_cursor)
    body = page.model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


def _ingredient(row: Mapping[str, Any], factor: Fraction, state: LineState) -> SheetIngredient:
    quantity = row["qty"]
    return SheetIngredient(
        rank=row["ordinal"],
        text=row["raw_text"],
        name=read_line(row["raw_text"]).name,
        quantity=None if quantity is None else float(scaled_quantity(quantity, factor)),
        unit=row["unit"],
        state=state,
        # Un aliment supposé ne se nomme pas : la ligne écrite le dit mieux qu'un aliment peut-être faux.
        food=None
        if row["food_id"] is None or state is LineState.TO_CONFIRM
        else LineFood(id=row["food_id"], name=row["food_name"], everyday_name=row["food_everyday_name"]),
    )


def weight_of(row: Mapping[str, Any]) -> Weight:
    """Le poids d'une ligne lue par `INGREDIENTS`, ou de la même ligne gelée dans l'instantané du dressage."""
    derived = catalogue_weight(
        food_id=row["food_id"],
        subgroup=row["ciqual_subgroup"],
        quantity=row["qty"],
        unit=row["unit"],
        grams_reference=row["grams_reference"],
        confidence=UNSCORED if row["confidence"] is None else row["confidence"],
    )
    return stored_or_derived(None if row["state"] is None else LineState(row["state"]), derived)


def _sheet_step(row: Mapping[str, Any], meanwhile: bool) -> SheetStep:
    return SheetStep(
        rank=row["ordinal"],
        nature=nature_from_load_type(row["load_type"]),
        minutes=row["duration_min"] if row["household_minutes"] is None else row["household_minutes"],
        scale_rule=None if row["scale_rule"] is None else ScaleRule(row["scale_rule"]),
        depends_on=tuple(row["depends_on"]),
        verb=row["verb"],
        appliance=row["appliance_type"],
        hands_minutes=row["hands_min"],
        meanwhile=meanwhile,
    )


def _step(row: Mapping[str, Any], step: SheetStep, factor: Fraction) -> RecipeStep:
    origin = row["household_origin"] or row["time_origin"]
    return RecipeStep(
        rank=step.rank,
        text=row["text"],
        nature=step.nature,
        minutes=step_minutes(step, factor),
        hands_minutes=hands_minutes(step, factor),
        time_origin=(
            time_origin_from_duration_source(row["duration_source"]) if origin is None else TimeOrigin(origin)
        ),
        appliance_type=named_appliance(row["appliance_type"]),
        temperature_c=row["temperature_c"],
        needs_check=row["needs_check"],
        learned_from=row["learned_from"],
    )


def serving_values(
    weights: Sequence[Weight], rows: Sequence[Mapping[str, Any]], servings: int
) -> nutrition.ServingValues | nutrition.UnknownValues | nutrition.NothingToWeigh:
    """Les valeurs par part des lignes lues par `INGREDIENTS` et de leurs poids : celles de la fiche, que
    `recipe_nutrition` recopie pour la liste (`ops/recalcule_les_valeurs_des_recettes.py`)."""
    return nutrition.values_per_serving(
        [
            (weight, None if row["nutrients"] is None else nutrition.per_100g(row["nutrients"]))
            for weight, row in zip(weights, rows, strict=True)
        ],
        servings,
    )


def _values(
    weights: Sequence[Weight], rows: Sequence[Mapping[str, Any]], written: int | None
) -> tuple[ServingValues | None, ValuesUnknown | None]:
    if written is None:
        return None, ValuesUnknown(reason="no_servings", count=0)
    computed = serving_values(weights, rows, written)
    match computed:
        case nutrition.UnknownValues():
            return None, ValuesUnknown(reason=computed.reason, count=computed.count)
        case nutrition.NothingToWeigh():
            return None, None
    return ServingValues.of(computed), None


# Avant `/{id}` : sinon « recent » y serait lu comme un identifiant, et refusé.
@router.get(
    "/recent",
    operation_id="list_recent_recipes",
    summary="Les dernières recettes du foyer",
    description=(
        "« Mes recettes » à l'entrée de Cuisiner : les quatre dernières recettes que le foyer a ajoutées ou "
        "cuisinées (une session rangée qui ne l'a pas laissée tomber), la dernière d'abord, puis par titre. "
        "Chacune comme dans la liste, sans `missing_count`."
    ),
    response_model=RecentRecipes,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**LUE, **reponses_erreur(403, 412)},
)
async def list_recent_recipes(request: Request, member: PersonneDuFoyer) -> Response:
    await member.personne.curseur.execute(RECENT, {"household": member.foyer, "limit": RECENT_MAX})
    rows = await member.personne.curseur.fetchall()
    body = RecentRecipes(items=[_item(row) for row in rows]).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.get(
    "/{id}",
    operation_id="get_recipe",
    summary="La fiche d'une recette, à l'échelle",
    description=(
        "Ingrédients et étapes pour `servings` parts (de 1 à 20 ; absent : les parts de la recette) : les "
        "quantités suivent les parts, chaque durée la règle de son étape ; la durée apprise ou dite par le "
        "foyer (`time_origin` `learned` ou `said`) remplace la durée écrite. Les valeurs sont par part de la "
        "recette, ou `values_unknown` dit ce qui manque pour les calculer. `422 recette_sans_parts` : la "
        "recette n'écrit pas ses parts, `servings` n'a pas de sens. Une recette d'un autre foyer, même "
        "publique, est un `404`."
    ),
    response_model=RecipeSheet,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**LUE, **reponses_erreur(403, 404, 412, 422)},
)
async def get_recipe(
    request: Request,
    member: PersonneDuFoyer,
    recipe_id: Annotated[UUID, Path(alias="id")],
    servings: Annotated[int | None, Query(ge=1, le=SERVINGS_MAX, description="De 1 à 20 parts.")] = None,
) -> Response:
    curseur = member.personne.curseur
    await curseur.execute(RECIPE, {"recipe": recipe_id, "household": member.foyer})
    recipe = await curseur.fetchone()
    if recipe is None:
        raise INTROUVABLE
    written = recipe["yield_servings"]
    if written is None and servings is not None:
        raise SANS_PARTS
    chosen = servings or written
    factor = Fraction(1) if written is None else scale_factor(servings=chosen, recipe_servings=written)
    await curseur.execute(INGREDIENTS, (recipe_id,))
    ingredient_rows = await curseur.fetchall()
    await curseur.execute(STEPS, {"recipe": recipe_id, "household": member.foyer})
    step_rows = await curseur.fetchall()

    weights = [weight_of(row) for row in ingredient_rows]
    values, values_unknown = _values(weights, ingredient_rows, written)
    meanwhile = meanwhile_steps([row["text"] for row in step_rows])
    steps = [_sheet_step(row, during) for row, during in zip(step_rows, meanwhile, strict=True)]
    times = recipe_times(steps, factor)
    sheet = RecipeSheet(
        id=recipe["id"],
        title=recipe["title"],
        image_id=recipe["id"] if recipe["pictured"] else None,
        provenance=_provenance(recipe["own"], recipe["origin"]),
        version=recipe["version"],
        servings=chosen,
        recipe_servings=written,
        servings_origin=recipe["servings_origin"],
        freezable=recipe["freezable"],
        preference=Preference(kind=recipe["preference"], version=recipe["preference_version"]),
        times=RecipeTimes(for_you=times.for_you, in_all=times.in_all),
        ingredients=[
            _ingredient(row, factor, weight.state)
            for row, weight in zip(ingredient_rows, weights, strict=True)
        ],
        steps=[_step(row, step, factor) for row, step in zip(step_rows, steps, strict=True)],
        values=values,
        values_unknown=values_unknown,
    )
    body = sheet.model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


async def _call(member: MembreDuFoyer, query: LiteralString, parameters: tuple[Any, ...]) -> dict[str, Any]:
    curseur = member.personne.curseur
    await curseur.execute(query, parameters)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    status = result["status"]
    if status in REFUSALS:
        raise REFUSALS[status]
    if status not in {"ok", "version_perimee"}:
        msg = f"Statut inattendu de la base : {status}."
        raise RuntimeError(msg)
    return result


@router.put(
    "/{id}/preference",
    operation_id="set_recipe_preference",
    summary="« On aime », « Plus jamais », ou ni l'un ni l'autre",
    description=(
        "Un goût du foyer : `never` retire la recette de la liste, `null` défait ce qui est posé. "
        '`If-Match: "v<version>"` porte la version lue sur la fiche (`"v0"` tant que rien n\'est posé) ; '
        "version périmée : `412` avec la préférence à jour (`current`). Redemander ce qui est déjà posé "
        "rend `200` quelle que soit la version : la réponse perdue d'un premier envoi se rejoue."
    ),
    response_model=Preference,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        412: {"model": StalePreference, "description": "La préférence a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 422, 428),
    },
)
async def set_recipe_preference(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    recipe_id: Annotated[UUID, Path(alias="id")],
    change: PreferenceChange,
) -> Preference:
    version = exige_une_version(request)
    result = await _call(member, PREFER, (recipe_id, change.kind, version))
    preference = Preference(kind=result["kind"], version=result["version"])
    etag = etag_de_version(preference.version)
    if result["status"] == "version_perimee":
        raise Probleme(
            412,
            "precondition_echouee",
            "Ce choix a changé depuis que tu as lu la recette : relis-la avant de réessayer.",
            headers={"ETag": etag},
            extensions={"current": preference.model_dump(mode="json")},
        )
    response.headers["ETag"] = etag
    return preference


@router.delete(
    "/{id}",
    operation_id="delete_recipe",
    summary="Supprimer une recette du foyer",
    description=(
        "Seulement une recette du foyer que rien n'a cuisinée : ni session lancée qui l'avait au menu au "
        "départ, ni portion, ni cycle ne la nomme ; une session annulée ou un menu dont elle a été retirée "
        'avant le départ ne la retient pas. `If-Match: "v<version>"` porte la `version` lue sur la fiche ; '
        "version périmée : `412`. `403 recette_du_catalogue` pour une recette du catalogue ; "
        "`409 recette_deja_cuisinee` si elle a été cuisinée (« Plus jamais » la retire de la liste) ; "
        "`409 recette_au_menu` si elle est au menu d'une session qui n'a pas commencé (la retirer du menu "
        "d'abord). Une copie supprimée rend la recette du catalogue qu'elle remplaçait. Rejouer rend `404`."
    ),
    status_code=204,
    response_class=Response,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        204: {"description": "La recette est supprimée."},
        **reponses_erreur(400, 403, 404, 409, 412, 422, 428),
    },
)
async def delete_recipe(
    request: Request, member: PersonneDuFoyer, recipe_id: Annotated[UUID, Path(alias="id")]
) -> Response:
    version = exige_une_version(request)
    result = await _call(member, DELETE, (recipe_id, version))
    if result["status"] == "version_perimee":
        raise Probleme(
            412,
            "precondition_echouee",
            "Cette recette a changé depuis que tu l'as lue : relis-la avant de la supprimer.",
            headers={"ETag": etag_de_version(result["version"])},
        )
    return Response(status_code=204)
