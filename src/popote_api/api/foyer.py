"""Le foyer de la personne connectée : `GET /api/v1/household` (ses membres),
`DELETE /api/v1/household/members/{member_id}` (le responsable retire l'autre) et
`POST /api/v1/me/household-departure` (le quitter).

Le départ n'a pas d'`Idempotency-Key` (exemption écrite dans `tests/unit/test_posts_idempotents.py`) : il
efface les réponses gardées de la personne (C6), et le rejouer rend `403 aucun_foyer`.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import (
    AUCUN_FOYER,
    CODE_AUCUN_FOYER,
    DEFI_D_AUTHENTIFICATION,
    PAS_DE_SESSION,
    REAUTHENTIFICATION_REQUISE,
    Probleme,
    reponses_erreur,
)
from popote_api.infra.file_d_envoi import vide_la_file_apres_la_reponse
from popote_api.schemas.foyer import DepartDuFoyer, Foyer
from popote_api.security.reauth import EXIGE_UNE_REAUTHENTIFICATION
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/household", tags=["foyer"])
routeur_du_depart = APIRouter(prefix="/me/household-departure", tags=["foyer"])

# Sous la RLS de la personne : `household` et `user_profile` ne rendent que son foyer. Le responsable d'abord,
# puis l'ancienneté : l'ordre ne dépend pas de la base.
LIT_LE_FOYER: Final[LiteralString] = """
    select h.id as household_id, h.name as household_name, public.places_du_foyer() as seats,
           p.id, nullif(btrim(p.display_name), '') as first_name, p.role, p.id = auth.uid() as is_me
      from public.household h
      join public.user_profile p on p.household_id = h.id
     order by (p.role = 'owner') desc, p.created_at, p.id
"""


def _corps(lignes: list[dict[str, Any]]) -> dict[str, Any]:
    tete = lignes[0]
    foyer = Foyer.model_validate(
        {
            "id": tete["household_id"],
            "name": tete["household_name"],
            "seats": tete["seats"],
            "members": [
                {
                    "id": ligne["id"],
                    "first_name": ligne["first_name"],
                    "role": ligne["role"],
                    "is_me": ligne["is_me"],
                }
                for ligne in lignes
            ],
        }
    )
    return foyer.model_dump(mode="json")


@router.get(
    "",
    operation_id="get_household",
    summary="Le foyer de la personne connectée",
    description=(
        "Le foyer, ses places et ses membres, le responsable (`owner`) d'abord. "
        "`403 aucun_foyer` sans profil."
    ),
    response_description="Le foyer et ses membres.",
    response_model=Foyer,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def lire_le_foyer(request: Request, membre: PersonneDuFoyer) -> Response:
    curseur = membre.personne.curseur
    await curseur.execute(LIT_LE_FOYER)
    lignes = await curseur.fetchall()
    if not lignes:
        # Le profil a disparu entre sa lecture et celle du foyer (un effacement en cours).
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    corps = _corps(lignes)
    etag = etag_de_contenu(bytes(JSONResponse(corps).body))
    return repond_ou_304(request, etag, corps)


# Le départ copie toutes les données de la personne : plus que les 8 s d'une transaction de personne
# (un foyer de trois ans part en moins de 15 s, docs/securite.md § 4.28), moins que les 25 s de la
# requête. Le délai d'une instruction est armé à son début : il se pose avant l'appel.
DELAI_DU_DEPART: Final[LiteralString] = "set local statement_timeout = '20s'"
QUITTE: Final[LiteralString] = "select issue, left_at, scheduled_deletion_at from public.quitte_le_foyer()"
RETIRE: Final[LiteralString] = "select issue from public.retire_un_membre(%s, %s)"
RESERVE_AU_RESPONSABLE: Final = Probleme(
    403, "reserve_au_responsable", "Seul le responsable du foyer peut retirer l'autre personne."
)


async def responsable_du_foyer(membre: PersonneDuFoyer) -> MembreDuFoyer:
    """Exige le rôle `owner` : un membre est refusé avant qu'on lui demande une preuve récente.

    Lu sans verrou, pour la réponse ; `retire_un_membre` le relit sous le verrou du foyer."""
    if membre.role != "owner":
        raise RESERVE_AU_RESPONSABLE
    return membre


@router.delete(
    "/members/{member_id}",
    operation_id="remove_household_member",
    summary="Retirer l'autre personne du foyer",
    description=(
        "Réservé au responsable (`403 reserve_au_responsable`, vérifié avant la preuve), puis une "
        "réauthentification de moins de 5 minutes (`403 reauthentification_requise`). La personne "
        "retirée sort du foyer comme si elle le quittait (copie de ses données, liens révoqués, compte "
        "et clés gardés 30 jours) ; toutes ses sessions et ses codes de connexion en attente sont "
        "fermés, et elle est prévenue par mail après la réponse. Se viser soi-même : `409 "
        "retrait_de_soi`. Un identifiant inconnu et celui d'un autre foyer rendent le même `404 "
        "membre_introuvable`. Sans `Idempotency-Key` : rejouer rend `404 membre_introuvable`."
    ),
    status_code=204,
    response_class=Response,
    response_description="La personne est retirée du foyer.",
    responses=reponses_erreur(403, 404, 409, 422),
)
async def retire_un_membre(
    request: Request,
    responsable: Annotated[MembreDuFoyer, Depends(responsable_du_foyer)],
    _preuve: Annotated[None, EXIGE_UNE_REAUTHENTIFICATION],
    member_id: Annotated[UUID, Path(description="UUID de la personne à retirer.")],
    taches: BackgroundTasks,
) -> None:
    # Comme le départ : la transaction de la session, et le délai de la copie des données.
    curseur = responsable.personne.curseur
    await curseur.execute(DELAI_DU_DEPART)
    # L'empreinte du cookie : la base relit la session et sa preuve sous le verrou du foyer.
    await curseur.execute(RETIRE, (responsable.personne.empreinte_de_session, member_id))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # la fonction rend toujours une ligne
    match ligne["issue"]:
        case "aucun_foyer":
            # Le responsable est parti sur un autre appareil entre la lecture du profil et le verrou du foyer.
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case "session_perimee":
            # Fermée sur un autre appareil pendant que le retrait attendait le foyer.
            raise Probleme(
                401, "pas_de_session", PAS_DE_SESSION, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION}
            )
        case "preuve_perimee":
            # Les 300 s sont passées entre la garde de la route et le verrou du foyer.
            raise Probleme(403, "reauthentification_requise", REAUTHENTIFICATION_REQUISE)
        case "reserve_au_responsable":
            raise RESERVE_AU_RESPONSABLE
        case "retrait_de_soi":
            raise Probleme(
                409,
                "retrait_de_soi",
                "Tu ne peux pas te retirer toi-même : quitte le foyer ou supprime ton compte.",
            )
        case "membre_introuvable":
            raise Probleme(404, "membre_introuvable", "Cette personne n'est pas dans ton foyer.")
    taches.add_task(vide_la_file_apres_la_reponse, request.app.state.base, request.app.state.mails)


@routeur_du_depart.post(
    "",
    operation_id="leave_my_household",
    summary="Quitter mon foyer",
    description=(
        "Exige un foyer (`403 aucun_foyer`, vérifié avant la preuve), puis une réauthentification de "
        "moins de 5 minutes (`403 reauthentification_requise`). La personne sort du foyer : ses liens "
        "d'invitation sont révoqués, une copie de ses données est gardée, le rôle de responsable passe "
        "à la personne restée, prévenue par mail après la réponse. Son compte, ses sessions et ses clés "
        "restent 30 jours, puis s'effacent (`scheduled_deletion_at`) ; `GET /me` montre alors la sortie. "
        "Seule dans le foyer : `409 seule_dans_le_foyer`, rien ne change (elle supprime son compte). "
        "Sans `Idempotency-Key` : rejouer rend `403 aucun_foyer`."
    ),
    response_model=DepartDuFoyer,
    responses=reponses_erreur(403, 409),
)
async def quitte_mon_foyer(
    request: Request,
    membre: PersonneDuFoyer,
    _preuve: Annotated[None, EXIGE_UNE_REAUTHENTIFICATION],
    taches: BackgroundTasks,
) -> DepartDuFoyer:
    # La transaction de la session : une seconde transaction laisserait la première inactive pendant le
    # départ, au-delà des 15 s qui la coupent (`idle_in_transaction_session_timeout`), le départ déjà validé.
    curseur = membre.personne.curseur
    await curseur.execute(DELAI_DU_DEPART)
    await curseur.execute(QUITTE)
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # la fonction rend toujours une ligne
    match ligne["issue"]:
        case "aucun_foyer":
            # Un départ concurrent l'a sortie entre la lecture du profil et le verrou du foyer.
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case "seule_dans_le_foyer":
            raise Probleme(409, "seule_dans_le_foyer", "Tu es seule dans le foyer : il disparaît avec toi.")
    # Le mail est déjà en file (écrit par `quitte_le_foyer`, dans la transaction) : la tâche part après la
    # réponse, donc après la validation.
    taches.add_task(vide_la_file_apres_la_reponse, request.app.state.base, request.app.state.mails)
    return DepartDuFoyer(left_at=ligne["left_at"], scheduled_deletion_at=ligne["scheduled_deletion_at"])
