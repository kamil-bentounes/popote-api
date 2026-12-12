"""« Je ne note pas ce jour » et les parts prises (plan « Semaine et Frigo », W13c2, W13c3 ; spec § 4.5).

Marquer un jour : `public.marque_un_jour` (0289) écrit ou efface la marque de la personne connectée, et d'elle
seule ; le jour sort des cartes de rattrapage, de la bulle 4 et des relances. `PUT` et `DELETE` sont
idempotents par nature ; le `PUT` porte sa clé comme tout `PUT` neuf (§ 3.5). Lire ses parts prises :
`public.lit_les_parts_prises` (0289) marque lus les avis de la bulle `part_taken` ; un avis d'un autre est
introuvable. Un refus lève `Probleme` avant que `RouteIdempotente` garde la réponse.
"""

from collections.abc import Mapping
from datetime import date
from typing import Final, LiteralString

from fastapi import APIRouter, Response

from popote_api.api.repas_semaine import write_to_week
from popote_api.errors import AUCUN_FOYER, reponses_erreur
from popote_api.schemas.jours_et_prises import DayMarked, TakenNoticesDone, TakenNoticesRead
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["semaine"], route_class=RouteIdempotente)

WRITE_MARK: Final[LiteralString] = "select public.marque_un_jour(%s, %s) as result"
# Le statut rendu par la base : le statut HTTP, le texte. Le code est le statut.
MARK_REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    "aucun_foyer": (403, AUCUN_FOYER),
    "cible_impossible": (422, "Ce jour ne se marque pas : il a plus de 7 jours, ou il est à venir."),
}
READ_NOTICES: Final[LiteralString] = "select public.lit_les_parts_prises(%s) as result"
NOTICE_REFUSALS: Final[Mapping[str, tuple[int, str]]] = {
    "aucun_foyer": (403, AUCUN_FOYER),
    "introuvable": (404, "Cet avis est introuvable."),
}
MARK_DESCRIPTION: Final = (
    "Pour la personne connectée seulement, d'aujourd'hui à 7 jours en arrière : le jour sort des cartes "
    "de rattrapage, de la bulle 4 et des relances, sans devenir complet. Le rejouer ne change rien "
    "(`already_done`). `422 cible_impossible` : un jour de plus de 7 jours, ou à venir."
)


@router.put(
    "/day-marks/{day}",
    operation_id="mark_day",
    summary="Je ne note pas ce jour",
    description=MARK_DESCRIPTION,
    response_model=DayMarked,
    responses=reponses_erreur(403, 422),
)
async def mark_day(day: date, response: Response, member: PersonneDuFoyer) -> DayMarked:
    result = await write_to_week(member, WRITE_MARK, (day, True), MARK_REFUSALS, response)
    return DayMarked.model_validate(result)


@router.delete(
    "/day-marks/{day}",
    operation_id="unmark_day",
    summary="Je le note finalement",
    description=MARK_DESCRIPTION,
    response_model=DayMarked,
    responses=reponses_erreur(403, 422),
)
async def unmark_day(day: date, response: Response, member: PersonneDuFoyer) -> DayMarked:
    result = await write_to_week(member, WRITE_MARK, (day, False), MARK_REFUSALS, response)
    return DayMarked.model_validate(result)


@router.post(
    "/taken-notices/reads",
    operation_id="read_taken_notices",
    summary="J'ai vu les parts qu'on m'a prises",
    description=(
        "« Je regarde » sur la bulle `part_taken` : les avis envoyés (`bubble.ids`) sont lus, la bulle "
        "ne les dit plus. Aucune notification n'est jamais envoyée pour eux. Renvoyés, rien ne change "
        "(`already_done`). Un avis d'un autre membre, d'un autre foyer ou inconnu : `404`, et aucun n'est lu."
    ),
    response_model=TakenNoticesDone,
    responses=reponses_erreur(403, 404, 422),
)
async def read_taken_notices(
    body: TakenNoticesRead, response: Response, member: PersonneDuFoyer
) -> TakenNoticesDone:
    result = await write_to_week(member, READ_NOTICES, (body.ids,), NOTICE_REFUSALS, response)
    return TakenNoticesDone.model_validate(result)
