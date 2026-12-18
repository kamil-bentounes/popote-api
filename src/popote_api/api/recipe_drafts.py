"""`/api/v1/recipe-drafts/{id}` : lire un brouillon de recette, l'écrire à la main.

Spec Cuisiner § 8.2 à § 8.4.

Le brouillon est à la personne qui l'a ouvert, dans son foyer : la RLS le cache à tout autre, membre du même
foyer compris, et à elle-même une fois échu. Il ne garde que ce qui a été dit (`DraftContent`) ; chaque
lecture recalcule les états, les poids, les valeurs et les questions avec les référentiels et ce que le foyer
a appris.

Écrire, c'est remplacer le brouillon entier (`PUT`) : sans `If-Match`, « L'écrire moi-même » en ouvre un ;
avec, la personne corrige celui qu'elle a lu. Une ligne ou une étape gardée sous son identifiant garde ce que
seul le serveur sait d'elle (le doute de la reconnaissance, ce qu'elle cuit, l'origine de sa durée) tant que
la personne ne change pas ce qui le fonde ; une ligne neuve ou réécrite sans aliment se reconnaît comme une
ligne lue. La réponse est un accusé : une route idempotente garde sa réponse, et un brouillon entier passe
ce qu'elle peut garder.

Répondre (`POST …/answers`), c'est répondre à la première question, et à elle seule : la réponse change le
brouillon ou apprend au foyer ce qu'il ne faudra plus demander (le poids d'un pot, d'une pièce, l'aliment
derrière un mot), dans la même transaction.

Un texte qui contient plusieurs recettes donne un brouillon à parties (« J'en vois deux ») : la personne les
garde ensemble ou séparées (`POST …/splits`) avant toute autre écriture. Séparées, la première reste dans le
brouillon et chacune des autres ouvre le sien, dans la même transaction : l'écriture de la version lue passe
la première, et un second appel sur cette version ne crée rien.

Garder (`POST …/keeps`), c'est écrire la recette du foyer que le brouillon décrit, telle que la relecture la
montre : ses valeurs par part seulement si elles sont connues. Un second appui rend la même recette. Une
correction (`recipe_corrections`) écrit la recette qu'elle corrige, ou la copie du foyer d'une recette du
catalogue.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict
from decimal import Decimal
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID, uuid4

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from popote_api.api.household_learning import CHOOSE_FOOD, LEARN_CONTAINER, LEARN_UNIT_WEIGHT
from popote_api.api.recipe_readings import (
    measured,
    recognition_references,
    step_reader,
    stored_ingredient,
    stored_step,
)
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
from popote_api.domain.recipes.durations import StepNature, TimeOrigin, load_type_of
from popote_api.domain.recipes.ingredient_line import read_line
from popote_api.domain.recipes.plausibility import CheckCode
from popote_api.domain.recipes.quantity import Container, Food, HouseholdWeights, Weight, container_of
from popote_api.domain.recipes.questions import Question, QuestionKind, ServingsOrigin
from popote_api.domain.recipes.reading import ReadLine, ReadRecipeStep, read_ingredient, read_steps
from popote_api.domain.recipes.step_reading import StepReader
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.recipe_drafts import (
    CONTAINER_CHOICES,
    DURATION_CHOICES,
    SERVINGS_CHOICES,
    SPOON,
    STEP_TEXT_MAX,
    Answer,
    ConfirmFoodQuestion,
    ContainerWeightQuestion,
    DraftAnswer,
    DraftContent,
    DraftEdit,
    DraftIngredient,
    DraftKeep,
    DraftPart,
    DraftQuestion,
    DraftSplit,
    DraftStep,
    DraftVersion,
    DurationQuestion,
    FailedContent,
    FailedDraft,
    FoodAnswer,
    GramsAnswer,
    IngredientEdit,
    KeepStepAnswer,
    KeptDraft,
    KeptRecipe,
    MeasureWeightQuestion,
    MinutesAnswer,
    Missing,
    NotCountedAnswer,
    PieceWeightQuestion,
    QuantityAnswer,
    QuantityChoice,
    QuantityQuestion,
    ReadingDraft,
    ReadyDraft,
    RecipeDraft,
    ServingsAnswer,
    ServingsQuestion,
    SplitDrafts,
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
OPEN: Final[LiteralString] = "select public.cuisiner_ouvre_un_brouillon(%s, %s) as result"
WRITE: Final[LiteralString] = (
    "select public.cuisiner_ecrit_un_brouillon(%s, %s, 'ready', %s::jsonb) as result"
)
KEEP: Final[LiteralString] = "select public.cuisiner_garde_une_recette(%s, %s, %s::jsonb) as result"
KEEP_CORRECTION: Final[LiteralString] = (
    "select public.cuisiner_garde_une_correction(%s, %s, %s::jsonb) as result"
)
FOOD_EXISTS: Final[LiteralString] = "select exists(select 1 from public.food where id = %s) as known"

INTROUVABLE: Final = Probleme(404, "brouillon_introuvable", "Ce brouillon n'existe pas, ou plus.")
GARDE: Final = Probleme(409, "brouillon_garde", "Cette recette est déjà gardée : corrige-la depuis sa fiche.")
NON_LU: Final = Probleme(
    409, "brouillon_non_lu", "Ce brouillon n'est pas encore lu : attends la lecture, ou relance-la."
)
SEVERAL_RECIPES: Final = Probleme(
    409,
    "plusieurs_recettes",
    "Ce texte contient plusieurs recettes : garde-les ensemble ou séparées avant d'aller plus loin.",
)
SINGLE_RECIPE: Final = Probleme(409, "une_seule_recette", "Ce brouillon ne contient qu'une recette.")
IDENTIFIANT_PRIS: Final = Probleme(409, "identifiant_pris", "Cet identifiant de brouillon est déjà pris.")
EXISTE_DEJA: Final = Probleme(
    428,
    "precondition_requise",
    "Ce brouillon existe déjà : envoie If-Match avec la version que tu as lue pour le remplacer.",
)
UNKNOWN_FOOD: Final = Probleme(404, "aliment_introuvable", "Cet aliment n'est pas dans le référentiel.")
CHANGED: Final = Probleme(
    409, "question_changee", "Cette question n'est plus la première : relis le brouillon avant de répondre."
)
WRONG_ANSWER: Final = Probleme(422, "reponse_invalide", "Cette réponse ne va pas à cette question.")
INCOMPLETE: Final = Probleme(
    409,
    "brouillon_incomplet",
    "Il manque le titre, les parts, ou un ingrédient ou une étape : complète le brouillon pour le garder.",
)
STEP_TO_VERIFY: Final = Probleme(
    409,
    "etape_a_verifier",
    "Une étape inventée est à vérifier : relis-la ou corrige-la avant de garder la recette.",
)
QUESTIONS_LEFT: Final = Probleme(
    409, "questions_restantes", "Il reste des questions : réponds-y, ou garde la recette quand même."
)
CHANGED_RECIPE: Final = Probleme(
    409,
    "recette_modifiee",
    "La recette a changé depuis que tu as commencé à la corriger : rouvre la correction depuis sa fiche.",
)
BEING_COOKED: Final = Probleme(
    409,
    "recette_en_cuisine",
    "Cette recette est en train de cuire : garde la correction une fois la session finie ou arrêtée.",
)
DELETED_RECIPE: Final = Probleme(
    409,
    "recette_supprimee",
    "Cette recette a été supprimée pendant ta correction : garde la correction comme nouvelle recette.",
)
RECIPE_STILL_THERE: Final = Probleme(
    409,
    "recette_presente",
    "Cette recette existe toujours : garde la correction en place, sans `as_new`.",
)
# Une cuillère mesure un gras, une sauce ou du sucre (« L'huile : quelle quantité ? ») ; un vrai ingrédient se
# pèse : des cuillères de lentilles ne disent rien.
_SPOONED_SUBGROUPS: Final = frozenset(
    {
        "huiles et graisses végétales",
        "huiles de poissons",
        "beurres",
        "margarines",
        "autres matières grasses",
        "sauces",
        "condiments",
        "sucres, miels et assimilés",
    }
)
# Un liquide se verse : « un peu de vin blanc » se dit en centilitres, que sa densité pèse. Le cacao en poudre
# est rangé parmi les boissons ; une poudre pèse bien moins que son volume d'eau.
_POURED_SUBGROUPS: Final = frozenset(
    {
        "eaux",
        "laits",
        "boisson alcoolisées",
        "boissons sans alcool",
        "soupes",
        "crèmes et spécialités à base de crème",
    }
)
_LIGHTEST_LIQUID_GRAMS_PER_ML: Final = Decimal("0.9")
_SPOON_CHOICES: Final = (QuantityChoice(quantity=1, unit=SPOON), QuantityChoice(quantity=2, unit=SPOON))
_CENTILITRE_CHOICES: Final = (QuantityChoice(quantity=5, unit="cl"), QuantityChoice(quantity=10, unit="cl"))
_GRAM_CHOICES: Final = (QuantityChoice(quantity=100, unit="g"), QuantityChoice(quantity=200, unit="g"))
_PIECE_CHOICES: Final = (QuantityChoice(quantity=1, unit=None), QuantityChoice(quantity=2, unit=None))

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
                grams_reference=None if line.grams_reference is None else Decimal(str(line.grams_reference)),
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
            # L'aliment de la ligne d'abord : une correction n'a que lui, sans les candidats d'une lecture.
            held = [line.food_id, *line.candidates]
            choices = (references.named(food_id) for food_id in dict.fromkeys(held))
            return ConfirmFoodQuestion(
                id=question.id,
                ingredient_id=subject,
                choices=[choice for choice in choices if choice is not None],
            )
        case QuestionKind.QUANTITY:
            recognized = None if line.food_id is None else references.foods.get(line.food_id)
            return QuantityQuestion(
                id=question.id,
                ingredient_id=subject,
                choices=quantity_choices(recognized),
            )
        case QuestionKind.MEASURE_WEIGHT:
            return MeasureWeightQuestion(id=question.id, ingredient_id=subject)
    # Un poids ne se demande que pour une ligne reconnue avec assez de confiance : l'aliment est connu.
    food = references.named(line.food_id)
    container = container_of(line.unit)
    assert food is not None  # noqa: S101
    if container is None:
        return PieceWeightQuestion(id=question.id, ingredient_id=subject, food=food)
    return ContainerWeightQuestion(
        id=question.id,
        ingredient_id=subject,
        food=food,
        container=container,
        choices=list(CONTAINER_CHOICES[container]),
    )


def quantity_choices(food: Food | None) -> list[QuantityChoice]:
    """Des cuillères pour un gras, une sauce ou du sucre ; des centilitres pour un liquide ; des pièces pour
    ce qui en a une au référentiel (un jaune d'œuf : 100 g en feraient six) ; des grammes pour le reste."""
    if food is not None and food.subgroup in _SPOONED_SUBGROUPS:
        return list(_SPOON_CHOICES)
    if (
        food is not None
        and food.subgroup in _POURED_SUBGROUPS
        and food.grams_per_ml is not None
        and food.grams_per_ml >= _LIGHTEST_LIQUID_GRAMS_PER_ML
    ):
        return list(_CENTILITRE_CHOICES)
    if food is not None and food.reference_piece_grams is not None:
        return list(_PIECE_CHOICES)
    return list(_GRAM_CHOICES)


def _values(
    values: nutrition.ServingValues | nutrition.UnknownValues | nutrition.NothingToWeigh | None,
) -> dict[str, Any]:
    match values:
        case None:
            return {"values": None, "values_unknown": ValuesUnknown(reason="no_servings", count=0)}
        case nutrition.NothingToWeigh():
            return {"values": None, "values_unknown": None}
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
        hands_minutes=step.hands_minutes,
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
        without_steps=bool(content.ingredients) and not content.steps,
        parts=[
            DraftPart(title=part.title, ingredient_ids=part.ingredient_ids, step_ids=part.step_ids)
            for part in content.parts
        ],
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


async def _recognized(cursor: Curseur, read: DraftContent, content: DraftContent) -> DraftContent:
    """Une ligne neuve ou réécrite, sans aliment choisi, se lit comme une ligne d'un texte : l'aliment reconnu
    et son doute, le nom que le foyer apprend, et la quantité écrite si les champs n'en disent rien. Une ligne
    à l'aliment choisi garde aussi la quantité que son texte écrit : « Changer l'aliment » ne la fait pas
    redemander."""
    before = {line.id: line.text for line in read.ingredients}
    written = [
        line for line in content.ingredients if line.food_id is None and before.get(line.id) != line.text
    ]
    recognized: dict[UUID, StoredIngredient] = {}
    if written:
        names = [name for line in written if (name := read_line(line.text).name)]
        foods, learned = await recognition_references(cursor, names)
        recognized = {line.id: _by_hand(line, read_ingredient(line.text, foods, learned)) for line in written}
    lines = [recognized.get(line.id) or _written_quantity(line) for line in content.ingredients]
    return content.model_copy(update={"ingredients": lines})


def _written_steps(read: DraftContent, content: DraftContent) -> set[UUID]:
    before = {step.id: step.text for step in read.steps}
    return {step.id for step in content.steps if before.get(step.id) != step.text}


async def _steps_read(cursor: Curseur, read: DraftContent, content: DraftContent) -> DraftContent:
    if not _written_steps(read, content):
        return content
    return with_written_steps_read(read, content, await step_reader(cursor))


def with_written_steps_read(read: DraftContent, content: DraftContent, reader: StepReader) -> DraftContent:
    """Une étape neuve ou réécrite se lit comme une étape d'un texte, à sa place dans la recette :
    « laisser reposer 30 minutes » dit sa durée, « cuire 45 minutes » après un préchauffage cuit au four. Ce
    que la personne y a mis elle-même l'emporte ; ce qu'elle a laissé vide ou tel qu'il était lu suit le
    texte, qui a pu changer."""
    content = _without_gestureless_steps(read, content, reader)
    before = {step.id: step for step in read.steps}
    as_read = _as_read(read, reader)
    written = _written_steps(read, content)
    readings = read_steps([step.text for step in content.steps], reader, content.servings)
    steps = [
        _read_by_hand(before.get(step.id), as_read.get(step.id), step, reading)
        if step.id in written
        else step
        for step, reading in zip(content.steps, readings, strict=True)
    ]
    return content.model_copy(update={"steps": steps})


def _without_gestureless_steps(read: DraftContent, content: DraftContent, reader: StepReader) -> DraftContent:
    """Une phrase sans geste écrite en étape n'en est pas une : gardée, elle demanderait sa durée et ôterait
    son temps à la recette. Elle rejoint l'étape d'avant, dont elle dit souvent la cuisson (« Laissez à
    découvert ») : ce que la personne a écrit ne disparaît pas. Elle quitte le brouillon, comme d'un texte
    lu, quand aucune étape ne la précède, que l'étape d'avant n'en serait plus une (« Bon appétit ! ») ou
    dépasserait la longueur d'une étape."""
    written = _written_steps(read, content)
    steps: list[StoredStep] = []
    for step in content.steps:
        if step.id not in written or not reader.says_no_gesture(step.text):
            steps.append(step)
            continue
        if not steps:
            continue
        joined = _joined(steps[-1].text, step.text)
        if len(joined) <= STEP_TEXT_MAX and not reader.says_no_gesture(joined):
            steps[-1] = steps[-1].model_copy(update={"text": joined})
    return content.model_copy(update={"steps": steps})


def _joined(text: str, sentence: str) -> str:
    stripped = text.rstrip()
    return f"{stripped}{'' if stripped.endswith(_SENTENCE_ENDS) else '.'} {sentence.strip()}"


def _as_read(read: DraftContent, reader: StepReader) -> dict[UUID, StoredStep]:
    """Chaque étape telle que son texte d'avant se lit, à sa place dans la recette."""
    readings = read_steps([step.text for step in read.steps], reader, read.servings)
    return {
        step.id: stored_step(reading, step.id)
        for step, reading in zip(read.steps, readings, strict=True)
        if reading is not None
    }


def _read_by_hand(
    before: StoredStep | None, as_read: StoredStep | None, step: StoredStep, read: ReadRecipeStep | None
) -> StoredStep:
    if read is None:
        # Sans geste, l'étape n'a plus de verbe : l'ancien dirait un préchauffage qu'elle ne fait plus.
        return step.model_copy(update={"verb": None})
    text = stored_step(read, step.id)
    # La durée porte son origine (`time_origin`) ; une nature, un appareil ou une température non : égaux à
    # ceux d'avant, ils peuvent avoir été choisis. Seuls ceux que l'ancien texte lit suivent le nouveau.
    left_as_read = {"minutes": getattr(before, "minutes", None)} | {
        field: getattr(as_read, field, None) for field in _CHOSEN_FIELDS
    }
    taken = {
        field: said
        for field in _READ_FIELDS
        if (said := getattr(text, field)) is not None and getattr(step, field) in {None, left_as_read[field]}
    }
    # Une durée dite ne cède qu'à une durée que le nouveau texte écrit, pas à une estimation.
    if step.time_origin is TimeOrigin.SAID and text.time_origin is not TimeOrigin.WRITTEN:
        taken.pop("minutes", None)
    if "minutes" in taken:
        taken["time_origin"] = text.time_origin
    nature = taken.get("nature", step.nature)
    return step.model_copy(
        update=taken
        | {
            "scale_rule": step.scale_rule if nature == step.nature else None,
            "hands_minutes": text.hands_minutes if nature is StepNature.ALONE else None,
            "verb": text.verb,
            "cooks": text.cooks,
            "verified": step.verified
            and _CHECKED_FIELDS.isdisjoint(
                field for field, value in taken.items() if value != getattr(step, field)
            ),
        }
    )


_SENTENCE_ENDS: Final = (".", "!", "?", "…", ":")
_CHOSEN_FIELDS: Final = ("nature", "appliance_type", "temperature_c")
_READ_FIELDS: Final = ("minutes", *_CHOSEN_FIELDS)
# Ce que les contrôles regardent : une étape relue « à vérifier » le reste tant qu'ils n'ont pas changé.
_CHECKED_FIELDS: Final = frozenset({"minutes", "appliance_type", "temperature_c"})


def _written_quantity(line: StoredIngredient) -> StoredIngredient:
    if line.quantity is not None or line.unit is not None:
        return line
    parsed = read_line(line.text)
    quantity, unit = measured(parsed.quantity, parsed.unit)
    return line if quantity is None else line.model_copy(update={"quantity": quantity, "unit": unit})


async def _learn_chosen_foods(cursor: Curseur, read: DraftContent, edit: DraftEdit) -> None:
    """« Changer l'aliment » est un choix, comme la réponse à « lequel de ces aliments ? » : le foyer apprend
    le mot de la ligne, pour ne plus le lui demander (spec § 4.4). Un aliment que le référentiel n'a pas ne
    s'apprend pas : la ligne le perd en étant gardée."""
    before = {line.id: line.food_id for line in read.ingredients}
    for line in edit.ingredients:
        if line.food_id is None or before.get(line.id) == line.food_id:
            continue
        if not (name := read_line(line.text).name):
            continue
        result = await _result(cursor, CHOOSE_FOOD, (name, line.food_id))
        # `parametre_invalide` : un mot que `nom_comparable` vide, ou trop long pour être rangé.
        if result["status"] not in {"ok", "aliment_introuvable", "parametre_invalide"}:
            msg = f"Statut inattendu de la base : {result['status']}."
            raise RuntimeError(msg)


def _by_hand(line: StoredIngredient, read: ReadLine | None) -> StoredIngredient:
    if read is None:
        return line
    said = line.quantity is not None or line.unit is not None
    fields = {"quantity": line.quantity, "unit": line.unit} if said else {}
    return stored_ingredient(read, line.id).model_copy(update={"counted": line.counted, **fields})


def separate(content: DraftContent) -> list[DraftContent]:
    """Un brouillon par partie (« Séparées ») : ses lignes et ses étapes dans l'ordre de la recette, et les
    parts de la recette entière."""
    return [
        DraftContent(
            title=part.title,
            servings=content.servings,
            servings_origin=content.servings_origin,
            ingredients=[line for line in content.ingredients if line.id in part.ingredient_ids],
            steps=[step for step in content.steps if step.id in part.step_ids],
        )
        for part in content.parts
    ]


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
        grams_reference=read.grams_reference if read is not None and _weighs_the_same(read, edit) else None,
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
        verb=read.verb,
        cooks=read.cooks,
        verified=read.verified and same_checked,
        # Un texte réécrit se relit, gestes compris (`with_written_steps_read`).
        hands_minutes=read.hands_minutes
        if read.text == edit.text and edit.nature is StepNature.ALONE
        else None,
    )


def apply_answer(content: DraftContent, question: Question, answer: Answer) -> DraftContent:
    """Le brouillon une fois la question répondue. Le poids d'un contenant ou d'une pièce ne s'y écrit pas :
    le foyer l'apprend, et le brouillon se relit avec."""
    subject = question.subject
    match question.kind, answer:
        case QuestionKind.SERVINGS, ServingsAnswer(servings=servings):
            return content.model_copy(update={"servings": servings, "servings_origin": ServingsOrigin.SAID})
        case QuestionKind.CONFIRM_FOOD, FoodAnswer(food_id=food_id):
            return _changed_line(content, subject, food_id=food_id, confidence=1.0, candidates=[])
        case QuestionKind.CONTAINER_WEIGHT | QuestionKind.PIECE_WEIGHT, GramsAnswer():
            return content
        case QuestionKind.MEASURE_WEIGHT, GramsAnswer(grams=grams):
            # « 1 verre » reste écrit : la recette garde la mesure, et le poids dit pour elle.
            return _changed_line(content, subject, grams_reference=grams)
        case QuestionKind.QUANTITY, QuantityAnswer(quantity=quantity, unit=unit):
            return _changed_line(content, subject, quantity=quantity, unit=unit)
        case QuestionKind.QUANTITY, NotCountedAnswer():
            return _changed_line(content, subject, counted=False)
        case QuestionKind.DURATION, MinutesAnswer(minutes=minutes):
            return _changed_step(content, subject, minutes=minutes, time_origin=TimeOrigin.SAID)
        case QuestionKind.VERIFY_STEP, KeepStepAnswer():
            return _changed_step(content, subject, verified=True)
    raise WRONG_ANSWER


def _changed_line(content: DraftContent, line_id: UUID | None, **changes: object) -> DraftContent:
    lines = [
        _changed_ingredient(line, changes) if line.id == line_id else line for line in content.ingredients
    ]
    return content.model_copy(update={"ingredients": lines})


def _changed_ingredient(line: StoredIngredient, changes: Mapping[str, object]) -> StoredIngredient:
    changed = line.model_copy(update=changes)
    if _weighs_the_same(line, changed):
        return changed
    return changed.model_copy(update={"grams_reference": None})


def _weighs_the_same(read: StoredIngredient, line: StoredIngredient | IngredientEdit) -> bool:
    """Les grammes que la recette corrigée donnait à une ligne valent tant qu'elle dit la même quantité du
    même aliment."""
    return (read.quantity, read.unit, read.food_id) == (line.quantity, line.unit, line.food_id)


def _changed_step(content: DraftContent, step_id: UUID | None, **changes: object) -> DraftContent:
    steps = [step.model_copy(update=changes) if step.id == step_id else step for step in content.steps]
    return content.model_copy(update={"steps": steps})


async def _teach(cursor: Curseur, content: DraftContent, question: Question, answer: Answer) -> None:
    """Ce que la réponse apprend au foyer, pour ne plus le lui demander (spec § 4.4)."""
    line = next((line for line in content.ingredients if line.id == question.subject), None)
    parameters: tuple[object, ...]
    match question.kind, answer, line:
        case QuestionKind.CONFIRM_FOOD, FoodAnswer(food_id=food_id), StoredIngredient(name=str(name)):
            query, parameters = CHOOSE_FOOD, (name, food_id)
        case QuestionKind.CONFIRM_FOOD, FoodAnswer(food_id=food_id), _:
            await cursor.execute(FOOD_EXISTS, (food_id,))
            known = await cursor.fetchone()
            if known is None or not known["known"]:
                raise UNKNOWN_FOOD
            return
        case QuestionKind.CONTAINER_WEIGHT, GramsAnswer(grams=grams), StoredIngredient(
            food_id=food_id, unit=unit
        ):
            container = container_of(unit)
            assert container is not None  # noqa: S101  # la question ne se pose que pour un contenant
            query, parameters = LEARN_CONTAINER, (food_id, container.value, grams)
        case QuestionKind.PIECE_WEIGHT, GramsAnswer(grams=grams), StoredIngredient(food_id=food_id):
            query, parameters = LEARN_UNIT_WEIGHT, (food_id, grams)
        case _:
            return
    result = await _result(cursor, query, parameters)
    match result["status"]:
        case "ok":
            return
        case "aliment_introuvable":
            raise UNKNOWN_FOOD
        case "parametre_invalide" if query == CHOOSE_FOOD:
            # Un mot que `nom_comparable` vide, ou trop long pour être rangé : le choix vaut pour sa ligne.
            return
    msg = f"Statut inattendu de la base : {result['status']}."
    raise RuntimeError(msg)


def recipe_to_keep(
    content: DraftContent,
    assessment: Assessment,
    *,
    known_foods: Collection[UUID],
    invented: bool,
    force: bool,
) -> dict[str, Any]:
    """La recette qu'écrit `cuisiner_garde_une_recette`, ou le refus de garder (spec § 8.3, § 8.6).

    `known_foods` : les aliments que le référentiel a encore ; un autre ne s'écrit pas, la ligne garde son
    texte.
    """
    if _missing(content):
        raise INCOMPLETE
    if invented and any(assessment.checks):
        raise STEP_TO_VERIFY
    if assessment.questions and not force:
        raise QUESTIONS_LEFT
    return {
        "title": content.title,
        "servings": content.servings,
        "servings_origin": ServingsOrigin.ASSUMED
        if content.servings_origin is ServingsOrigin.ASSUMED
        else ServingsOrigin.WRITTEN,
        "plannable": bool(content.steps) and all(step.minutes is not None for step in content.steps),
        "ingredients": [
            {
                "id": str(line.id),
                "rank": rank,
                "text": line.text,
                "food_id": str(line.food_id) if line.food_id in known_foods else None,
                "quantity": line.quantity,
                "unit": line.unit,
                "grams": None if weight.grams is None else float(weight.grams),
                "confidence": line.confidence,
                "state": weight.state,
            }
            for rank, (line, weight) in enumerate(
                zip(content.ingredients, assessment.weights, strict=True), 1
            )
        ],
        "steps": [
            {
                "id": str(step.id),
                "rank": rank,
                "text": step.text,
                "verb": step.verb,
                "load_type": load_type_of(step.nature),
                "minutes": step.minutes,
                "time_origin": step.time_origin,
                "scale_rule": step.scale_rule,
                "appliance_type": step.appliance_type,
                "temperature_c": step.temperature_c,
                "hands_minutes": step.hands_minutes,
                "needs_check": bool(codes),
            }
            for rank, (step, codes) in enumerate(zip(content.steps, assessment.checks, strict=True), 1)
        ],
        "nutrition": _kept_values(assessment.values),
    }


def _kept_values(
    values: nutrition.ServingValues | nutrition.UnknownValues | nutrition.NothingToWeigh | None,
) -> dict[str, float] | None:
    kept = nutrition.stored(values)
    if kept is None:
        return None
    return {name: float(value) for name, value in asdict(kept).items()}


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


def already_replaced(copy: UUID) -> Probleme:
    return Probleme(
        409,
        "recette_deja_remplacee",
        "Tu as déjà corrigé cette recette du catalogue : corrige ta version (`recipe_id`).",
        extensions={"recipe_id": str(copy)},
    )


def stale(version: int) -> Probleme:
    return Probleme(
        412,
        "precondition_echouee",
        "Ce brouillon a changé depuis que tu l'as lu : relis-le avant de le corriger.",
        headers={"ETag": etag_de_version(version)},
    )


def refuse_unless_ready(state: str) -> None:
    if state == "kept":
        raise GARDE
    if state != "ready":
        raise NON_LU


def single_recipe(row: Mapping[str, Any]) -> DraftContent:
    """Le contenu d'un brouillon prêt à corriger, à répondre ou à garder : pas avant que ses parties soient
    gardées ensemble ou séparées."""
    content = DraftContent.model_validate(row["content"])
    if content.parts:
        raise SEVERAL_RECIPES
    return content


async def _open(cursor: Curseur, draft: UUID, source_kind: str) -> int:
    result = await _result(cursor, OPEN, (draft, source_kind))
    match result["status"]:
        case "ouvert":
            return int(result["version"])
        case "deja_lu" | "en_cours" | "identifiant_pris":
            # Le sien se remplace avec sa version ; celui d'un autre, la RLS le lui cache.
            raise EXISTE_DEJA if await _row(cursor, draft) is not None else IDENTIFIANT_PRIS
    msg = f"Statut inattendu de la base : {result['status']}."
    raise RuntimeError(msg)


async def _write(
    cursor: Curseur, draft: UUID, version: int, content: DraftContent, *, if_stale: Probleme | None = None
) -> int:
    """`if_stale` : le refus d'une version périmée, quand la personne n'a pas donné de version à tenir."""
    result = await _result(cursor, WRITE, (draft, version, Jsonb(content.model_dump(mode="json"))))
    match result["status"]:
        case "ok":
            return int(result["version"])
        case "version_perimee":
            raise stale(result["version"]) if if_stale is None else if_stale
        case "transition_refusee":
            refuse_unless_ready(result["state"])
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
        "échouée `409 brouillon_non_lu`. Une ligne neuve ou réécrite sans `food_id` se reconnaît comme une "
        "ligne lue. Une ligne sans `quantity` ni `unit`, `food_id` donné ou non, prend la quantité que son "
        "texte écrit. Un `food_id` changé est un choix : le foyer apprend l'aliment du mot de la ligne, "
        "comme par une réponse. Une étape neuve ou réécrite se lit comme une étape lue : ce que son texte "
        "dit (durée, nature, appareil, température) remplit ce qui est laissé vide ou tel que lu. Rend la "
        "nouvelle version ; le brouillon se relit par `GET`."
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
        refuse_unless_ready(row["state"])
        if row["version"] != expected:
            raise stale(row["version"])
        read = single_recipe(row)
        version, content = expected, apply_edit(read, edit)
    else:
        read = DraftContent()
        version, content = await _open(cursor, draft_id, "manual"), apply_edit(read, edit)
        response.status_code = 201
        response.headers["Location"] = request.url.path
    content = await _steps_read(cursor, read, await _recognized(cursor, read, content))
    written = await _write(cursor, draft_id, version, content)
    await _learn_chosen_foods(cursor, read, edit)
    response.headers["ETag"] = etag_de_version(written)
    return DraftVersion(id=draft_id, version=written)


@router.post(
    "/{id}/answers",
    operation_id="answer_recipe_draft",
    summary="Répondre à la première question d'un brouillon",
    description=(
        "Répond à la question en tête de `questions`, nommée par son `id` ; une autre, ou une question qui "
        "a changé entre-temps : `409 question_changee`, et rien n'est écrit. La réponse est un code de la "
        "forme de la question (`422 reponse_invalide` sinon). Le poids d'un contenant ou d'une pièce, et "
        "l'aliment choisi pour un mot, valent ensuite pour tout le foyer : ils ne sont plus demandés. Rend "
        "la version du brouillon, inchangée si seul le foyer a appris ; le brouillon se relit par `GET`."
    ),
    response_model=DraftVersion,
    responses={200: ECRITE, **reponses_erreur(400, 403, 404, 409, 422)},
)
async def answer_recipe_draft(
    response: Response, member: PersonneDuFoyer, draft_id: DraftId, body: DraftAnswer
) -> DraftVersion:
    cursor = member.personne.curseur
    row = await _row(cursor, draft_id)
    if row is None:
        raise INTROUVABLE
    refuse_unless_ready(row["state"])
    content = single_recipe(row)
    asked = assess_content(content, await load_references(cursor, member.foyer, content)).questions
    if not asked or asked[0].id != body.question_id:
        raise CHANGED
    answered = apply_answer(content, asked[0], body.answer)
    await _teach(cursor, content, asked[0], body.answer)
    version: int = row["version"]
    if answered != content:
        version = await _write(cursor, draft_id, version, answered, if_stale=CHANGED)
    response.headers["ETag"] = etag_de_version(version)
    return DraftVersion(id=draft_id, version=version)


@router.post(
    "/{id}/keeps",
    operation_id="keep_recipe_draft",
    summary="Garder un brouillon en recette du foyer",
    description=(
        'Avec `If-Match: "v<version>"` (`428` sans), écrit la recette privée du foyer : ses lignes, ses '
        "étapes enchaînées dans l'ordre, et ses valeurs par part si elles sont connues. `201` et "
        "`Location` ; un brouillon déjà gardé rend sa recette (`200`), quelle que soit la version "
        "envoyée : double appui, deux téléphones. Refus : version périmée `412` ; `409 brouillon_incomplet` "
        "(titre, parts, ni ingrédient ni étape) ; `409 questions_restantes` sans `force` (« Garder quand "
        "même » : les manques restent marqués, les valeurs inconnues) ; `409 etape_a_verifier` pour une "
        "recette inventée, même avec `force` ; `409 brouillon_non_lu`, ou `409 brouillon_garde` si sa "
        "recette a été supprimée. Une correction (`source` `correction`) met à jour en place la recette du "
        "foyer (`200`), ou crée la copie du foyer d'une recette du catalogue, qui la remplace pour lui seul "
        "(`201`) ; refus : `409 recette_modifiee` (la recette a changé depuis l'ouverture), `409 "
        "recette_en_cuisine` (une session la cuisine), `409 recette_deja_remplacee` (`recipe_id` : la copie),"
        " `409 recette_supprimee` (supprimée depuis l'ouverture : `as_new` la garde comme une recette neuve,"
        " `201`), `409 recette_presente` (`as_new` sur une correction dont la recette existe toujours)."
    ),
    response_model=KeptRecipe,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        201: {
            "model": KeptRecipe,
            "description": "La recette est gardée.",
            "headers": {"Location": {"description": "La recette.", "schema": {"type": "string"}}},
        },
        **reponses_erreur(400, 403, 404, 409, 412, 422, 428),
    },
)
async def keep_recipe_draft(
    request: Request, response: Response, member: PersonneDuFoyer, draft_id: DraftId, body: DraftKeep
) -> KeptRecipe:
    cursor = member.personne.curseur
    expected = exige_une_version(request)
    row = await _row(cursor, draft_id)
    if row is None:
        raise INTROUVABLE
    if row["state"] == "kept" and row["kept_recipe_id"] is not None:
        return KeptRecipe(recipe_id=row["kept_recipe_id"])
    refuse_unless_ready(row["state"])
    if row["version"] != expected:
        raise stale(row["version"])
    content = single_recipe(row)
    references = await load_references(cursor, member.foyer, content)
    recipe = recipe_to_keep(
        content,
        assess_content(content, references),
        known_foods=references.foods.keys(),
        invented=row["source_kind"] == "invented",
        force=body.force,
    )
    correction = row["source_kind"] == "correction" and not body.as_new
    result = await _result(
        cursor, KEEP_CORRECTION if correction else KEEP, (draft_id, expected, Jsonb(recipe))
    )
    match result["status"]:
        case "ok":
            response.status_code = 201
            response.headers["Location"] = f"/api/v1/recipes/{result['recipe_id']}"
            return KeptRecipe(recipe_id=result["recipe_id"])
        case "corrigee" | "deja_gardee":
            return KeptRecipe(recipe_id=result["recipe_id"])
        case "recette_modifiee":
            raise CHANGED_RECIPE
        case "recette_en_cuisine":
            raise BEING_COOKED
        case "recette_supprimee":
            raise DELETED_RECIPE
        case "recette_presente":
            raise RECIPE_STILL_THERE
        case "deja_remplacee":
            raise already_replaced(result["recipe_id"])
        case "version_perimee":
            raise stale(result["version"])
        case "transition_refusee":
            refuse_unless_ready(result["state"])
        case "brouillon_introuvable":
            raise INTROUVABLE
    msg = f"Statut inattendu de la base : {result['status']}."
    raise RuntimeError(msg)


@router.post(
    "/{id}/splits",
    operation_id="split_recipe_draft",
    summary="Garder ensemble ou séparer les recettes d'un brouillon",
    description=(
        'Avec `If-Match: "v<version>"` (`428` sans), répond à « J\'en vois deux » (`parts`). `together` : '
        "une seule recette, le brouillon perd ses parties. `apart` : le brouillon garde la première recette, "
        "et un brouillon est ouvert pour chacune des suivantes, de la même source, sans quota ni modèle. "
        "Rend chaque brouillon et sa version ; ils se relisent par `GET`. Refus : version périmée `412` (un "
        "second appel sur la même version ne crée rien) ; `409 une_seule_recette` ; `409 brouillon_non_lu` "
        "ou `409 brouillon_garde`. Tant que le choix n'est pas fait, corriger, répondre et garder rendent "
        "`409 plusieurs_recettes`."
    ),
    response_model=SplitDrafts,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={200: ECRITE, **reponses_erreur(400, 403, 404, 409, 412, 422, 428)},
)
async def split_recipe_draft(
    request: Request, response: Response, member: PersonneDuFoyer, draft_id: DraftId, body: DraftSplit
) -> SplitDrafts:
    cursor = member.personne.curseur
    expected = exige_une_version(request)
    row = await _row(cursor, draft_id)
    if row is None:
        raise INTROUVABLE
    refuse_unless_ready(row["state"])
    if row["version"] != expected:
        raise stale(row["version"])
    content = DraftContent.model_validate(row["content"])
    if not content.parts:
        raise SINGLE_RECIPE
    first, *others = separate(content) if body.mode == "apart" else [content.model_copy(update={"parts": []})]
    # Le brouillon lu s'écrit en premier : sa version prend le verrou, un appel concurrent n'ouvre rien.
    drafts = [DraftVersion(id=draft_id, version=await _write(cursor, draft_id, expected, first))]
    for other in others:
        opened = uuid4()
        version = await _write(cursor, opened, await _open(cursor, opened, row["source_kind"]), other)
        drafts.append(DraftVersion(id=opened, version=version))
    response.headers["ETag"] = etag_de_version(drafts[0].version)
    return SplitDrafts(drafts=drafts)
