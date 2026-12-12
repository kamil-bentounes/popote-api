"""Changer un repas de la semaine (plan « Semaine et Frigo », W12, S3 ; spec § 5.2).

« Un autre plat » : `public.plats_pour_un_repas` (0280) rend en une requête, à l'heure de la base, les plats
qu'on peut poser sur un repas d'un membre du foyer, avec la part que le serveur poserait. Le repas d'une
personne d'un autre foyer se lit comme celui d'une inconnue : `404`, sans rien révéler.

La feuille d'un repas : `public.change_un_repas` (0281) écrit la feuille de chaque convive envoyé, ou rien.
Déplacer : `public.deplace_un_repas` (0282) glisse une carte sur un autre repas pour chacun de ses convives,
en l'échangeant avec ce qui s'y trouvait, ou rien. Un refus lève `Probleme` avant que `RouteIdempotente` garde
la réponse ; les `409` portent la semaine relue.
"""

from collections.abc import Mapping
from datetime import date
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from popote_api.api.semaine import week_of, week_patch_of
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.moment import Repas
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.repas_semaine import (
    MealChange,
    MealChanged,
    MealChoices,
    MealMove,
    MealMoved,
    ProblemeDuChangement,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(tags=["semaine"], route_class=RouteIdempotente)

READ_CHOICES: Final[LiteralString] = "select public.plats_pour_un_repas(%s, %s, %s) as result"
CHOICE_REFUSALS: Final[Mapping[str, Probleme]] = {
    "aucun_foyer": Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER),
    "introuvable": Probleme(404, "introuvable", "Cette personne n'est pas de ton foyer."),
    "cible_impossible": Probleme(
        422, "cible_impossible", "Ce repas ne se change plus : il est passé, ou au-delà de la semaine."
    ),
}
WRITE_CHANGE: Final[LiteralString] = "select public.change_un_repas(%s, %s, %s, %s) as result"
# Le statut rendu par la base : le statut HTTP, le texte. Le code est le statut.
CHANGE_REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    "aucun_foyer": (403, AUCUN_FOYER),
    "donnees_invalides": (422, "Certaines données ne sont pas valides."),
    "identifiant_deja_utilise": (409, "Cet identifiant est déjà pris."),
    "introuvable": (404, "Cette personne n'est pas de ton foyer."),
    "cible_impossible": (
        422,
        "Ce repas ne se change pas ainsi : rien n'y est prévu, ou il est au-delà de la semaine.",
    ),
    "repas_passe": (422, "Ce repas est passé."),
    "trop_tard": (422, "Ce plat ne sera plus bon ce jour-là."),
    "semaine_changee": (409, "La semaine a changé. Voici la nouvelle."),
    "repas_note": (409, "Ce repas est déjà noté."),
    "plus_de_part": (409, "Il n'y a plus de part de ce plat."),
}
WRITE_MOVE: Final[LiteralString] = "select public.deplace_un_repas(%s, %s, %s) as result"
MOVE_REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    status: CHANGE_REFUSALS[status]
    for status in (
        "aucun_foyer",
        "donnees_invalides",
        "identifiant_deja_utilise",
        "introuvable",
        "repas_passe",
        "trop_tard",
        "semaine_changee",
    )
} | {
    "cible_impossible": (
        422,
        "Ce repas ne se déplace pas ainsi : rien n'y est prévu, c'est le même, "
        "ou il est au-delà de la semaine.",
    ),
    "repas_note": (409, "L'un des repas est noté, ou « pas là »."),
}
# Ce que la base rend avec le refus, tel quel dans le problème.
REFUSAL_FIELDS: Final = ("person_ids", "dish_id", "due_on", "parts")


@router.get(
    "/meal-choices",
    operation_id="get_meal_choices",
    summary="Les plats qu'on peut poser sur un repas de la semaine",
    description=(
        "Un plat par entrée, s'il a une part libre et encore bonne ce jour-là : le frigo d'abord, avec le "
        "mot d'urgence ; une part du congélateur dit le jour où la sortir (`take_out_on`), ou qu'elle sera "
        "encore congelée sur un repas d'aujourd'hui (`still_frozen`). `portion_id` est la part que le "
        "serveur poserait. `person_id` (soi par défaut) : un membre du foyer ; une autre personne, `404`. "
        "Un repas passé ou au-delà d'aujourd'hui + 6 : `422 cible_impossible`."
    ),
    response_model=MealChoices,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 404, 412, 422),
    },
)
async def read_meal_choices(
    request: Request,
    member: PersonneDuFoyer,
    day: Annotated[date, Query(description="Le jour du repas (Paris).")],
    meal: Annotated[Repas, Query(description="Le repas.")],
    person_id: Annotated[
        UUID | None, Query(description="Le convive ; la personne connectée par défaut.")
    ] = None,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_CHOICES, (day, meal, person_id))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result = row["result"]
    if result["status"] != "ok":
        raise CHOICE_REFUSALS[result["status"]]
    body = MealChoices.model_validate(result).model_dump(mode="json", by_alias=True)
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.post(
    "/meal-changes",
    operation_id="change_meal",
    summary="Écrire la feuille d'un repas de la semaine",
    description=(
        "Pour chaque convive envoyé, à la version lue de sa case : un plat (`portion`, le serveur choisit la "
        "part sans `portion_id`), « Autre chose » (`other`), « Je ne mange pas là » (`away`) ou « Vider » "
        "(`empty`). Tout ou rien. `consequences` dit ce que le changement fait aux parts. Le même `id` "
        "renvoyé n'écrit rien de plus (`200`, `already_done`). Les `409` portent la semaine relue "
        "(`week_patch`) : `semaine_changee` (une case a changé depuis la lecture), `repas_note` "
        "(`person_ids`), `plus_de_part` (`person_ids`, `dish_id`). `422` : `trop_tard` (`dish_id`, "
        "`due_on`), `repas_passe`, `cible_impossible` (au-delà d'aujourd'hui + 6, ou vider un repas vide). "
        "Un convive d'un autre foyer : `404`."
    ),
    status_code=201,
    response_model=MealChanged,
    responses={
        201: {"description": "La feuille est écrite."},
        200: {"model": MealChanged, "description": "Déjà fait : rien n'a changé (`outcome: already_done`)."},
        409: {
            "model": ProblemeDuChangement,
            "description": (
                "La semaine a changé, un repas est noté, plus de part (avec `week_patch`) ; identifiant pris "
                "(`identifiant_deja_utilise`) ; ou un envoi en cours (`requete_en_cours`)."
            ),
        },
        422: {
            "model": ProblemeDuChangement,
            "description": "Corps invalide, `trop_tard`, `repas_passe` ou `cible_impossible`.",
        },
        **reponses_erreur(403, 404),
    },
)
async def change_meal(body: MealChange, response: Response, member: PersonneDuFoyer) -> MealChanged:
    persons = [guest.model_dump(mode="json") for guest in body.persons]
    result = await write_to_week(
        member, WRITE_CHANGE, (body.id, body.day, body.meal, Jsonb(persons)), CHANGE_REFUSALS, response
    )
    return MealChanged.model_validate(result)


@router.post(
    "/meal-moves",
    operation_id="move_meal",
    summary="Déplacer une carte sur un autre repas de la semaine",
    description=(
        "La carte du repas `from` glisse sur le repas `to`, pour chacun de ses convives (les mêmes des deux "
        "côtés, chacun à la version lue de ses deux cases) ; ce qui était prévu à l'arrivée prend sa place. "
        "Tout ou rien. `consequences` : une part congelée qui change de jour se sort la veille "
        "(`take_out_needed`) ; posée sur un repas d'aujourd'hui, elle est permise, encore congelée. Le même "
        "`id` renvoyé ne déplace rien de plus (`200`, `already_done`). Les `409` portent la semaine relue "
        "(`week_patch`) : `semaine_changee`, `repas_note` (`person_ids` : un des repas est noté ou "
        "« pas là » pour eux). `422` : `trop_tard` (`dish_id`, `due_on` : une part ne se pose pas après "
        "sa date), `repas_passe`, `cible_impossible` (rien de prévu au départ, le même repas, au-delà "
        "d'aujourd'hui + 6). Un convive d'un autre foyer : `404`."
    ),
    status_code=201,
    response_model=MealMoved,
    responses={
        201: {"description": "La carte est déplacée."},
        200: {"model": MealMoved, "description": "Déjà fait : rien n'a changé (`outcome: already_done`)."},
        409: {
            "model": ProblemeDuChangement,
            "description": (
                "La semaine a changé, un repas est noté ou « pas là » (avec `week_patch`) ; identifiant pris "
                "(`identifiant_deja_utilise`) ; ou un envoi en cours (`requete_en_cours`)."
            ),
        },
        422: {
            "model": ProblemeDuChangement,
            "description": "Corps invalide, `trop_tard`, `repas_passe` ou `cible_impossible`.",
        },
        **reponses_erreur(403, 404),
    },
)
async def move_meal(body: MealMove, response: Response, member: PersonneDuFoyer) -> MealMoved:
    ends = (Jsonb(body.from_.model_dump(mode="json")), Jsonb(body.to.model_dump(mode="json")))
    result = await write_to_week(member, WRITE_MOVE, (body.id, *ends), MOVE_REFUSALS, response)
    return MealMoved.model_validate(result)


async def write_to_week(
    member: MembreDuFoyer,
    query: LiteralString,
    params: tuple[object, ...],
    refusals: Mapping[str, tuple[int, str]],
    response: Response,
) -> dict[str, Any]:
    """Appelle la fonction d'écriture ; rend son résultat avec le morceau de semaine, ou lève son refus."""
    cursor = member.personne.curseur
    await cursor.execute(query, params)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] != "ok":
        raise _refusal(result, refusals)
    if result["outcome"] == "already_done":
        response.status_code = 200
    return result | {"week_patch": week_patch_of(week_of(result["week"]))}


def _refusal(result: Mapping[str, Any], refusals: Mapping[str, tuple[int, str]]) -> Probleme:
    status = result["status"]
    if status not in refusals:
        msg = f"Statut inattendu de la base : {status}."
        raise RuntimeError(msg)
    http, detail = refusals[status]
    extensions = {field: result[field] for field in REFUSAL_FIELDS if field in result}
    if "week" in result:
        extensions["week_patch"] = week_patch_of(week_of(result["week"])).model_dump(mode="json")
    return Probleme(http, status, detail, extensions=extensions or None)
