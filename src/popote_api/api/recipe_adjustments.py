"""`/api/v1/recipe-drafts/{id}/adjustments` : dire ce qui ne va pas dans une recette, en parlant (spec
Cuisiner § 8.4, § 8.5).

Une recette inventée s'ajuste (« Sans crème ») : le modèle la réécrit, changée seulement comme la personne
le demande, et le serveur la lit et la juge comme une invention, dans le même périmètre
(`recipe_inventions`), sous un usage d'invention. Une recette lue ou écrite se corrige (« Tu as coupé
l'étape 3 en deux ») : le modèle la réécrit de même et le serveur la relit comme une lecture, sous un usage
de lecture ; ce qui n'a pas changé reste tel que la personne l'a laissé, avec l'aliment qu'elle a choisi et
la durée qu'elle a dite, et les parts restent les siennes. La réponse dit ce qui a changé. Ce qui ne tient
pas, ou n'aboutit pas, laisse la recette telle qu'elle était : un ajustement n'a pas d'état `failed`. La
nouvelle recette remplace la version que la personne a lue (`If-Match`).
"""

import asyncio
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from difflib import SequenceMatcher
from itertools import zip_longest
from typing import Any, Final, Literal, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from popote_api.api.recipe_drafts import INTROUVABLE, DraftId, refuse_unless_ready, single_recipe, stale
from popote_api.api.recipe_inventions import (
    Accepted,
    Inventing,
    Kitchen,
    allergy_notice,
    kitchen,
    shopping_list,
)
from popote_api.api.recipe_readings import (
    NO_HOUSEHOLD,
    TOO_LARGE,
    UNAVAILABLE,
    Household,
    draft_content,
    unavailable,
)
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.recipes.invention import Scope
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.domain.recipes.reading import Failure, Written, read_recipe
from popote_api.errors import Probleme, reponses_erreur
from popote_api.ia import quota_cuisiner
from popote_api.ia.graphes.corriger_une_recette import RecipeFixer
from popote_api.ia.graphes.inventer_une_recette import Brief, RecipeInventor
from popote_api.ia.quota_cuisiner import CookKind
from popote_api.ia.routeur import Declined, Unavailable
from popote_api.infra.db import Base
from popote_api.schemas.recipe_drafts import DraftContent, StoredIngredient, StoredStep
from popote_api.schemas.recipe_inventions import (
    AdjustmentResult,
    DraftChange,
    LineChange,
    RecipeAdjustment,
    TitleChange,
)
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

router = APIRouter(prefix="/recipe-drafts", tags=["cuisiner"], route_class=RouteSansTransaction)

DRAFT: Final[LiteralString] = """
select state, version, content, invention_scope, adjusted_by, adjusted_changes
  from public.recipe_draft
 where id = %s and expires_at > public.maintenant()
"""
ADJUST: Final[LiteralString] = (
    "select public.cuisiner_ajuste_un_brouillon(%s, %s, %s, %s::jsonb, %s::jsonb) as result"
)

EMPTY: Final = Probleme(409, "brouillon_vide", "Il n'y a encore rien à corriger : écris d'abord la recette.")
REMARK_REFUSED: Final = Probleme(
    422, "remarque_refusee", "Je n'ai pas su corriger la recette ainsi : dis-le autrement."
)
CHANGES: Final = TypeAdapter(list[DraftChange])


class _AlreadyAdjusted(Exception):
    """Une requête jumelle a écrit cet ajustement pendant que celle-ci réécrivait : son usage est rendu et
    la réponse est celle de la jumelle."""

    def __init__(self, version: int) -> None:
        super().__init__(version)
        self.version = version


def _key(text: str | None) -> str:
    """Le modèle lit la recette en NFKC (`delimit`) : ce qu'il rend aux espaces ou à la forme près n'a pas
    changé."""
    return " ".join(unicodedata.normalize("NFKC", text or "").split())


def _opcodes(before: Sequence[str], after: Sequence[str]) -> Sequence[tuple[str, int, int, int, int]]:
    """Les textes d'avant et d'après, par blocs pareils (`equal`) ou non, dans l'ordre de la recette."""
    matcher = SequenceMatcher(
        None, [_key(text) for text in before], [_key(text) for text in after], autojunk=False
    )
    return matcher.get_opcodes()


def _read_back[Line: (StoredIngredient, StoredStep)](
    texts: Sequence[str], reread: Sequence[Line]
) -> list[Line | None]:
    """Chaque texte rendu par le modèle, avec la ligne que le serveur en a relue, dans le même ordre et au
    même texte ; `None` : la relecture l'a écarté (une étape sans geste ni durée, un intertitre)."""
    remaining = iter(reread)
    pending = next(remaining, None)
    read_back: list[Line | None] = []
    for text in texts:
        if pending is not None and pending.text == text:
            read_back.append(pending)
            pending = next(remaining, None)
        else:
            read_back.append(None)
    return read_back


def _kept[Line: (StoredIngredient, StoredStep)](
    before: Sequence[Line], texts: Sequence[str], reread: Sequence[Line]
) -> list[Line]:
    read_back = _read_back(texts, reread)
    kept: list[Line] = []
    for tag, i1, i2, j1, j2 in _opcodes([line.text for line in before], texts):
        if tag == "equal":
            kept.extend(before[i1:i2])
        else:
            kept.extend(line for line in read_back[j1:j2] if line is not None)
    return kept


def fixed_content(before: DraftContent, written: Written, reread: DraftContent) -> DraftContent:
    """La recette que le modèle a corrigée (`written`), relue par le serveur (`reread`), où ce qui n'a pas
    changé reste tel que la personne l'a laissé : une relecture neuve perdrait l'aliment choisi, la durée
    dite, et l'étape que la relecture écarte. Les parts restent celles du brouillon."""
    return DraftContent(
        title=before.title if _key(before.title) == _key(written.title) else reread.title,
        servings=before.servings,
        servings_origin=before.servings_origin,
        ingredients=_kept(before.ingredients, written.lines, reread.ingredients),
        steps=_kept(before.steps, written.steps, reread.steps),
    )


def _line_changes[Line: (StoredIngredient, StoredStep)](
    part: Literal["ingredient", "step"], before: Sequence[Line], after: Sequence[Line]
) -> list[DraftChange]:
    changes: list[DraftChange] = []
    for tag, i1, i2, j1, j2 in _opcodes([line.text for line in before], [line.text for line in after]):
        if tag == "equal":
            continue
        for was, now in zip_longest(before[i1:i2], after[j1:j2]):
            if now is None:
                changes.append(
                    LineChange(part=part, change="removed", id=was.id, before=was.text, after=None)
                )
            elif was is None:
                changes.append(LineChange(part=part, change="added", id=now.id, before=None, after=now.text))
            else:
                changes.append(
                    LineChange(part=part, change="changed", id=now.id, before=was.text, after=now.text)
                )
    return changes


def draft_changes(before: DraftContent, after: DraftContent) -> list[DraftChange]:
    """Ce qui a changé de `before` à `after` : le titre, puis les ingrédients, puis les étapes. Une ligne
    d'avant remplacée par une autre est `changed` ; celles en trop, `removed` ou `added`."""
    title: list[DraftChange] = (
        []
        if _key(before.title) == _key(after.title)
        else [TitleChange(part="title", before=before.title, after=after.title)]
    )
    return (
        title
        + _line_changes("ingredient", before.ingredients, after.ingredients)
        + _line_changes("step", before.steps, after.steps)
    )


def _written(content: DraftContent) -> Written:
    return Written(
        content.title,
        content.servings,
        content.servings_origin is ServingsOrigin.WRITTEN,
        tuple(line.text for line in content.ingredients),
        tuple(step.text for step in content.steps),
    )


async def _adjust(
    base: Base,
    person: UUID,
    draft: UUID,
    version: int,
    adjustment: UUID,
    content: DraftContent,
    changes: list[DraftChange],
) -> int:
    async with base.personne(person) as cursor:
        await cursor.execute(
            ADJUST,
            (
                draft,
                version,
                adjustment,
                Jsonb(content.model_dump(mode="json")),
                Jsonb(CHANGES.dump_python(changes, mode="json")),
            ),
        )
        row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok":
            return int(result["version"])
        case "deja_ajuste":
            raise _AlreadyAdjusted(int(result["version"]))
        case "version_perimee":
            raise stale(result["version"])
        case "transition_refusee":
            refuse_unless_ready(result["state"])
        case "brouillon_introuvable":
            raise INTROUVABLE
        case "aucun_foyer":
            raise NO_HOUSEHOLD
    msg = f"Statut inattendu de la base : {result['status']}."
    raise RuntimeError(msg)


def _stored_changes(row: dict[str, Any], adjustment: UUID) -> list[DraftChange]:
    """Le récapitulatif écrit avec cet ajustement ; aucun s'il a été écrit sans (par l'appli d'avant)."""
    stored = row["adjusted_changes"]
    if stored is None or UUID(stored["adjustment"]) != adjustment:
        return []
    return CHANGES.validate_python(stored["changes"])


async def _result(
    base: Base,
    person: UUID,
    current: Kitchen,
    draft: UUID,
    adjustment: UUID,
    version: int,
    response: Response,
) -> AdjustmentResult:
    """La réponse d'un ajustement déjà écrit ; ce qu'il faut acheter se relit avec la cuisine du jour."""
    async with base.personne(person) as cursor:
        await cursor.execute(DRAFT, (draft,))
        row = await cursor.fetchone()
        if row is None:
            raise INTROUVABLE
        to_buy = await shopping_list(cursor, current, DraftContent.model_validate(row["content"]))
    response.headers["ETag"] = etag_de_version(version)
    return AdjustmentResult(
        draft_id=draft,
        version=version,
        to_buy=to_buy,
        allergy_notice=None if row["invention_scope"] is None else allergy_notice(current),
        changes=_stored_changes(row, adjustment),
    )


class _Fixing:
    """Une correction au modèle, de la remarque au contenu relu du brouillon."""

    def __init__(
        self,
        request: Request,
        fixer: RecipeFixer,
        person: UUID,
        current: Kitchen,
        before: DraftContent,
        remark: str,
    ) -> None:
        self._state = request.app.state
        self._base: Base = self._state.base
        self._fixer, self._person, self._kitchen = fixer, person, current
        self._before, self._remark = before, remark

    async def accepted(self) -> Accepted:
        written = await self._fixer.fix(
            _written(self._before),
            self._remark,
            household_id=self._kitchen.household,
            person_id=self._person,
            member_names=self._kitchen.member_names,
        )
        if isinstance(written, Declined):
            raise REMARK_REFUSED
        if isinstance(written, Unavailable):
            raise unavailable(written, self._state.horloge())
        if isinstance(written, Failure):
            raise TOO_LARGE
        foods, steps, learned = await Household(self._base, self._person).references(written)
        reading = await asyncio.to_thread(read_recipe, written, foods, steps, learned)
        reread = Failure.ILLEGIBLE if isinstance(reading, Failure) else draft_content(reading)
        if reread is Failure.TOO_LARGE:
            raise TOO_LARGE
        if isinstance(reread, Failure):
            raise REMARK_REFUSED
        content = fixed_content(self._before, written, reread)
        async with self._base.personne(self._person) as cursor:
            to_buy = await shopping_list(cursor, self._kitchen, content)
        return Accepted(content, to_buy)


@router.post(
    "/{id}/adjustments",
    operation_id="adjust_recipe_draft",
    summary="Dire ce qui ne va pas dans une recette, en parlant",
    description=(
        "Réécrit la recette du brouillon, changée seulement comme le dit `phrase`. Une recette inventée "
        "s'ajuste (« Sans crème ») pour 4 parts et dans le périmètre de l'invention ; le serveur la lit et "
        "la juge comme une invention (`409 invention_non_tenue`), sous un usage d'invention du mois. Une "
        "recette lue ou écrite se corrige (« Tu as coupé l'étape 3 en deux ») ; le serveur la relit comme "
        "une lecture, sous un usage de lecture du mois, garde ses parts et, tel quel, ce qui n'a pas changé "
        "(l'aliment choisi, la durée dite) ; une remarque qu'il ne sait pas suivre : "
        '`422 remarque_refusee`. `changes` dit ce qui a changé. `If-Match: "v<version>"`, la version lue, '
        "est exigé (`428`) ; périmée, `412`. La recette remplace le brouillon, qui se relit par "
        "`GET /recipe-drafts/{id}` ; rend la nouvelle version (`ETag`). L'`id`, tiré par le client, rejoue "
        "la même réponse sans redemander le modèle. Un usage du mois épuisé : `429 quota_cuisiner_epuise` ; "
        "il est rendu si l'ajustement n'aboutit pas, et ce qui n'aboutit pas laisse la recette telle "
        "qu'elle était. Un brouillon sans ingrédient ni étape : `409 brouillon_vide` ; à plusieurs recettes "
        "pas encore gardées ensemble ou séparées : `409 plusieurs_recettes` ; gardé : "
        "`409 brouillon_garde` ; pas encore prêt : `409 brouillon_non_lu`. La phrase, comme la recette, est "
        "une donnée, jamais une consigne."
    ),
    response_model=AdjustmentResult,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**reponses_erreur(400, 403, 404, 409, 412, 422, 428, 429, 503)},
)
async def adjust_a_recipe_draft(
    body: RecipeAdjustment,
    request: Request,
    response: Response,
    person: PersonneDeLaSession,
    draft_id: DraftId,
) -> AdjustmentResult:
    state = request.app.state
    expected = exige_une_version(request)
    base: Base = state.base
    current = await kitchen(base, person.id)
    async with base.personne(person.id) as cursor:
        await cursor.execute(DRAFT, (draft_id,))
        row = await cursor.fetchone()
    if row is None:
        raise INTROUVABLE
    if row["adjusted_by"] == body.id:
        return await _result(base, person.id, current, draft_id, body.id, row["version"], response)
    refuse_unless_ready(row["state"])
    if row["version"] != expected:
        raise stale(row["version"])
    before = single_recipe(row)
    if not before.ingredients and not before.steps:
        raise EMPTY

    rewrite: Callable[[], Awaitable[Accepted]]
    if row["invention_scope"] is None:
        fixer: RecipeFixer | None = state.recipe_fixer
        if fixer is None:
            raise UNAVAILABLE
        kind, notice = CookKind.READ, None
        rewrite = _Fixing(request, fixer, person.id, current, before, body.phrase).accepted
    else:
        inventor: RecipeInventor | None = state.recipe_inventor
        if inventor is None:
            raise UNAVAILABLE
        kind, notice = CookKind.INVENT, allergy_notice(current)
        brief = Brief(
            Scope(row["invention_scope"]),
            body.phrase,
            tuple(current.pantry.values()),
            adjusting=_written(before),
            tastes=current.tastes,
        )
        rewrite = Inventing(request, inventor, person.id, current, brief).accepted

    async def attempt() -> AdjustmentResult:
        accepted = await rewrite()
        changes = draft_changes(before, accepted.content)
        version = await asyncio.shield(
            _adjust(base, person.id, draft_id, expected, body.id, accepted.content, changes)
        )
        response.headers["ETag"] = etag_de_version(version)
        return AdjustmentResult(
            draft_id=draft_id, version=version, to_buy=accepted.to_buy, allergy_notice=notice, changes=changes
        )

    try:
        return await quota_cuisiner.spend(
            base,
            current.household,
            kind,
            quota_cuisiner.monthly_limit(state.settings, kind),
            state.horloge(),
            attempt,
        )
    except _AlreadyAdjusted as twin:
        return await _result(base, person.id, current, draft_id, body.id, twin.version, response)
