"""`/api/v1/budget/reviews/{month}` : le point d'un mois bouclé, sa décision, sa validation (B10, spec § 10).

`public.budget_lit_le_point` (0214) calcule tout, à l'heure du serveur ; décider et valider sont des
fonctions SQL (0215) qui jugent la version sous le verrou du foyer. Les routes traduisent leurs statuts en
HTTP et rendent le point relu : ses chiffres bougent tant qu'il n'est pas validé, son `ETag` suit le contenu.
"""

from datetime import date
from typing import Annotated, Any, Final, LiteralString

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.budget_mise_en_place import REFUS, _appelle
from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_contenu,
    exige_une_version,
    repond_ou_304,
)
from popote_api.errors import Probleme, reponses_erreur
from popote_api.schemas.budget_point import DecisionDemandee, PointDuMois, ProblemePointPerime
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneConnectee, PersonneDeLaSession

router = APIRouter(prefix="/budget/reviews", tags=["budget"], route_class=RouteIdempotente)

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
    "point_valide": REFUS["point_valide"],
    "plan_non_pose": (
        409,
        "plan_non_pose",
        "Le budget est en pause : aucun virement ne peut porter « Verser plus ».",
    ),
    "proposition_en_cours": REFUS["proposition_en_cours"],
    "pas_de_manque": (409, "pas_de_manque", "Ce mois n'a pas de manque : il n'y a rien à décider."),
    "coussin_insuffisant": (
        409,
        "coussin_insuffisant",
        "Le coussin ne couvre pas ce manque : « Verser plus » reste possible.",
    ),
    "manque_hors_bornes": (
        409,
        "manque_hors_bornes",
        "Ce manque dépasse ce que « Verser plus » peut demander : il se règle autrement.",
    ),
    "decision_engagee": (
        409,
        "decision_engagee",
        "La hausse acceptée est déjà dans un virement préparé : la décision ne change plus.",
    ),
    "decision_perimee": (
        409,
        "decision_perimee",
        "Les chiffres ont changé depuis la décision : elle se reprend avant de valider le point.",
    ),
    "virement_manquant": (
        409,
        "virement_manquant",
        "Un virement du mois n'est pas arrivé : le point attend qu'il arrive.",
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
DECIDE: Final[LiteralString] = (
    "select public.budget_decide_le_manque(%s::date, %s::text, %s::integer) as resultat"
)
VALIDE: Final[LiteralString] = "select public.budget_valide_le_point(%s::date, %s::integer) as resultat"

REPONSE_DU_POINT: Final[dict[str, Any]] = {
    "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
}


def _premier_du_mois(month: str) -> date:
    annee, mois = month.split("-")
    return date(int(annee), int(mois), 1)


def _refus(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS_DU_POINT:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    return Probleme(*REFUS_DU_POINT[statut])


async def _lit(personne: PersonneConnectee, premier: date) -> dict[str, Any]:
    """Le point tel que le foyer le lit, en JSON."""
    resultat = await _appelle(personne, LIT_LE_POINT, (premier,))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    corps: dict[str, Any] = PointDuMois.model_validate(resultat).model_dump(mode="json")
    return corps


async def _rend_le_point(personne: PersonneConnectee, premier: date, statut: int = 200) -> Response:
    corps = await _lit(personne, premier)
    reponse = JSONResponse(corps, status_code=statut)
    reponse.headers["ETag"] = etag_de_contenu(bytes(reponse.body))
    return reponse


async def _refuse_ou_perime(personne: PersonneConnectee, premier: date, resultat: dict[str, Any]) -> Probleme:
    if resultat["status"] != "point_perime":
        return _refus(resultat)
    courant = await _lit(personne, premier)
    return Probleme(
        412,
        "precondition_echouee",
        "Le point a changé depuis que tu l'as lu : relis-le avant de réessayer.",
        extensions={"current": courant},
    )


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
    corps = await _lit(personne, _premier_du_mois(month))
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)


@router.put(
    "/{month}/decision",
    operation_id="update_budget_review_decision",
    summary="Décider du manque : « Verser plus » ou « Prendre sur le coussin »",
    description=(
        "`cover_from_cushion` : seulement si le coussin couvre le manque (`409 coussin_insuffisant`) ; "
        "aucun virement ne change, le coussin se tire à la validation. `pay_more` : ouvre une proposition "
        "que l'autre accepte ou refuse (`/budget/proposals/{id}/answers`) ; acceptée, la part de chacun "
        "s'ajoute au premier virement pas encore préparé ; d'ici là rien ne bouge (`409 "
        "proposition_en_cours` si une autre proposition attend). Changer de décision ferme la hausse "
        "proposée ; une hausse déjà dans un virement préparé ne change plus (`409 decision_engagee`). "
        "`409 pas_de_manque`, `409 point_valide` ; un virement du mois pas arrivé : `409 "
        'virement_manquant`, le point attend. `If-Match: "v<version>"` ; version périmée : `412` '
        "avec le point à jour. Redemander la décision en place ne change rien."
    ),
    response_model=PointDuMois,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: REPONSE_DU_POINT,
        412: {"model": ProblemePointPerime, "description": "Le point a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def decide_le_manque(
    corps: DecisionDemandee, request: Request, personne: PersonneDeLaSession, month: MoisDuPoint
) -> Response:
    premier = _premier_du_mois(month)
    resultat = await _appelle(personne, DECIDE, (premier, corps.choice, exige_une_version(request)))
    if resultat["status"] != "ok":
        raise await _refuse_ou_perime(personne, premier, resultat)
    return await _rend_le_point(personne, premier)


@router.post(
    "/{month}/validations",
    operation_id="create_budget_review_validation",
    summary="Valider le point",
    description=(
        "Par l'un des deux, sans attendre l'accord sur « Verser plus ». La décision se fige, jamais les "
        "montants, avec la date des chiffres ; « Prendre sur le coussin » le tire alors, une fois "
        "(`409 coussin_insuffisant` s'il a baissé depuis). Une décision prise sur d'autres chiffres se "
        "reprend d'abord (`409 decision_perimee`) ; un manque disparu la fait tomber. Un point sans "
        "décision se valide : le manque reste affiché. Tant qu'un virement du mois n'est pas arrivé, "
        "le point attend (`409 virement_manquant`) : son reste ne compte que l'argent arrivé. "
        '`If-Match: "v<version>"` ; version périmée : `412` avec le point à jour. Rejouée sur un point '
        "validé : `200`."
    ),
    status_code=201,
    response_model=PointDuMois,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {**REPONSE_DU_POINT, "model": PointDuMois, "description": "Déjà validé : rien n'a changé."},
        201: REPONSE_DU_POINT,
        412: {"model": ProblemePointPerime, "description": "Le point a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def valide_le_point(request: Request, personne: PersonneDeLaSession, month: MoisDuPoint) -> Response:
    premier = _premier_du_mois(month)
    resultat = await _appelle(personne, VALIDE, (premier, exige_une_version(request)))
    if resultat["status"] != "ok":
        raise await _refuse_ou_perime(personne, premier, resultat)
    return await _rend_le_point(personne, premier, 200 if resultat["replayed"] else 201)
