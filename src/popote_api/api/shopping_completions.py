"""« J'ai fini » : quitter le magasin sans avoir tout pris (spec Cuisiner § 9.5).

`POST /api/v1/cooking-sessions/{id}/shopping-completions` règle d'un seul choix les articles qui restent à la
session (`public.cuisiner_finit_les_courses`, 0380) et rend son état, avec les lignes qui la retiennent
encore. Il exige une clé d'idempotence ; rejoué sous une autre clé, le même choix ne trouve plus rien à
écrire.
"""

from typing import Annotated, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path

from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.shopping_list import FinishedShopping, ShoppingCompletion
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

FINISH: Final[LiteralString] = "select public.cuisiner_finit_les_courses(%s, %s) as result"


@router.post(
    "/{id}/shopping-completions",
    operation_id="finish_shopping",
    summary="Dire « J'ai fini » des courses d'une session",
    description=(
        "Toujours permis avant la cuisine, même sans reste. Le choix vaut pour les articles qui restent à "
        "la session (pas ceux ajoutés à la main) : `have_them` les passe dans « Déjà chez toi » sans rien "
        "ajouter au placard ; `keep_them` en fait des lignes « à reprendre », qui restent sur la liste "
        "après la session ; `remove` les retire, et la recette le note. Un ingrédient qui compte (poids "
        "inconnu, ou au moins 5 % du poids du plat) n'est ni gardé à part ni retiré : il reste dans "
        "`blocking`, et la session n'est pas prête. Une session d'un autre foyer est un `404` ; en "
        "cuisine ou close : `409 session_etat_incompatible` avec `state`."
    ),
    response_model=FinishedShopping,
    responses=reponses_erreur(400, 403, 404, 409, 422),
)
async def finish_shopping(
    member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")], completion: ShoppingCompletion
) -> FinishedShopping:
    curseur = member.personne.curseur
    await curseur.execute(FINISH, (session_id, completion.mode))
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result = row["result"]
    match result["status"]:
        case "ok":
            return FinishedShopping(state=result["state"], blocking=result["blocking"])
        case "session_introuvable":
            raise Probleme(404, "session_introuvable", "Cette session n'existe pas.")
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "La cuisine est lancée ou la session est close : ses courses sont finies.",
                extensions={"state": result["state"]},
            )
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case status:
            msg = f"Statut inattendu de la base : {status}."
            raise RuntimeError(msg)
