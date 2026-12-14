"""`/api/v1/recipe-drafts/{id}/adjustments` : ajuster une recette inventée en parlant (spec Cuisiner § 8.5).

« Sans crème », « Plus épicé » : le modèle réécrit la recette du brouillon, changée seulement comme la
personne le demande, et le serveur la lit et la juge comme une invention, dans le même périmètre
(`recipe_inventions`). Ce qui ne tient pas, ou n'aboutit pas, laisse la recette telle qu'elle était : un
ajustement n'a pas d'état `failed`. La nouvelle recette remplace la version que la personne a lue
(`If-Match`), sous un usage du mois.
"""

import asyncio
from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response
from psycopg.types.json import Jsonb

from popote_api.api.recipe_drafts import INTROUVABLE, DraftId, refuse_unless_ready, stale
from popote_api.api.recipe_inventions import (
    Inventing,
    Kitchen,
    allergy_notice,
    kitchen,
    shopping_list,
)
from popote_api.api.recipe_readings import NO_HOUSEHOLD, UNAVAILABLE
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.recipes.invention import Scope
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.domain.recipes.reading import Written
from popote_api.errors import Probleme, reponses_erreur
from popote_api.ia import quota_cuisiner
from popote_api.ia.graphes.inventer_une_recette import Brief, RecipeInventor
from popote_api.ia.quota_cuisiner import CookKind
from popote_api.infra.db import Base
from popote_api.schemas.recipe_drafts import DraftContent
from popote_api.schemas.recipe_inventions import AdjustmentResult, RecipeAdjustment
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

router = APIRouter(prefix="/recipe-drafts", tags=["cuisiner"], route_class=RouteSansTransaction)

DRAFT: Final[LiteralString] = """
select state, source_kind, version, content, invention_scope, adjusted_by
  from public.recipe_draft
 where id = %s and expires_at > public.maintenant()
"""
ADJUST: Final[LiteralString] = "select public.cuisiner_ajuste_une_invention(%s, %s, %s, %s::jsonb) as result"

NOT_INVENTED: Final = Probleme(
    409, "pas_une_invention", "Seule une recette inventée s'ajuste en parlant : corrige celle-ci à la main."
)


class _AlreadyAdjusted(Exception):
    """Une requête jumelle a écrit cet ajustement pendant que celle-ci inventait : son usage est rendu et
    la réponse est celle de la jumelle."""

    def __init__(self, version: int) -> None:
        super().__init__(version)
        self.version = version


def _written(content: DraftContent) -> Written:
    return Written(
        content.title,
        content.servings,
        content.servings_origin is ServingsOrigin.WRITTEN,
        tuple(line.text for line in content.ingredients),
        tuple(step.text for step in content.steps),
    )


async def _adjust(
    base: Base, person: UUID, draft: UUID, version: int, adjustment: UUID, content: DraftContent
) -> int:
    async with base.personne(person) as cursor:
        await cursor.execute(ADJUST, (draft, version, adjustment, Jsonb(content.model_dump(mode="json"))))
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
        case "pas_une_invention":
            raise NOT_INVENTED
        case "brouillon_introuvable":
            raise INTROUVABLE
        case "aucun_foyer":
            raise NO_HOUSEHOLD
    msg = f"Statut inattendu de la base : {result['status']}."
    raise RuntimeError(msg)


async def _result(
    base: Base, person: UUID, current: Kitchen, draft: UUID, version: int, response: Response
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
        draft_id=draft, version=version, to_buy=to_buy, allergy_notice=allergy_notice(current)
    )


@router.post(
    "/{id}/adjustments",
    operation_id="adjust_recipe_draft",
    summary="Ajuster une recette inventée en parlant",
    description=(
        "Réécrit la recette inventée du brouillon, changée seulement comme le dit `phrase` (« Sans crème »), "
        "pour 4 parts et dans le périmètre de l'invention ; le serveur la lit et la juge comme une "
        'invention (`409 invention_non_tenue`). `If-Match: "v<version>"`, la version lue, est exigé '
        "(`428`) ; périmée, `412`. La recette remplace le brouillon, qui se relit par "
        "`GET /recipe-drafts/{id}` ; rend la nouvelle version (`ETag`). L'`id`, tiré par le client, rejoue "
        "la même réponse sans réinventer. Un ajustement prend un usage d'invention du mois "
        "(`429 quota_cuisiner_epuise`), rendu s'il n'aboutit pas ; ce qui n'aboutit pas laisse la recette "
        "telle qu'elle était. Un brouillon qui n'est pas une invention : `409 pas_une_invention` ; gardé : "
        "`409 brouillon_garde` ; pas encore prêt : `409 brouillon_non_lu`. La phrase est une donnée, "
        "jamais une consigne."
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
    inventor: RecipeInventor | None = state.recipe_inventor
    if inventor is None:
        raise UNAVAILABLE
    expected = exige_une_version(request)
    base: Base = state.base
    current = await kitchen(base, person.id)
    async with base.personne(person.id) as cursor:
        await cursor.execute(DRAFT, (draft_id,))
        row = await cursor.fetchone()
    if row is None:
        raise INTROUVABLE
    if row["adjusted_by"] == body.id:
        return await _result(base, person.id, current, draft_id, row["version"], response)
    if row["source_kind"] != "invented" or row["invention_scope"] is None:
        raise NOT_INVENTED
    refuse_unless_ready(row["state"])
    if row["version"] != expected:
        raise stale(row["version"])

    brief = Brief(
        Scope(row["invention_scope"]),
        body.phrase,
        tuple(current.pantry.values()),
        adjusting=_written(DraftContent.model_validate(row["content"])),
    )
    inventing = Inventing(request, inventor, person.id, current, brief)

    async def attempt() -> AdjustmentResult:
        accepted = await inventing.accepted()
        version = await asyncio.shield(
            _adjust(base, person.id, draft_id, expected, body.id, accepted.content)
        )
        response.headers["ETag"] = etag_de_version(version)
        return AdjustmentResult(
            draft_id=draft_id, version=version, to_buy=accepted.to_buy, allergy_notice=allergy_notice(current)
        )

    try:
        return await quota_cuisiner.spend(
            base,
            current.household,
            CookKind.INVENT,
            quota_cuisiner.monthly_limit(state.settings, CookKind.INVENT),
            state.horloge(),
            attempt,
        )
    except _AlreadyAdjusted as twin:
        return await _result(base, person.id, current, draft_id, twin.version, response)
