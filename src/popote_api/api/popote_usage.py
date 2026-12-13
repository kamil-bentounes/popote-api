"""`/api/v1/me/popote-usage` : le compteur de « Popote et moi » (R7, spec foyer-réglages § 9.1).

La même lecture que `GET /assistant/limite` (`public.ia_limite()`, 0323), mise à la forme de l'écran : les
restes du jour et du mois en pourcentages (aucun plafond chiffré, B4), leur retour, la limite qui bloque.
"""

from typing import Final, Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import reponses_erreur
from popote_api.formats import jour_a_paris
from popote_api.ia import limite
from popote_api.schemas.assistant import AssistantLimit, PopoteUsage, UsageMonth, UsageToday
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me", tags=["assistant"])

# Les causes qui sont des limites du foyer ; le plafond global, comme celui du foyer, repart avec le mois.
BLOCKING: Final[dict[str, Literal["today", "month"]]] = {"day": "today", "month": "month", "global": "month"}


@router.get(
    "/popote-usage",
    operation_id="get_my_popote_usage",
    summary="Ce que le foyer a demandé à Popote",
    description=(
        "Le même compteur pour les deux membres du foyer, en pourcentages du plafond payant : ce qui "
        "reste aujourd'hui (jusqu'au prochain 6 h de Paris) et ce mois-ci (jusqu'au 1er), et la limite "
        "atteinte qui fait taire Popote. Non mis en cache ; `ETag` pour les lectures conditionnelles. "
        "`403 aucun_foyer` sans foyer."
    ),
    response_model=PopoteUsage,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def read_popote_usage(request: Request, member: PersonneDuFoyer) -> Response:
    reading = await limite.read(member.personne.curseur)
    body = _usage(reading.limit).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


def _usage(limit: AssistantLimit) -> PopoteUsage:
    today = (
        None
        if limit.remaining_day_pct is None or limit.day_back_at is None
        else UsageToday(remaining=limit.remaining_day_pct, unit="percent", resets_at=limit.day_back_at)
    )
    month = (
        None
        if limit.remaining_month_pct is None or limit.month_back_at is None
        else UsageMonth(
            remaining=limit.remaining_month_pct, unit="percent", resets_on=jour_a_paris(limit.month_back_at)
        )
    )
    # En `reduced`, un maillon plus léger répond encore : rien ne bloque.
    blocking = BLOCKING.get(limit.cause or "") if limit.mode == "rest" else None
    return PopoteUsage(today=today, month=month, blocking=blocking, warn_threshold=limit.warn_below_pct)
