"""`/api/v1/budget/reviews/{month}` : le point d'un mois bouclé (B10, spec Budget § 10).

`public.budget_lit_le_point` (0214) calcule tout, à l'heure du serveur ; la route traduit son statut en HTTP.
Le point se relit toujours : ses chiffres bougent tant qu'il n'est pas validé, son `ETag` suit le contenu.
"""

from datetime import date
from typing import Annotated, Final, LiteralString

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.budget_mise_en_place import REFUS
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import Probleme, reponses_erreur
from popote_api.schemas.budget_point import PointDuMois
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/budget/reviews", tags=["budget"])

REFUS_DU_POINT: Final[dict[str, tuple[int, str, str]]] = {
    "aucun_foyer": REFUS["aucun_foyer"],
    "aucune_place": REFUS["aucune_place"],
    "budget_non_pose": (409, "plan_non_pose", "Le budget n'est pas posé : il n'a pas encore de point."),
    "point_introuvable": (
        404,
        "point_introuvable",
        "Ce mois n'a pas de point : il précède le premier virement, ou il n'est pas encore venu.",
    ),
    "point_pas_encore_du": (
        404,
        "point_pas_encore_du",
        "Le point de ce mois vient le 1er du mois suivant, après la lecture du matin du compte joint.",
    ),
}

MoisDuPoint = Annotated[
    str,
    Path(
        pattern=r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$",
        description="Le mois bouclé, `YYYY-MM`.",
        examples=["2026-11"],
    ),
]

LIT_LE_POINT: Final[LiteralString] = "select public.budget_lit_le_point(%s::date) as resultat"


@router.get(
    "/{month}",
    operation_id="get_budget_review",
    summary="Le point d'un mois bouclé",
    description=(
        "Dû le 1er du mois suivant : après la lecture du matin du compte joint, à midi si elle a échoué ou "
        "manque, dès minuit sans banque. Par poste le dépensé validé sur le prévu, les charges fixes, les "
        "autres dépenses, le reste ou le manque, le coussin au centime, de quand datent les chiffres, ce qui "
        "reste à ranger ; pour un manque, « Verser plus » (les parts de chacun, à l'euro supérieur) et "
        "« Prendre sur le coussin » s'il couvre. Tout le foyer lit le même point."
    ),
    response_model=PointDuMois,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 404, 409, 412),
    },
)
async def lit_le_point(request: Request, personne: PersonneDeLaSession, month: MoisDuPoint) -> Response:
    annee, mois = month.split("-")
    await personne.curseur.execute(LIT_LE_POINT, (date(int(annee), int(mois), 1),))
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat = ligne["resultat"]
    statut = resultat["status"]
    if statut != "ok":
        if statut not in REFUS_DU_POINT:
            msg = f"Statut inattendu de la base : {statut}."
            raise RuntimeError(msg)
        raise Probleme(*REFUS_DU_POINT[statut])
    corps = PointDuMois.model_validate(resultat).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)
