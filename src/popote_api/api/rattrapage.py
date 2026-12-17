"""Rattraper un repas (plan « Semaine et Frigo », W13, S4 ; spec § 5.3).

Les cartes : `public.repas_a_rattraper_de` (0287, 0887) rend en une requête, à l'heure de la base, les repas
passés et pas notés d'un membre du foyer (soi par défaut), ou la carte d'un seul repas, même passé par « Je ne
sais plus ». La réponse à une carte :
`public.rattrape_un_repas` (0288) écrit « Oui, mangé », « Rien » (avec le devenir de la part prévue, D20) ou
« Je ne sais plus », ou rien. Une personne d'un autre foyer se lit et s'écrit comme une inconnue : `404`, sans
rien révéler. Un refus lève `Probleme` avant que `RouteIdempotente` garde la réponse ; les `409` portent la
semaine relue.
"""

from collections.abc import Mapping
from datetime import date
from typing import Annotated, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.repas_semaine import write_to_week
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.moment import Repas
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.rattrapage import CatchUp, CatchUpAnswer, CatchUpAnswered, ProblemeDuRattrapage
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(tags=["semaine"], route_class=RouteIdempotente)

NOT_FOUND: Final = "Cette personne n'est pas de ton foyer."
DAY_AND_MEAL_TOGETHER: Final = "Le jour et le repas se donnent ensemble."
READ_CARDS: Final[LiteralString] = "select public.repas_a_rattraper_de(%s, %s, %s) as result"
CARD_REFUSALS: Final[Mapping[str, Probleme]] = {
    "aucun_foyer": Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER),
    "donnees_invalides": Probleme(
        422,
        "donnees_invalides",
        DAY_AND_MEAL_TOGETHER,
        errors=[
            {"parameter": {"name": name, "in": "query"}, "message": DAY_AND_MEAL_TOGETHER}
            for name in ("day", "meal")
        ],
    ),
    "introuvable": Probleme(404, "introuvable", NOT_FOUND),
}
WRITE_ANSWER: Final[LiteralString] = "select public.rattrape_un_repas(%s, %s, %s, %s, %s, %s, %s) as result"
# Le statut rendu par la base : le statut HTTP, le texte. Le code est le statut.
ANSWER_REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    "aucun_foyer": (403, AUCUN_FOYER),
    "donnees_invalides": (422, "Certaines données ne sont pas valides."),
    "identifiant_deja_utilise": (409, "Cet identifiant est déjà pris."),
    "introuvable": (404, NOT_FOUND),
    "cible_impossible": (
        422,
        "Ce repas ne se rattrape pas : il est à venir, de plus de 7 jours, ou rien n'y était prévu.",
    ),
    "semaine_changee": (409, "La semaine a changé. Voici la nouvelle."),
    "repas_note": (409, "Ce repas est déjà noté."),
    "plus_de_part": (409, "Il n'y a plus de part de ce plat."),
    "part_non_eligible": (409, "La part prévue ne prend pas ce devenir."),
}


@router.get(
    "/me/catch-up",
    operation_id="get_catch_up",
    summary="Les repas à rattraper",
    description=(
        "Une carte par repas passé et pas noté des 7 derniers jours, du plus ancien au plus récent, sans les "
        "jours marqués « je ne note pas » ni les cartes passées par « je ne sais plus ». Chaque carte dit ce "
        "qui était prévu, et la part d'origine même partie depuis. `for_person_id` (soi par défaut) : un "
        "membre du foyer ; une autre personne, `404`. `day` et `meal`, ensemble : la carte de ce seul repas "
        "s'il est encore à noter, même passé par « je ne sais plus » (le détail du jour le note encore), ou "
        "aucune ; un seul des deux, `422`."
    ),
    response_model=CatchUp,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 404, 412, 422),
    },
)
async def read_catch_up(
    request: Request,
    member: PersonneDuFoyer,
    for_person_id: Annotated[
        UUID | None, Query(description="Le membre dont on lit les cartes ; la personne connectée par défaut.")
    ] = None,
    day: Annotated[
        date | None, Query(description="Le jour du seul repas à lire (Paris), avec `meal`.")
    ] = None,
    meal: Annotated[Repas | None, Query(description="Le seul repas à lire, avec `day`.")] = None,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(READ_CARDS, (for_person_id, day, meal))
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result = row["result"]
    if result["status"] != "ok":
        raise CARD_REFUSALS[result["status"]]
    body = CatchUp.model_validate(result).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.post(
    "/catch-up-answers",
    operation_id="answer_catch_up",
    summary="Répondre à une carte de rattrapage",
    description=(
        "Pour soi ou un membre du foyer, à la version lue de la carte : « Oui, mangé » (`eaten_planned` : la "
        "part d'origine si elle est encore là, même à jeter ; sinon une part libre et bonne du même plat), "
        "« Rien » (`nothing`, et le devenir de la part prévue : `part_fate`), « Je ne sais plus » (`skip` : "
        "la carte ne revient pas, le jour reste incomplet). La saisie porte qui l'a notée. Le même `id` "
        "renvoyé n'écrit rien de plus (`200`, `already_done`). Les `409` portent la semaine relue "
        "(`week_patch`) : `semaine_changee` (la case a changé depuis la lecture), `repas_note`, "
        "`plus_de_part` (`dish_id`), `part_non_eligible` (`parts`). `422 cible_impossible` : un "
        "repas à venir ou de plus de 7 jours, ou « Oui, mangé » sans plat prévu. Une personne d'un autre "
        "foyer : `404`."
    ),
    status_code=201,
    response_model=CatchUpAnswered,
    responses={
        201: {"description": "La réponse est écrite."},
        200: {
            "model": CatchUpAnswered,
            "description": "Déjà fait : rien n'a changé (`outcome: already_done`).",
        },
        409: {
            "model": ProblemeDuRattrapage,
            "description": (
                "La case a changé, le repas est noté, plus de part, la part prévue ne prend pas ce devenir "
                "(avec `week_patch`) ; identifiant pris (`identifiant_deja_utilise`) ; ou un envoi en cours "
                "(`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 404, 422),
    },
)
async def answer_catch_up(
    body: CatchUpAnswer, response: Response, member: PersonneDuFoyer
) -> CatchUpAnswered:
    result = await write_to_week(
        member,
        WRITE_ANSWER,
        (body.id, body.person_id, body.day, body.meal, body.slot_version, body.answer, body.part_fate),
        ANSWER_REFUSALS,
        response,
    )
    return CatchUpAnswered.model_validate(result)
