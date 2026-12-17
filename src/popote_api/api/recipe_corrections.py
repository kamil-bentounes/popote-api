"""`POST /api/v1/recipes/{id}/corrections` : corriger une recette dans un brouillon (spec Cuisiner § 8.4).

La correction est un brouillon prérempli de ce que la recette écrit, à la version lue : il se relit,
s'écrit et répond aux questions comme tout brouillon (`/recipe-drafts/{id}`), puis se garde par
`POST …/keeps`. Gardée, elle met à jour en place une recette du foyer, ou crée la copie du foyer d'une recette
du catalogue, qui la remplace pour lui seul ; le catalogue n'est jamais touché. Chaque ligne et chaque
étape y garde son identifiant : c'est par lui que la recette gardée sait ce qui a été corrigé, retiré ou
ajouté.

Le brouillon montre ce que la recette écrit, pas ce que le foyer a appris : une durée apprise reste sur la
fiche tant que la personne ne change pas la durée écrite. Ce qu'il ne sait pas dire (un appareil hors du
four et des plaques) n'y est pas, et une recette qu'un brouillon ne tient pas est refusée, jamais
tronquée.
"""

from collections.abc import Mapping, Sequence
from math import ceil
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Request, Response
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from popote_api.api.recipe_drafts import ECRITE, IDENTIFIANT_PRIS, already_replaced
from popote_api.api.recipes import INTROUVABLE, weight_of
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.recipes.durations import (
    ScaleRule,
    TimeOrigin,
    nature_from_load_type,
    time_origin_from_duration_source,
)
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.recipe_drafts import (
    CorrectionOpening,
    DraftContent,
    DraftVersion,
    StoredIngredient,
    StoredStep,
)
from popote_api.schemas.recipes import named_appliance
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/recipes", tags=["cuisiner"], route_class=RouteIdempotente)

HEAD: Final[LiteralString] = """
select title, yield_servings, servings_origin, version
  from public.recipe
 where id = %(recipe)s and (owner_household_id is null or owner_household_id = %(household)s)
"""
LINES: Final[LiteralString] = """
select i.id, i.raw_text, i.qty, i.unit, i.food_id, i.confidence, i.state, i.grams_reference, f.ciqual_subgroup
  from public.recipe_ingredient i
  left join public.food f on f.id = i.food_id
 where i.recipe_id = %s order by i.ordinal
"""
STEPS: Final[LiteralString] = """
select id, text, verb, load_type, duration_min, duration_source, time_origin, scale_rule, appliance_type,
       temperature_c, needs_check, hands_min
  from public.recipe_step where recipe_id = %s order by ordinal
"""
OPEN: Final[LiteralString] = "select public.cuisiner_ouvre_une_correction(%s, %s, %s, %s::jsonb) as result"

BEYOND_A_DRAFT: Final = Probleme(
    422,
    "recette_hors_bornes",
    "Cette recette est trop longue pour se corriger ici : trop de lignes, d'étapes, ou un texte trop long.",
)


def _stale(version: int) -> Probleme:
    return Probleme(
        412,
        "precondition_echouee",
        "Cette recette a changé depuis que tu l'as lue : relis-la avant de la corriger.",
        headers={"ETag": etag_de_version(version)},
    )


def correction_draft(
    recipe: Mapping[str, Any], lines: Sequence[Mapping[str, Any]], steps: Sequence[Mapping[str, Any]]
) -> DraftContent:
    """Le brouillon d'une correction : ce que la recette écrit, lu comme la fiche le lit.

    Lève `ValidationError` si un brouillon ne tient pas la recette.
    """
    return DraftContent(
        title=recipe["title"],
        servings=recipe["yield_servings"],
        servings_origin=ServingsOrigin(recipe["servings_origin"] or ServingsOrigin.WRITTEN),
        ingredients=[
            StoredIngredient(
                id=line["id"],
                text=line["raw_text"],
                quantity=None if line["qty"] is None else float(line["qty"]),
                unit=line["unit"],
                food_id=line["food_id"],
                confidence=1.0 if line["confidence"] is None else float(line["confidence"]),
                counted=line["state"] != "seasoning",
                grams_reference=_counted_grams(line),
            )
            for line in lines
        ],
        steps=[_step(step) for step in steps],
    )


def _counted_grams(line: Mapping[str, Any]) -> float | None:
    """Les grammes que la fiche compte pour la ligne : le brouillon pèse comme elle ce qui ne change pas."""
    grams = weight_of(line).grams
    return None if grams is None else float(grams)


def _step(step: Mapping[str, Any]) -> StoredStep:
    # La règle de `private.minutes_ecrites` : la base y reconnaît une durée que la correction n'a pas changée.
    minutes = None if step["duration_min"] is None else max(1, ceil(step["duration_min"]))
    origin = None
    if minutes is not None:
        origin = (
            (None if step["time_origin"] is None else TimeOrigin(step["time_origin"]))
            or time_origin_from_duration_source(step["duration_source"])
            or TimeOrigin.WRITTEN
        )
    return StoredStep(
        id=step["id"],
        text=step["text"],
        verb=step["verb"],
        nature=nature_from_load_type(step["load_type"]),
        minutes=minutes,
        time_origin=origin,
        scale_rule=None if step["scale_rule"] is None else ScaleRule(step["scale_rule"]),
        appliance_type=named_appliance(step["appliance_type"]),
        temperature_c=step["temperature_c"],
        verified=not step["needs_check"],
        hands_minutes=None if step["hands_min"] is None else max(1, ceil(step["hands_min"])),
    )


@router.post(
    "/{id}/corrections",
    operation_id="open_recipe_correction",
    summary="Corriger une recette",
    description=(
        "Ouvre le brouillon d'une correction, prérempli de ce que la recette écrit ; il se relit et "
        "s'écrit par `/recipe-drafts/{id}`, puis se garde par `POST …/keeps`. "
        '`If-Match: "v<version>"` porte la `version` lue sur la fiche (`428` sans) ; version périmée : '
        "`412`. `201` et `Location` ; rouvrir le même brouillon pour la même recette rend `200`. Refus : "
        "`404 recette_introuvable` (inconnue ou d'un autre foyer) ; `409 recette_deja_remplacee` pour une "
        "recette du catalogue que le foyer a déjà corrigée (`recipe_id` : sa copie, à corriger à sa place) ; "
        "`409 identifiant_pris` ; `422 recette_hors_bornes` si un brouillon ne tient pas la recette."
    ),
    response_model=DraftVersion,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: ECRITE,
        201: {
            "model": DraftVersion,
            "description": "La correction est ouverte.",
            "headers": {
                **ECRITE["headers"],
                "Location": {"description": "Le brouillon.", "schema": {"type": "string"}},
            },
        },
        **reponses_erreur(400, 403, 404, 409, 412, 422, 428),
    },
)
async def open_recipe_correction(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    recipe_id: Annotated[UUID, Path(alias="id")],
    opening: CorrectionOpening,
) -> DraftVersion:
    expected = exige_une_version(request)
    cursor = member.personne.curseur
    await cursor.execute(HEAD, {"recipe": recipe_id, "household": member.foyer})
    head = await cursor.fetchone()
    if head is None:
        raise INTROUVABLE
    if head["version"] != expected:
        raise _stale(head["version"])
    await cursor.execute(LINES, (recipe_id,))
    lines = await cursor.fetchall()
    await cursor.execute(STEPS, (recipe_id,))
    steps = await cursor.fetchall()
    try:
        content = correction_draft(head, lines, steps)
    except ValidationError as error:
        raise BEYOND_A_DRAFT from error
    # La base revérifie la version : les lignes lues après la tête sont de cette version, ou rien ne s'ouvre.
    await cursor.execute(OPEN, (opening.id, recipe_id, expected, Jsonb(content.model_dump(mode="json"))))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ouvert":
            response.status_code = 201
            response.headers["Location"] = f"/api/v1/recipe-drafts/{opening.id}"
            response.headers["ETag"] = etag_de_version(result["version"])
            return DraftVersion(id=opening.id, version=result["version"])
        case "deja_ouvert":
            response.headers["ETag"] = etag_de_version(result["version"])
            return DraftVersion(id=opening.id, version=result["version"])
        case "version_perimee":
            raise _stale(result["version"])
        case "deja_remplacee":
            raise already_replaced(result["recipe_id"])
        case "identifiant_pris":
            raise IDENTIFIANT_PRIS
        case "recette_introuvable":
            raise INTROUVABLE
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    msg = f"Statut inattendu de la base : {result['status']}."
    raise RuntimeError(msg)
