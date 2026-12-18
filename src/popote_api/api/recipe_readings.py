"""`/api/v1/recipe-readings` : lire une recette collée, dictée, d'une page ou en photos (spec Cuisiner § 8.2,
§ 8.6).

Une lecture ouvre le brouillon que le client a nommé (`cuisiner_ouvre_un_brouillon` : le bail de 90 s en
fait l'idempotence), prend un usage du mois, lit, puis écrit le brouillon `ready` ou `failed`. Le modèle est
appelé hors de toute transaction (`RouteSansTransaction`) ; chaque écriture est courte.

Le modèle ne fait que désigner ce que la source écrit (`RecipeReader`) : les quantités, les aliments, les
durées et les appareils se lisent ici, avec les référentiels et ce que le foyer a appris, comme pour une
recette écrite à la main. Une page qui publie sa recette (JSON-LD) se lit sans modèle. Le texte source n'est
pas gardé : le brouillon ne contient que les lignes et les étapes retenues.

Le corps est du JSON (un texte, une dictée, un lien) ou un formulaire de 1 à 3 photos : FastAPI ne lit qu'un
seul type de corps par route, il est donc lu ici. Les photos sont lues et préparées en mémoire avant
d'ouvrir le brouillon (`infra.photos`), et ne sont écrites nulle part.

Une page trop grande pour un brouillon est illisible, pas « trop grande » : elle ne se coupe pas en deux, sa
recette se colle.

Tout ce qui arrête une lecture ouverte l'écrit `failed` avec sa raison : sinon la même demande attendrait la
fin du bail (`409 requete_en_cours`) pour reprendre.
"""

import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Literal, LiteralString
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter, ValidationError

from popote_api.api.food_index import FOOD_INDEXES
from popote_api.contrat import MODELE_DE_REFERENCE
from popote_api.domain.recipes.durations import nature_from_load_type
from popote_api.domain.recipes.food_recognition import Candidate, FoodIndex
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.domain.recipes.reading import (
    Failure,
    Reading,
    ReadLine,
    ReadRecipeStep,
    Written,
    ingredient_names,
    read_recipe,
    written_by_web_recipe,
)
from popote_api.domain.recipes.step_reading import DurationRow, StepReader
from popote_api.domain.recipes.web_page import read_web_page
from popote_api.errors import (
    AUCUN_FOYER,
    CODE_AUCUN_FOYER,
    NOT_YET_POSSIBLE,
    Probleme,
    not_yet_possible,
    reponses_erreur,
)
from popote_api.ia import quota_cuisiner
from popote_api.ia.graphes.lire_une_recette import RecipeReader
from popote_api.ia.quota_cuisiner import CookKind
from popote_api.ia.routeur import Unavailable, UnavailableReason
from popote_api.infra.db import Base, Curseur
from popote_api.infra.link_reading import LinkRefused
from popote_api.infra.photos import MAX_PHOTOS, PHOTO_FIELD, PreparedPhoto, read_photo_form
from popote_api.limites import FORM_TYPE
from popote_api.schemas.recipe_drafts import (
    INGREDIENTS_MAX,
    LINE_MAX,
    NAME_MAX,
    QUANTITY_MAX,
    SERVINGS_MAX,
    STEP_MINUTES_MAX,
    STEP_TEXT_MAX,
    STEPS_MAX,
    TEMPERATURE_MAX,
    TITLE_MAX,
    DraftContent,
    FailedContent,
    ReadingFailure,
    StoredIngredient,
    StoredPart,
    StoredStep,
)
from popote_api.schemas.recipe_readings import (
    LinkReading,
    PhotoReadingFields,
    ReadingResult,
    RecipeReading,
    TextReading,
)
from popote_api.schemas.recipes import named_appliance
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

router = APIRouter(prefix="/recipe-readings", tags=["cuisiner"], route_class=RouteSansTransaction)
journal = logging.getLogger(__name__)

OPEN: Final[LiteralString] = "select public.cuisiner_ouvre_un_brouillon(%s, %s) as result"
WRITE: Final[LiteralString] = "select public.cuisiner_ecrit_un_brouillon(%s, %s, %s, %s::jsonb) as result"
HOUSEHOLD: Final[LiteralString] = """
select h.id,
       array(select btrim(p.display_name) from public.user_profile p
              where p.household_id = h.id and btrim(p.display_name) <> '' order by p.id) as names
  from (select public.current_household() as id) h
"""
DURATIONS: Final[LiteralString] = (
    "select verb, appliance_type, base_minutes, load_type, scaling from public.default_duration"
)
ALIASES: Final[LiteralString] = "select depuis, vers from public.verbe_alias"
NON_ACTIONS: Final[LiteralString] = "select pattern from public.non_action_pattern"
LEARNED: Final[LiteralString] = """
select n.name, t.food_id, f.name as food_name
  from unnest(%s::text[]) as n(name)
  join public.household_term_food t
    on t.household_id = public.current_household() and t.term = public.nom_comparable(n.name)
  join public.food f on f.id = t.food_id
"""

UNAVAILABLE: Final = Probleme(503, "assistant_indisponible", "L'assistant est en pause pour le moment.")
NO_HOUSEHOLD: Final = Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
RUNNING: Final = Probleme(409, "requete_en_cours", "Cette lecture est déjà en cours : attends sa fin.")
TAKEN: Final = Probleme(409, "identifiant_pris", "Cet identifiant de brouillon est déjà pris.")
INVALID: Final = Probleme(400, "parametre_invalide", "La requête n'est pas acceptée.")
ILLEGIBLE: Final = Probleme(422, "lecture_illisible", "Je n'arrive pas à lire une recette ici.")
TOO_LARGE: Final = Probleme(
    422, "recette_trop_grande", "Cette recette est trop longue pour un brouillon : coupe-la en deux."
)
LINK_REFUSED: Final = Probleme(422, "lien_refuse", "Je ne peux pas lire cette page.")
LIMITED: Final = "Popote se repose ; elle revient à l'heure dite."
INSTANT: Final = TypeAdapter(datetime | None)
JSON_READING: Final = TypeAdapter(RecipeReading)
PHOTO_FIELDS: Final = TypeAdapter(PhotoReadingFields)
ID_FIELD: Final = "id"

# Le statut d'une écriture de la base qui arrête la lecture ; un statut absent est une faute de programmation.
OPEN_REFUSALS: Final[Mapping[str, Probleme]] = {
    "aucun_foyer": NO_HOUSEHOLD,
    "en_cours": RUNNING,
    "identifiant_pris": TAKEN,
    "parametre_invalide": INVALID,
}
WRITE_REFUSALS: Final[Mapping[str, Probleme]] = {
    "aucun_foyer": NO_HOUSEHOLD,
    # Le bail a été repris par une autre lecture du même brouillon : c'est elle qui l'écrira.
    "version_perimee": RUNNING,
    "transition_refusee": RUNNING,
    "brouillon_introuvable": RUNNING,
}
# La raison d'un brouillon `failed`, selon l'erreur qui a arrêté la lecture ; toute autre : `unavailable`.
FAILURES: Final[Mapping[str, ReadingFailure]] = {
    ILLEGIBLE.code: "illegible",
    TOO_LARGE.code: "too_large",
    LINK_REFUSED.code: "link_refused",
    "quota_cuisiner_epuise": "quota_exhausted",
    "limite_assistant": "assistant_limited",
    NOT_YET_POSSIBLE: "not_yet",
}


@dataclass(frozen=True, slots=True)
class PhotoReading:
    id: UUID
    photos: tuple[PreparedPhoto, ...]
    kind: Literal["photo"] = "photo"


type Source = TextReading | LinkReading | PhotoReading


def _invalid_json(position: int) -> RequestValidationError:
    return RequestValidationError(
        [{"type": "json_invalid", "loc": ("body", position), "msg": "JSON decode error", "input": {}}]
    )


async def read_body(request: Request) -> Source:
    """Le corps validé comme FastAPI l'aurait fait : une erreur est un `422` pointé sur son champ."""
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    try:
        if media_type == FORM_TYPE:
            form = await read_photo_form(request, frozenset({ID_FIELD}))
            return PhotoReading(PHOTO_FIELDS.validate_python(form.fields).id, form.photos)
        return JSON_READING.validate_python(json.loads(await request.body()))
    except json.JSONDecodeError as error:
        raise _invalid_json(error.pos) from error
    except UnicodeDecodeError as error:
        raise _invalid_json(error.start) from error
    except ValidationError as error:
        raise RequestValidationError(
            [{**detail, "loc": ("body", *detail["loc"])} for detail in error.errors(include_url=False)]
        ) from error


def _request_body() -> dict[str, Any]:
    """Les deux corps de la route, pour le contrat : `contrat` range les définitions dans ses composants."""
    form = PHOTO_FIELDS.json_schema(ref_template=MODELE_DE_REFERENCE)
    form["properties"][PHOTO_FIELD] = {
        "type": "array",
        "items": {"type": "string", "format": "binary"},
        "minItems": 1,
        "maxItems": MAX_PHOTOS,
    }
    form["required"] = [*form["required"], PHOTO_FIELD]
    return {
        "required": True,
        "content": {
            "application/json": {"schema": JSON_READING.json_schema(ref_template=MODELE_DE_REFERENCE)},
            FORM_TYPE: {"schema": form},
        },
    }


def draft_content(reading: Reading) -> DraftContent | Failure:
    """La lecture dans les bornes du brouillon : ce qui ne s'y écrit pas est retiré et sera demandé, ce qui
    ne tiendrait qu'en tronquant est « trop grand »."""
    if (
        any(
            len(title) > TITLE_MAX for title in (reading.title or "", *(part.title for part in reading.parts))
        )
        or len(reading.lines) > INGREDIENTS_MAX
        or len(reading.steps) > STEPS_MAX
        or any(len(line.text) > LINE_MAX for line in reading.lines)
        or any(len(step.text) > STEP_TEXT_MAX for step in reading.steps)
    ):
        return Failure.TOO_LARGE
    servings_known = reading.servings is not None and 1 <= reading.servings <= SERVINGS_MAX
    ingredients = [stored_ingredient(line, uuid4()) for line in reading.lines]
    steps = [stored_step(step, uuid4()) for step in reading.steps]
    return DraftContent(
        title=reading.title,
        servings=reading.servings if servings_known else None,
        servings_origin=reading.servings_origin if servings_known else ServingsOrigin.ASSUMED,
        ingredients=ingredients,
        steps=steps,
        parts=[
            StoredPart(
                title=part.title,
                ingredient_ids=[ingredients[rank].id for rank in part.lines],
                step_ids=[steps[rank].id for rank in part.steps],
            )
            for part in reading.parts
        ],
    )


def measured(quantity: Decimal | None, unit: str | None) -> tuple[float | None, str | None]:
    """Une quantité lue et son unité dans les bornes du brouillon ; hors bornes, ni l'une ni l'autre : elle
    sera demandée."""
    if quantity is None or not 0 < quantity <= QUANTITY_MAX:
        return None, None
    return float(quantity), unit


def stored_ingredient(line: ReadLine, line_id: UUID) -> StoredIngredient:
    """La ligne lue dans les bornes du brouillon : une quantité hors bornes sera demandée."""
    quantity, unit = measured(line.quantity, line.unit)
    candidates = () if line.recognition is None else line.recognition.candidates
    return StoredIngredient(
        id=line_id,
        text=line.text,
        quantity=quantity,
        unit=unit,
        name=line.name if line.name is not None and len(line.name) <= NAME_MAX else None,
        food_id=candidates[0].food_id if candidates else None,
        confidence=float(candidates[0].confidence) if candidates else 1.0,
        candidates=[candidate.food_id for candidate in candidates],
    )


def stored_step(step: ReadRecipeStep, step_id: UUID) -> StoredStep:
    """L'étape lue dans les bornes du brouillon : une durée ou une température hors bornes sera demandée."""
    timed = step.minutes is not None and 1 <= step.minutes <= STEP_MINUTES_MAX
    return StoredStep(
        id=step_id,
        text=step.text,
        verb=step.verb,
        nature=step.nature,
        minutes=step.minutes if timed else None,
        time_origin=step.time_origin if timed else None,
        appliance_type=named_appliance(step.appliance),
        temperature_c=step.temperature_c
        if step.temperature_c is not None and 0 <= step.temperature_c <= TEMPERATURE_MAX
        else None,
        cooks=step.cooks,
        hands_minutes=step.hands_minutes
        if step.hands_minutes is not None and step.hands_minutes <= STEP_MINUTES_MAX
        else None,
    )


def _status(row: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if row is None:
        raise RuntimeError("un select de fonction rend toujours une ligne")
    result: Mapping[str, Any] = row["result"]
    return result


def _refused(refusals: Mapping[str, Probleme], result: Mapping[str, Any]) -> Probleme:
    status = result["status"]
    if status not in refusals:
        raise RuntimeError(f"Statut inattendu de la base : {status}.")
    return refusals[status]


async def _write(
    base: Base, person: UUID, draft: UUID, version: int, content: DraftContent | FailedContent
) -> Mapping[str, Any]:
    state = "ready" if isinstance(content, DraftContent) else "failed"
    async with base.personne(person) as cursor:
        await cursor.execute(WRITE, (draft, version, state, Jsonb(content.model_dump(mode="json"))))
        return _status(await cursor.fetchone())


async def open_draft(
    base: Base, person: UUID, opening: LiteralString, parameters: tuple[object, ...]
) -> int | None:
    """La version du brouillon ouvert par `opening` (`OPEN`, ou une ouverture qui l'appelle), ou `None`
    s'il est déjà lu (`ready` ou `kept`)."""
    async with base.personne(person) as cursor:
        await cursor.execute(opening, parameters)
        opened = _status(await cursor.fetchone())
    if opened["status"] == "deja_lu":
        return None
    if opened["status"] != "ouvert":
        raise _refused(OPEN_REFUSALS, opened)
    version: int = opened["version"]
    return version


async def write_ready(base: Base, person: UUID, draft: UUID, version: int, content: DraftContent) -> None:
    written = await asyncio.shield(_write(base, person, draft, version, content))
    if written["status"] != "ok":
        raise _refused(WRITE_REFUSALS, written)


async def settle[T](
    base: Base,
    person: UUID,
    draft: UUID,
    version: int,
    failures: Mapping[str, ReadingFailure],
    work: Callable[[], Awaitable[T]],
) -> T:
    """Mène `work` sur le brouillon ouvert ; ce qui l'arrête l'écrit `failed` avec sa raison (`failures`,
    selon le code de l'erreur ; toute autre : `unavailable`)."""
    try:
        return await work()
    except BaseException as error:
        reason = failures.get(error.code, "unavailable") if isinstance(error, Probleme) else "unavailable"
        # Même annulée par le délai de la requête : sinon la même demande attendrait la fin du bail.
        await asyncio.shield(_write(base, person, draft, version, FailedContent(reason=reason)))
        raise


class Household:
    """Ce que la lecture sait du foyer de la session et ce qu'elle lit des référentiels."""

    def __init__(self, base: Base, person: UUID) -> None:
        self._base, self._person = base, person

    async def members(self) -> tuple[UUID, tuple[str, ...]]:
        async with self._base.personne(self._person) as cursor:
            await cursor.execute(HOUSEHOLD)
            row = await cursor.fetchone()
        if row is None or row["id"] is None:
            raise NO_HOUSEHOLD
        return row["id"], tuple(row["names"])

    async def references(self, written: Written) -> tuple[FoodIndex, StepReader, dict[str, Candidate]]:
        async with self._base.personne(self._person) as cursor:
            reader = await step_reader(cursor)
            foods, learned = await recognition_references(cursor, ingredient_names(written))
        return foods, reader, learned


async def step_reader(cursor: Curseur) -> StepReader:
    """Le lecteur d'étapes sur les référentiels des durées, des synonymes et des phrases sans geste."""
    await cursor.execute(DURATIONS)
    durations = [duration_row(row) for row in await cursor.fetchall()]
    await cursor.execute(ALIASES)
    aliases = {row["depuis"]: row["vers"] for row in await cursor.fetchall()}
    await cursor.execute(NON_ACTIONS)
    non_actions = [row["pattern"] for row in await cursor.fetchall()]
    return StepReader(durations, aliases, non_actions)


def duration_row(row: Mapping[str, Any]) -> DurationRow:
    """Une ligne de `public.default_duration`, telle que `DURATIONS` la lit."""
    return DurationRow(
        verb=row["verb"],
        appliance_type=row["appliance_type"],
        base_minutes=row["base_minutes"],
        nature=nature_from_load_type(row["load_type"]),
        scales_with_weight=row["scaling"] == "lineaire_plafonne",
    )


async def recognition_references(
    cursor: Curseur, names: Iterable[str]
) -> tuple[FoodIndex, dict[str, Candidate]]:
    """Le référentiel des aliments, et l'aliment que le foyer a choisi pour chacun de `names` (des noms de
    ligne) : ce qui reconnaît une ligne d'ingrédient."""
    foods = await FOOD_INDEXES.current(cursor)
    await cursor.execute(LEARNED, (list(names),))
    learned = {
        row["name"]: Candidate(row["food_id"], row["food_name"], Decimal(1))
        for row in await cursor.fetchall()
    }
    return foods, learned


def unavailable(outcome: Unavailable, now: datetime) -> Probleme:
    """Le modèle n'a pas répondu : `limite_assistant` jusqu'à l'heure dite, `pas_encore_possible` sans maillon
    admis, sinon `assistant_indisponible`."""
    match outcome.reason:
        case UnavailableReason.LIMIT:
            return _limited(outcome.back_at, now)
        case UnavailableReason.IMPOSSIBLE:
            return not_yet_possible()
        case _:
            return UNAVAILABLE


def _limited(back_at: datetime | None, now: datetime) -> Probleme:
    """`Retry-After` en secondes entières (RFC 9110 § 10.2.3), arrondi au-dessus et d'une au moins."""
    headers = (
        None if back_at is None else {"Retry-After": str(max(1, math.ceil((back_at - now).total_seconds())))}
    )
    return Probleme(
        429,
        "limite_assistant",
        LIMITED,
        headers=headers,
        extensions={"back_at": INSTANT.dump_python(back_at, mode="json")},
    )


class _Reading:
    """Une lecture ouverte : de la source au contenu du brouillon, sous un usage du mois."""

    def __init__(
        self, request: Request, body: Source, person: UUID, household: UUID, names: tuple[str, ...]
    ) -> None:
        self._state = request.app.state
        self._body, self._person, self._household, self._names = body, person, household, names

    async def content(self) -> DraftContent:
        written = await self._written()
        foods, steps, learned = await Household(self._state.base, self._person).references(written)
        reading = await asyncio.to_thread(read_recipe, written, foods, steps, learned)
        content = Failure.ILLEGIBLE if isinstance(reading, Failure) else draft_content(reading)
        if isinstance(content, Failure):
            raise self._failure(content)
        return content

    def _failure(self, failure: Failure) -> Probleme:
        # « Coupe-la en deux » ne se fait pas sur une page : qui a donné le lien peut seulement en coller la
        # recette, ce que dit une lecture illisible.
        if failure is Failure.TOO_LARGE and not isinstance(self._body, LinkReading):
            return TOO_LARGE
        return ILLEGIBLE

    async def _written(self) -> Written:
        body = self._body
        source: str | tuple[PreparedPhoto, ...]
        match body:
            case LinkReading():
                try:
                    page = await self._state.page_reader(body.url)
                except LinkRefused as refused:
                    journal.info("Lien de recette refusé : %s.", refused.reason.value)
                    raise LINK_REFUSED from refused
                web = await asyncio.to_thread(read_web_page, page)
                if web.recipe is not None:
                    return written_by_web_recipe(web.recipe)
                source = web.text
            case TextReading():
                source = body.text
            case PhotoReading():
                source = body.photos
        reader: RecipeReader | None = self._state.recipe_reader
        if reader is None:
            raise UNAVAILABLE
        household, person, names = self._household, self._person, self._names
        if isinstance(source, str):
            asked = reader.read(source, household_id=household, person_id=person, member_names=names)
        else:
            asked = reader.read_photos(source, household_id=household, person_id=person, member_names=names)
        outcome = await asked
        if isinstance(outcome, Failure):
            raise self._failure(outcome)
        if isinstance(outcome, Unavailable):
            raise unavailable(outcome, self._state.horloge())
        return outcome


@router.post(
    "",
    operation_id="read_recipe",
    summary="Lire une recette collée, dictée, d'une page ou en photos",
    description=(
        "Un corps JSON (un texte, une dictée, un lien) ou un formulaire `multipart/form-data` : le champ "
        "`id` et 1 à 3 parties `photo` (JPEG, PNG ou WEBP, 4 Mio chacune au plus), les pages d'une même "
        "recette dans l'ordre. "
        "Lit la source et écrit le brouillon `id`, tiré par le client, puis rend son identifiant : il se "
        "lit par `GET /recipe-drafts/{id}`. Le même `id` rejoué rend le brouillon déjà lu (`200`) sans "
        "relire, `409 requete_en_cours` pendant la lecture, et relit un brouillon `failed`. Une lecture "
        "prend un usage du mois (`429 quota_cuisiner_epuise`), rendu si elle n'aboutit pas. Le modèle ne "
        "fait que désigner ce que la source écrit : une consigne cachée dans le texte ou la page n'ajoute "
        "ni ingrédient, ni quantité, ni étape ; une photo, elle, est recopiée par le modèle, à relire. Une "
        "lecture arrêtée laisse le brouillon `failed` avec sa raison : `422 lecture_illisible`, "
        "`422 recette_trop_grande` (jamais tronquée), `422 lien_refuse`, `429 limite_assistant` jusqu'à "
        "`back_at`, `503 pas_encore_possible` (aucun modèle admis pour cette lecture), "
        "`503 assistant_indisponible`. Des photos refusées n'ouvrent aucun brouillon : plus de "
        "3, `422 photos_trop_nombreuses` ; une photo illisible, `422 lecture_illisible`. Aucun brouillon "
        "n'est ouvert sans modèle pour un texte, une dictée ou des photos. Ni le texte source ni les photos "
        "ne sont gardés."
    ),
    status_code=201,
    response_model=ReadingResult,
    responses={
        200: {"model": ReadingResult, "description": "Déjà lu : le même brouillon."},
        **reponses_erreur(400, 403, 409, 413, 422, 429, 503),
    },
    openapi_extra={"requestBody": _request_body()},
)
async def read_a_recipe(request: Request, response: Response, person: PersonneDeLaSession) -> ReadingResult:
    body = await read_body(request)
    state = request.app.state
    if state.recipe_reader is None and not isinstance(body, LinkReading):
        raise UNAVAILABLE
    base: Base = state.base
    version = await open_draft(base, person.id, OPEN, (body.id, body.kind))
    if version is None:
        response.status_code = 200
        return ReadingResult(draft_id=body.id)

    async def work() -> None:
        household, names = await Household(base, person.id).members()
        reading = _Reading(request, body, person.id, household, names)

        async def attempt() -> None:
            await write_ready(base, person.id, body.id, version, await reading.content())

        await quota_cuisiner.spend(
            base,
            household,
            CookKind.READ,
            quota_cuisiner.monthly_limit(state.settings, CookKind.READ),
            state.horloge(),
            attempt,
        )

    await settle(base, person.id, body.id, version, FAILURES, work)
    return ReadingResult(draft_id=body.id)
