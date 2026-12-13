"""`/api/v1/recipe-drafts/{id}` : lire un brouillon de recette, l'écrire à la main.

Spec Cuisiner § 8.2 à § 8.4.

Le brouillon est à la personne qui l'a ouvert, dans son foyer : la RLS le cache à tout autre, membre du même
foyer compris, et à elle-même une fois échu. Il ne garde que ce qui a été dit (`DraftContent`) ; chaque
lecture recalcule les états, les poids, les valeurs et les questions avec les référentiels et ce que le foyer
a appris.

Écrire, c'est remplacer le brouillon entier (`PUT`) : sans `If-Match`, « L'écrire moi-même » en ouvre un ;
avec, la personne corrige celui qu'elle a lu. Une ligne ou une étape gardée sous son identifiant garde ce que
seul le serveur sait d'elle (le doute de la reconnaissance, ce qu'elle cuit, l'origine de sa durée) tant que
la personne ne change pas ce qui le fonde. La réponse est un accusé : une route idempotente garde sa réponse,
et un brouillon entier passe ce qu'elle peut garder.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_contenu,
    etag_de_version,
    exige_une_version,
    repond_ou_304,
)
from popote_api.domain.recipes import nutrition
from popote_api.domain.recipes.draft import Assessment, Line, Step, assess
from popote_api.domain.recipes.durations import TimeOrigin
from popote_api.domain.recipes.plausibility import CheckCode
from popote_api.domain.recipes.quantity import Container, Food, HouseholdWeights, Weight, container_of
from popote_api.domain.recipes.questions import Question, QuestionKind, ServingsOrigin
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.recipe_drafts import (
    CONTAINER_CHOICES,
    DURATION_CHOICES,
    SERVINGS_CHOICES,
    SPOON,
    ConfirmFoodQuestion,
    ContainerWeightQuestion,
    DraftContent,
    DraftEdit,
    DraftIngredient,
    DraftQuestion,
    DraftStep,
    DraftVersion,
    DurationQuestion,
    FailedContent,
    FailedDraft,
    IngredientEdit,
    KeptDraft,
    MeasureWeightQuestion,
    Missing,
    PieceWeightQuestion,
    QuantityChoice,
    QuantityQuestion,
    ReadingDraft,
    ReadyDraft,
    RecipeDraft,
    ServingsQuestion,
    StepEdit,
    StoredIngredient,
    StoredStep,
    VerifyStepQuestion,
)
from popote_api.schemas.recipes import IngredientFood, ServingValues, ValuesUnknown
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/recipe-drafts", tags=["cuisiner"], route_class=RouteIdempotente)

DRAFT: Final[LiteralString] = """
select id, state, source_kind, version, content, kept_recipe_id
  from public.recipe_draft
 where id = %s and expires_at > public.maintenant()
"""
FOODS: Final[LiteralString] = """
select f.id, f.name, f.ciqual_subgroup, f.nutrients, d.grams_per_ml,
       (select w.grams from public.unit_weight w
         where w.food_id = f.id order by w.confidence desc, w.id limit 1) as reference_piece_grams,
       coalesce(
         (select h.grams from public.household_declared_weight h
           where h.household_id = %(household)s and h.food_id = f.id),
         (select u.grams from public.household_unit_weight u
           where u.household_id = %(household)s and u.food_id = f.id and u.actif
           order by u.observations desc, u.unit_label limit 1)) as household_piece_grams
  from public.food f
  left join public.density d on d.food_id = f.id
 where f.id = any(%(foods)s::uuid[])
"""
CONTAINERS: Final[LiteralString] = """
select food_id, container, grams from public.household_container_weight
 where household_id = %(household)s and food_id = any(%(foods)s::uuid[])
"""
MEASURES: Final[LiteralString] = """
select unit_label, ciqual_subgroup, grams
  from public.unit_conversion
 where unit_label = any(%(units)s::text[])
"""
OPEN: Final[LiteralString] = "select public.cuisiner_ouvre_un_brouillon(%s, 'manual') as result"
WRITE: Final[LiteralString] = (
    "select public.cuisiner_ecrit_un_brouillon(%s, %s, 'ready', %s::jsonb) as result"
)

INTROUVABLE: Final = Probleme(404, "brouillon_introuvable", "Ce brouillon n'existe pas, ou plus.")
GARDE: Final = Probleme(409, "brouillon_garde", "Cette recette est déjà gardée : corrige-la depuis sa fiche.")
NON_LU: Final = Probleme(
    409, "brouillon_non_lu", "Ce brouillon n'est pas encore lu : attends la lecture, ou relance-la."
)
IDENTIFIANT_PRIS: Final = Probleme(409, "identifiant_pris", "Cet identifiant de brouillon est déjà pris.")
EXISTE_DEJA: Final = Probleme(
    428,
    "precondition_requise",
    "Ce brouillon existe déjà : envoie If-Match avec la version que tu as lue pour le remplacer.",
)
QUANTITY_CHOICES: Final = (QuantityChoice(quantity=1, unit=SPOON), QuantityChoice(quantity=2, unit=SPOON))

LUE: Final[dict[int | str, dict[str, Any]]] = {
    200: {"headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}},
    304: REPONSE_304,
}
ECRITE: Final[dict[str, Any]] = {
    "headers": {
        "ETag": {"description": 'La nouvelle version : `"v<version>"`.', "schema": {"type": "string"}}
    }
}

DraftId = Annotated[UUID, Path(alias="id", description="Choisi par le client à l'ouverture.")]


class References:
    """Les aliments nommés par un brouillon et ce que le foyer en a appris."""

    def __init__(
        self,
        foods: Mapping[UUID, Mapping[str, Any]],
        containers: Sequence[Mapping[str, Any]],
        measures: Sequence[Mapping[str, Any]],
    ) -> None:
        self.names = {food_id: row["name"] for food_id, row in foods.items()}
        self.foods = {
            food_id: Food(
                id=food_id,
                subgroup=row["ciqual_subgroup"],
                grams_per_ml=row["grams_per_ml"],
                reference_piece_grams=row["reference_piece_grams"],
            )
            for food_id, row in foods.items()
        }
        self.nutrients = {
            food_id: nutrition.per_100g(row["nutrients"])
            for food_id, row in foods.items()
            if row["nutrients"] is not None
        }
        self.household = HouseholdWeights(
            piece_grams={
                food_id: row["household_piece_grams"]
                for food_id, row in foods.items()
                if row["household_piece_grams"] is not None
            },
            container_grams={
                (row["food_id"], Container(row["container"])): row["grams"] for row in containers
            },
        )
        self.measures = {(row["unit_label"], row["ciqual_subgroup"]): row["grams"] for row in measures}

    def named(self, food_id: UUID | None) -> IngredientFood | None:
        name = None if food_id is None else self.names.get(food_id)
        return None if food_id is None or name is None else IngredientFood(id=food_id, name=name)


async def load_references(cursor: Curseur, household: UUID, content: DraftContent) -> References:
    foods = sorted(
        {line.food_id for line in content.ingredients if line.food_id is not None}
        | {candidate for line in content.ingredients for candidate in line.candidates}
    )
    units = sorted({line.unit for line in content.ingredients if line.unit is not None})
    parameters = {"household": household, "foods": foods, "units": units}
    await cursor.execute(FOODS, parameters)
    food_rows = {row["id"]: row for row in await cursor.fetchall()}
    await cursor.execute(CONTAINERS, parameters)
    containers = await cursor.fetchall()
    await cursor.execute(MEASURES, parameters)
    return References(food_rows, containers, await cursor.fetchall())


def assess_content(content: DraftContent, references: References) -> Assessment:
    return assess(
        servings=content.servings,
        servings_origin=content.servings_origin,
        lines=[
            Line(
                id=line.id,
                quantity=None if line.quantity is None else Decimal(str(line.quantity)),
                unit=line.unit,
                food=None if line.food_id is None else references.foods.get(line.food_id),
                confidence=Decimal(str(line.confidence)),
                counted=line.counted,
            )
            for line in content.ingredients
        ],
        steps=[
            Step(
                id=step.id,
                minutes=step.minutes,
                appliance=step.appliance_type,
                temperature_c=step.temperature_c,
                cooks=step.cooks,
                verified=step.verified,
            )
            for step in content.steps
        ],
        nutrients=references.nutrients,
        measures=references.measures,
        household=references.household,
    )


def _question(
    question: Question,
    content: DraftContent,
    checks: Mapping[UUID, Sequence[CheckCode]],
    references: References,
) -> DraftQuestion:
    if question.kind is QuestionKind.SERVINGS:
        return ServingsQuestion(id=question.id, choices=list(SERVINGS_CHOICES))
    subject = question.subject
    assert subject is not None  # noqa: S101  # toute autre question nomme sa ligne ou son étape
    match question.kind:
        case QuestionKind.DURATION:
            return DurationQuestion(id=question.id, step_id=subject, choices=list(DURATION_CHOICES))
        case QuestionKind.VERIFY_STEP:
            return VerifyStepQuestion(id=question.id, step_id=subject, checks=list(checks[subject]))
    line = next(line for line in content.ingredients if line.id == subject)
    match question.kind:
        case QuestionKind.CONFIRM_FOOD:
            candidates = (references.named(candidate) for candidate in line.candidates)
            return ConfirmFoodQuestion(
                id=question.id,
                ingredient_id=subject,
                choices=[candidate for candidate in candidates if candidate is not None],
            )
        case QuestionKind.QUANTITY:
            return QuantityQuestion(id=question.id, ingredient_id=subject, choices=list(QUANTITY_CHOICES))
        case QuestionKind.MEASURE_WEIGHT:
            return MeasureWeightQuestion(id=question.id, ingredient_id=subject)
    # Un poids ne se demande que pour une ligne reconnue avec assez de confiance : l'aliment est connu.
    food = references.named(line.food_id)
    container = container_of(line.unit)
    assert food is not None  # noqa: S101
    if container is None:
        return PieceWeightQuestion(id=question.id, ingredient_id=subject, food=food)
    return ContainerWeightQuestion(
        id=question.id, ingredient_id=subject, food=food, container=container, choices=list(CONTAINER_CHOICES)
    )


def _values(values: nutrition.ServingValues | nutrition.UnknownValues | None) -> dict[str, Any]:
    match values:
        case None:
            return {"values": None, "values_unknown": ValuesUnknown(reason="no_servings", count=0)}
        case nutrition.UnknownValues():
            return {"values": None, "values_unknown": ValuesUnknown(reason=values.reason, count=values.count)}
    return {"values": ServingValues.of(values), "values_unknown": None}


def _missing(content: DraftContent) -> list[Missing]:
    missing: list[Missing] = []
    if content.title is None:
        missing.append("title")
    if content.servings is None:
        missing.append("servings")
    if not content.ingredients and not content.steps:
        missing.append("ingredient_or_step")
    return missing


def _ingredient(line: StoredIngredient, weight: Weight, references: References) -> DraftIngredient:
    return DraftIngredient(
        id=line.id,
        text=line.text,
        quantity=line.quantity,
        unit=line.unit,
        counted=line.counted,
        state=weight.state,
        food=references.named(line.food_id),
    )


def _step(step: StoredStep, checks: Sequence[CheckCode]) -> DraftStep:
    return DraftStep(
        id=step.id,
        text=step.text,
        nature=step.nature,
        minutes=step.minutes,
        time_origin=step.time_origin,
        appliance_type=step.appliance_type,
        temperature_c=step.temperature_c,
        checks=list(checks),
    )


async def _view(
    member: MembreDuFoyer, row: Mapping[str, Any]
) -> ReadingDraft | FailedDraft | KeptDraft | ReadyDraft:
    head = {"id": row["id"], "version": row["version"], "source": row["source_kind"]}
    match row["state"]:
        case "reading":
            return ReadingDraft(**head)
        case "failed":
            return FailedDraft(**head, reason=FailedContent.model_validate(row["content"]).reason)
        case "kept":
            return KeptDraft(**head, recipe_id=row["kept_recipe_id"])
    content = DraftContent.model_validate(row["content"])
    references = await load_references(member.personne.curseur, member.foyer, content)
    assessment = assess_content(content, references)
    checks = {step.id: codes for step, codes in zip(content.steps, assessment.checks, strict=True)}
    return ReadyDraft(
        **head,
        title=content.title,
        servings=content.servings,
        servings_origin=content.servings_origin,
        ingredients=[
            _ingredient(line, weight, references)
            for line, weight in zip(content.ingredients, assessment.weights, strict=True)
        ],
        steps=[_step(step, checks[step.id]) for step in content.steps],
        **_values(assessment.values),
        questions=[_question(question, content, checks, references) for question in assessment.questions],
        missing=_missing(content),
    )


def apply_edit(read: DraftContent, edit: DraftEdit) -> DraftContent:
    """Le brouillon que la personne veut, avec ce que seul le serveur sait de ce qu'elle n'a pas changé."""
    lines = {line.id: line for line in read.ingredients}
    steps = {step.id: step for step in read.steps}
    if edit.servings == read.servings:
        servings_origin = read.servings_origin
    else:
        servings_origin = ServingsOrigin.WRITTEN if edit.servings is None else ServingsOrigin.SAID
    return DraftContent(
        title=edit.title,
        servings=edit.servings,
        servings_origin=servings_origin,
        ingredients=[_edited_ingredient(lines.get(line.id), line) for line in edit.ingredients],
        steps=[_edited_step(steps.get(step.id), step) for step in edit.steps],
    )


def _edited_ingredient(read: StoredIngredient | None, edit: IngredientEdit) -> StoredIngredient:
    # Un aliment changé est le choix de la personne : plus de doute. Un texte réécrit ne dit plus le mot lu.
    same_food = read is not None and read.food_id == edit.food_id
    return StoredIngredient(
        id=edit.id,
        text=edit.text,
        quantity=edit.quantity,
        unit=edit.unit,
        name=read.name if read is not None and read.text == edit.text else None,
        food_id=edit.food_id,
        confidence=read.confidence if read is not None and same_food else 1.0,
        candidates=read.candidates if read is not None and same_food else [],
        counted=edit.counted,
    )


def _edited_step(read: StoredStep | None, edit: StepEdit) -> StoredStep:
    said = None if edit.minutes is None else TimeOrigin.SAID
    if read is None:
        return StoredStep(
            id=edit.id,
            text=edit.text,
            nature=edit.nature,
            minutes=edit.minutes,
            time_origin=said,
            appliance_type=edit.appliance_type,
            temperature_c=edit.temperature_c,
        )
    same_minutes = read.minutes == edit.minutes
    # Relue « à vérifier », l'étape le reste tant que ce que les contrôles regardent n'a pas changé.
    same_checked = same_minutes and (read.appliance_type, read.temperature_c) == (
        edit.appliance_type,
        edit.temperature_c,
    )
    return StoredStep(
        id=edit.id,
        text=edit.text,
        nature=edit.nature,
        minutes=edit.minutes,
        time_origin=read.time_origin if same_minutes else said,
        scale_rule=read.scale_rule if read.nature == edit.nature else None,
        appliance_type=edit.appliance_type,
        temperature_c=edit.temperature_c,
        cooks=read.cooks,
        verified=read.verified and same_checked,
    )


async def _row(cursor: Curseur, draft: UUID) -> Mapping[str, Any] | None:
    await cursor.execute(DRAFT, (draft,))
    return await cursor.fetchone()


async def _result(cursor: Curseur, query: LiteralString, parameters: tuple[Any, ...]) -> dict[str, Any]:
    await cursor.execute(query, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] == "aucun_foyer":
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    return result


def _stale(version: int) -> Probleme:
    return Probleme(
        412,
        "precondition_echouee",
        "Ce brouillon a changé depuis que tu l'as lu : relis-le avant de le corriger.",
        headers={"ETag": etag_de_version(version)},
    )


def _refuse_unless_ready(state: str) -> None:
    if state == "kept":
        raise GARDE
    if state != "ready":
        raise NON_LU


async def _open(cursor: Curseur, draft: UUID) -> int:
    result = await _result(cursor, OPEN, (draft,))
    match result["status"]:
        case "ouvert":
            return int(result["version"])
        case "deja_lu" | "en_cours" | "identifiant_pris":
            # Le sien se remplace avec sa version ; celui d'un autre, la RLS le lui cache.
            raise EXISTE_DEJA if await _row(cursor, draft) is not None else IDENTIFIANT_PRIS
    msg = f"Statut inattendu de la base : {result['status']}."
    raise RuntimeError(msg)


async def _write(cursor: Curseur, draft: UUID, version: int, content: DraftContent) -> int:
    result = await _result(cursor, WRITE, (draft, version, Jsonb(content.model_dump(mode="json"))))
    match result["status"]:
        case "ok":
            return int(result["version"])
        case "version_perimee":
            raise _stale(result["version"])
        case "transition_refusee":
            _refuse_unless_ready(result["state"])
        case "brouillon_introuvable":
            raise INTROUVABLE
    msg = f"Statut inattendu de la base : {result['status']}."
    raise RuntimeError(msg)


@router.get(
    "/{id}",
    operation_id="get_recipe_draft",
    summary="Un brouillon de recette",
    description=(
        "Selon `state` : `reading` (« Je lis… »), `failed` (la lecture n'a pas abouti, `reason`), `kept` (la "
        "recette gardée), ou `ready` : le récapitulatif, recalculé à chaque lecture avec ce que le foyer a "
        "appris depuis. `questions` dit ce qui manque, dans l'ordre où le demander ; `missing`, ce qui "
        "empêche de garder. Le brouillon d'un autre, même du foyer, ou échu : `404`."
    ),
    response_model=RecipeDraft,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**LUE, **reponses_erreur(403, 404, 412, 422)},
)
async def get_recipe_draft(request: Request, member: PersonneDuFoyer, draft_id: DraftId) -> Response:
    row = await _row(member.personne.curseur, draft_id)
    if row is None:
        raise INTROUVABLE
    body = (await _view(member, row)).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.put(
    "/{id}",
    operation_id="put_recipe_draft",
    summary="Écrire un brouillon de recette",
    description=(
        "Le brouillon entier : lignes et étapes dans leur ordre ; ce qui n'y est plus est retiré. Sans "
        "`If-Match`, ouvre un brouillon écrit à la main (« L'écrire moi-même ») : `201`, aucun quota, aucun "
        'modèle ; `428` si cet identifiant est déjà à toi. Avec `If-Match: "v<version>"`, corrige le '
        "brouillon lu : version périmée `412` ; brouillon gardé `409 brouillon_garde` ; lecture en cours ou "
        "échouée `409 brouillon_non_lu`. Rend la nouvelle version ; le brouillon se relit par `GET`."
    ),
    response_model=DraftVersion,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: ECRITE,
        201: {**ECRITE, "model": DraftVersion, "description": "Le brouillon est ouvert."},
        **reponses_erreur(400, 403, 404, 409, 412, 422, 428),
    },
)
async def put_recipe_draft(
    request: Request, response: Response, member: PersonneDuFoyer, draft_id: DraftId, edit: DraftEdit
) -> DraftVersion:
    cursor = member.personne.curseur
    if request.headers.getlist("if-match"):
        expected = exige_une_version(request)
        row = await _row(cursor, draft_id)
        if row is None:
            raise INTROUVABLE
        _refuse_unless_ready(row["state"])
        if row["version"] != expected:
            raise _stale(row["version"])
        version, content = expected, apply_edit(DraftContent.model_validate(row["content"]), edit)
    else:
        version, content = await _open(cursor, draft_id), apply_edit(DraftContent(), edit)
        response.status_code = 201
        response.headers["Location"] = request.url.path
    written = await _write(cursor, draft_id, version, content)
    response.headers["ETag"] = etag_de_version(written)
    return DraftVersion(id=draft_id, version=written)
