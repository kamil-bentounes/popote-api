"""`/api/v1/recipe-readings` : lire une recette collée, dictée ou d'une page ;
`/api/v1/recipe-photo-readings` : la lire en photos (spec Cuisiner § 8.2, § 8.6).

Deux routes et non une : la lecture d'un texte est un corps JSON typé, celle des photos un formulaire lu par
flux (`infra.photos.read_photo_form`), et chacune refuse l'autre type (`415`).

Une lecture ouvre le brouillon que le client a nommé (`cuisiner_ouvre_un_brouillon` : le bail de 90 s en
fait l'idempotence), prend un usage du mois, lit, puis écrit le brouillon `ready` ou `failed`. Le modèle est
appelé hors de toute transaction (`RouteSansTransaction`) ; chaque écriture est courte.

Le modèle ne fait que désigner ce que la source écrit (`RecipeReader`), ou recopier ce que les photos
montrent : les quantités, les aliments, les durées et les appareils se lisent ici, avec les référentiels et
ce que le foyer a appris, comme pour une recette écrite à la main. Une page qui publie sa recette (JSON-LD)
se lit sans modèle. Ni le texte source ni les photos ne sont gardés : le brouillon ne contient que les
lignes et les étapes retenues.

Tout ce qui arrête une lecture ouverte l'écrit `failed` avec sa raison : sinon la même demande attendrait la
fin du bail (`409 requete_en_cours`) pour reprendre.
"""

import asyncio
import logging
import math
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter, ValidationError

from popote_api.domain.recipes.durations import nature_from_load_type
from popote_api.domain.recipes.food_recognition import Candidate, FoodIndex, IndexedFood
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
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.ia import quota_cuisiner
from popote_api.ia.graphes.lire_une_recette import RecipeReader
from popote_api.ia.quota_cuisiner import CookKind
from popote_api.ia.routeur import Unavailable, UnavailableReason
from popote_api.infra.db import Base
from popote_api.infra.link_reading import LinkRefused
from popote_api.infra.photos import MAX_PHOTOS, PHOTO_MAX_BYTES, PreparedPhoto, read_photo_form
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
    Appliance,
    DraftContent,
    FailedContent,
    ReadingFailure,
    Source,
    StoredIngredient,
    StoredStep,
)
from popote_api.schemas.recipe_readings import (
    LinkReading,
    PhotoReading,
    ReadingResult,
    RecipeReading,
    TextReading,
)
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

router = APIRouter(prefix="/recipe-readings", tags=["cuisiner"], route_class=RouteSansTransaction)
photo_router = APIRouter(prefix="/recipe-photo-readings", tags=["cuisiner"], route_class=RouteSansTransaction)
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
FOODS: Final[LiteralString] = "select id, name, state from public.food"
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
}


def draft_content(reading: Reading) -> DraftContent | Failure:
    """La lecture dans les bornes du brouillon : ce qui ne s'y écrit pas est retiré et sera demandé, ce qui
    ne tiendrait qu'en tronquant est « trop grand »."""
    if (
        len(reading.title or "") > TITLE_MAX
        or len(reading.lines) > INGREDIENTS_MAX
        or len(reading.steps) > STEPS_MAX
        or any(len(line.text) > LINE_MAX for line in reading.lines)
        or any(len(step.text) > STEP_TEXT_MAX for step in reading.steps)
    ):
        return Failure.TOO_LARGE
    servings_known = reading.servings is not None and 1 <= reading.servings <= SERVINGS_MAX
    return DraftContent(
        title=reading.title,
        servings=reading.servings if servings_known else None,
        servings_origin=reading.servings_origin if servings_known else ServingsOrigin.ASSUMED,
        ingredients=[_ingredient(line) for line in reading.lines],
        steps=[_step(step) for step in reading.steps],
    )


def _ingredient(line: ReadLine) -> StoredIngredient:
    measured = line.quantity is not None and 0 < line.quantity <= QUANTITY_MAX
    candidates = () if line.recognition is None else line.recognition.candidates
    return StoredIngredient(
        id=uuid4(),
        text=line.text,
        quantity=float(line.quantity) if measured and line.quantity is not None else None,
        unit=line.unit if measured else None,
        name=line.name if line.name is not None and len(line.name) <= NAME_MAX else None,
        food_id=candidates[0].food_id if candidates else None,
        confidence=float(candidates[0].confidence) if candidates else 1.0,
        candidates=[candidate.food_id for candidate in candidates],
    )


def _step(step: ReadRecipeStep) -> StoredStep:
    timed = step.minutes is not None and 1 <= step.minutes <= STEP_MINUTES_MAX
    return StoredStep(
        id=uuid4(),
        text=step.text,
        nature=step.nature,
        minutes=step.minutes if timed else None,
        time_origin=step.time_origin if timed else None,
        appliance_type=_appliance(step.appliance),
        temperature_c=step.temperature_c
        if step.temperature_c is not None and 0 <= step.temperature_c <= TEMPERATURE_MAX
        else None,
        cooks=step.cooks,
    )


def _appliance(code: str | None) -> Appliance | None:
    """Le brouillon ne nomme que le four et les plaques ; un autre appareil reste dans le texte de l'étape."""
    match code:
        case "four" | "plaques":
            return code
        case _:
            return None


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


class _Household:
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
            await cursor.execute(DURATIONS)
            durations = [
                DurationRow(
                    verb=row["verb"],
                    appliance_type=row["appliance_type"],
                    base_minutes=row["base_minutes"],
                    nature=nature_from_load_type(row["load_type"]),
                    scales_with_weight=row["scaling"] == "lineaire_plafonne",
                )
                for row in await cursor.fetchall()
            ]
            await cursor.execute(ALIASES)
            aliases = {row["depuis"]: row["vers"] for row in await cursor.fetchall()}
            await cursor.execute(NON_ACTIONS)
            non_actions = [row["pattern"] for row in await cursor.fetchall()]
            await cursor.execute(FOODS)
            foods = [IndexedFood(row["id"], row["name"], row["state"]) for row in await cursor.fetchall()]
            await cursor.execute(LEARNED, (list(ingredient_names(written)),))
            learned = {
                row["name"]: Candidate(row["food_id"], row["food_name"], Decimal(1))
                for row in await cursor.fetchall()
            }
        return FoodIndex(foods), StepReader(durations, aliases, non_actions), learned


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


def _failure(failure: Failure) -> Probleme:
    return TOO_LARGE if failure is Failure.TOO_LARGE else ILLEGIBLE


type _ReadSource = TextReading | LinkReading | tuple[PreparedPhoto, ...]


class _Reading:
    """Une lecture ouverte : de la source au contenu du brouillon, sous un usage du mois."""

    def __init__(
        self, request: Request, source: _ReadSource, person: UUID, household: UUID, names: tuple[str, ...]
    ) -> None:
        self._state = request.app.state
        self._source, self._person, self._household, self._names = source, person, household, names

    async def content(self) -> DraftContent:
        written = await self._written()
        foods, steps, learned = await _Household(self._state.base, self._person).references(written)
        reading = await asyncio.to_thread(read_recipe, written, foods, steps, learned)
        content = Failure.ILLEGIBLE if isinstance(reading, Failure) else draft_content(reading)
        if isinstance(content, Failure):
            raise _failure(content)
        return content

    async def _written(self) -> Written:
        source = self._source
        if isinstance(source, tuple):
            return self._served(
                await self._reader().read_photos(
                    source, household_id=self._household, person_id=self._person, member_names=self._names
                )
            )
        if isinstance(source, LinkReading):
            try:
                page = await self._state.page_reader(source.url)
            except LinkRefused as refused:
                journal.info("Lien de recette refusé : %s.", refused.reason.value)
                raise LINK_REFUSED from refused
            web = await asyncio.to_thread(read_web_page, page)
            if web.recipe is not None:
                return written_by_web_recipe(web.recipe)
            text = web.text
        else:
            text = source.text
        return self._served(
            await self._reader().read(
                text, household_id=self._household, person_id=self._person, member_names=self._names
            )
        )

    def _reader(self) -> RecipeReader:
        reader: RecipeReader | None = self._state.recipe_reader
        if reader is None:
            raise UNAVAILABLE
        return reader

    def _served(self, outcome: Written | Failure | Unavailable) -> Written:
        if isinstance(outcome, Failure):
            raise _failure(outcome)
        if isinstance(outcome, Unavailable):
            if outcome.reason is UnavailableReason.LIMIT:
                raise _limited(outcome.back_at, self._state.horloge())
            raise UNAVAILABLE
        return outcome


@router.post(
    "",
    operation_id="read_recipe",
    summary="Lire une recette collée, dictée ou d'une page",
    description=(
        "Lit la source et écrit le brouillon `id`, tiré par le client, puis rend son identifiant : il se "
        "lit par `GET /recipe-drafts/{id}`. Le même `id` rejoué rend le brouillon déjà lu (`200`) sans "
        "relire, `409 requete_en_cours` pendant la lecture, et relit un brouillon `failed`. Une lecture "
        "prend un usage du mois (`429 quota_cuisiner_epuise`), rendu si elle n'aboutit pas. Le modèle ne "
        "fait que désigner ce que la source écrit : une consigne cachée dans le texte ou la page n'ajoute "
        "ni ingrédient, ni quantité, ni étape. Une lecture arrêtée laisse le brouillon `failed` avec sa "
        "raison : `422 lecture_illisible`, `422 recette_trop_grande` (jamais tronquée), `422 lien_refuse`, "
        "`429 limite_assistant` jusqu'à `back_at`, `503 assistant_indisponible`. Aucun brouillon n'est "
        "ouvert sans modèle pour un texte ou une dictée. Le texte source n'est pas gardé."
    ),
    status_code=201,
    response_model=ReadingResult,
    responses={
        200: {"model": ReadingResult, "description": "Déjà lu : le même brouillon."},
        **reponses_erreur(400, 403, 409, 422, 429, 503),
    },
)
async def read_a_recipe(
    body: RecipeReading, request: Request, response: Response, person: PersonneDeLaSession
) -> ReadingResult:
    if request.app.state.recipe_reader is None and not isinstance(body, LinkReading):
        raise UNAVAILABLE
    return await _read(request, response, person.id, body.id, body.kind, body)


@photo_router.post(
    "",
    operation_id="read_recipe_photos",
    summary="Lire une recette en photos",
    description=(
        f"Un formulaire `multipart/form-data` : le champ `id`, tiré par le client, et 1 à {MAX_PHOTOS} "
        f"parties `photo` (JPEG, PNG ou WEBP, {PHOTO_MAX_BYTES // 2**20} Mio chacune au plus), les pages "
        "d'une même recette dans l'ordre. Écrit le brouillon `id` comme `POST /recipe-readings`, avec "
        "`source: photo`, et rend son identifiant : le même `id` rejoué rend le brouillon déjà lu (`200`) "
        "sans relire, `409 requete_en_cours` pendant la lecture, et relit un brouillon `failed`. Une lecture "
        "prend un usage du mois (`429 quota_cuisiner_epuise`), rendu si elle n'aboutit pas. Le modèle "
        "recopie ce que les photos montrent dans un schéma fermé, sans outil ; le texte d'une photo n'est "
        "qu'une donnée et le brouillon se relit avant d'être gardé. Des parts dont le nombre n'est pas "
        "recopié tel qu'imprimé sont supposées et demandées. Une lecture arrêtée laisse le brouillon "
        "`failed` avec sa raison : `422 lecture_illisible`, `422 recette_trop_grande`, `429 "
        "limite_assistant` jusqu'à `back_at`, `503 assistant_indisponible`. Le formulaire est refusé sans "
        "ouvrir de brouillon : un autre type, `415 type_non_supporte` ; plus de photos, "
        "`422 photos_trop_nombreuses` ; une photo illisible, `422 lecture_illisible` ; un `id` absent ou "
        "invalide, `422 donnees_invalides` ; sans modèle, `503 assistant_indisponible`. Les photos ne sont "
        "gardées nulle part ; leur lecture l'est 10 minutes pour le foyer, servie sans rappeler de modèle."
    ),
    status_code=201,
    response_model=ReadingResult,
    responses={
        200: {"model": ReadingResult, "description": "Déjà lu : le même brouillon."},
        **reponses_erreur(400, 403, 409, 413, 415, 422, 429, 503),
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["id", "photo"],
                        "properties": {
                            "id": {"type": "string", "format": "uuid"},
                            "photo": {
                                "type": "array",
                                "items": {"type": "string", "format": "binary"},
                                "minItems": 1,
                                "maxItems": MAX_PHOTOS,
                            },
                        },
                    }
                }
            },
        }
    },
)
async def read_recipe_photos(
    request: Request, response: Response, person: PersonneDeLaSession
) -> ReadingResult:
    if request.app.state.recipe_reader is None:
        raise UNAVAILABLE
    form = await read_photo_form(request, frozenset({"id"}))
    try:
        fields = PhotoReading.model_validate(form.fields)
    except ValidationError as invalid:
        raise RequestValidationError(
            [{**error, "loc": ("body", *error["loc"])} for error in invalid.errors(include_url=False)]
        ) from invalid
    return await _read(request, response, person.id, fields.id, "photo", form.photos)


async def _read(
    request: Request, response: Response, person: UUID, draft: UUID, kind: Source, source: _ReadSource
) -> ReadingResult:
    state = request.app.state
    base: Base = state.base
    async with base.personne(person) as cursor:
        await cursor.execute(OPEN, (draft, kind))
        opened = _status(await cursor.fetchone())
    if opened["status"] == "deja_lu":
        response.status_code = 200
        return ReadingResult(draft_id=draft)
    if opened["status"] != "ouvert":
        raise _refused(OPEN_REFUSALS, opened)
    version: int = opened["version"]

    try:
        household, names = await _Household(base, person).members()
        reading = _Reading(request, source, person, household, names)

        async def attempt() -> None:
            content = await reading.content()
            written = await asyncio.shield(_write(base, person, draft, version, content))
            if written["status"] != "ok":
                raise _refused(WRITE_REFUSALS, written)

        await quota_cuisiner.spend(
            base,
            household,
            CookKind.READ,
            quota_cuisiner.monthly_limit(state.settings, CookKind.READ),
            state.horloge(),
            attempt,
        )
    except BaseException as error:
        reason: ReadingFailure = (
            FAILURES.get(error.code, "unavailable") if isinstance(error, Probleme) else "unavailable"
        )
        # Même annulée par le délai de la requête : sinon la même demande attendrait la fin du bail.
        await asyncio.shield(_write(base, person, draft, version, FailedContent(reason=reason)))
        raise
    return ReadingResult(draft_id=draft)
