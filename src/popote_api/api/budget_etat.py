"""`GET /api/v1/me/budget` : l'état du Budget en une lecture, projeté sur la personne (B1).

Une requête SQL : `public.budget_etat()` lie d'abord un membre arrivé sans place (au retour d'un membre, le
budget en pause se repose dès que l'un des deux le lit, § 11.5), ouvre le mois courant s'il ne l'est pas (la
première lecture du mois écrit, les suivantes non) puis calcule tout. La route ne décide de rien.
"""

from typing import Final, LiteralString

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.budget_mise_en_place import _refuse
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import reponses_erreur
from popote_api.schemas.budget_etat import EtatDuBudget
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/me", tags=["budget"])

LIT_L_ETAT: Final[LiteralString] = "select public.budget_etat() as resultat"


@router.get(
    "/budget",
    operation_id="get_my_budget",
    summary="L'état du Budget : l'écran, la bulle, la tuile",
    description=(
        "Tout ce que l'écran Budget lit : le bloc « Pour finir le mois », les deux virements (la personne "
        "d'abord), les postes, les charges fixes, la banque, la chose à faire (`bubble`) et la tuile de "
        "l'accueil. Aucun texte rédigé. Tout le foyer lit tout ; rien d'un autre foyer. La première "
        "lecture d'un mois l'ouvre. Un membre arrivé sans place y est lié : au retour d'un membre, un "
        "budget en pause se lit `drafting`, à reposer. `403 aucun_foyer` sans foyer."
    ),
    response_model=EtatDuBudget,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def lit_l_etat_du_budget(request: Request, personne: PersonneDeLaSession) -> Response:
    await personne.curseur.execute(LIT_L_ETAT)
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if ligne["resultat"] is None:
        raise _refuse({"status": "aucun_foyer"})
    corps = EtatDuBudget.model_validate(ligne["resultat"]).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)
