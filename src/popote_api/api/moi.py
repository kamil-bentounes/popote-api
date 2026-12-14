"""`/api/v1/me` : la personne connectée (adresse, foyer ou sortie) ; son prénom ; son compte supprimé."""

import logging
from typing import Any, Final, LiteralString

from fastapi import APIRouter, BackgroundTasks, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import (
    AUCUN_FOYER,
    CODE_AUCUN_FOYER,
    CODE_SUPPRESSION_INCOMPLETE,
    Probleme,
    reponses_erreur,
)
from popote_api.infra.auth_admin import AuthAdminError
from popote_api.infra.file_d_envoi import vide_la_file_apres_la_reponse
from popote_api.schemas.moi import ChangementDeMoi, Moi
from popote_api.security.cookie import efface_le_cookie_de_session
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.reauth import EXIGE_UNE_REAUTHENTIFICATION
from popote_api.security.session import PersonneDeLaSession, PersonneDuFoyer

journal = logging.getLogger(__name__)

router = APIRouter(prefix="/me", tags=["moi"])
# Le `PATCH` garde sa réponse (`Idempotency-Key`) ; `DELETE /me` ne le peut pas : la table d'idempotence
# référence le profil qu'il supprime.
routeur_du_prenom = APIRouter(prefix="/me", tags=["moi"], route_class=RouteIdempotente)

# Sous la RLS de la personne : `user_profile` et `household` ne rendent que son foyer. L'adresse n'est pas
# dans `user_profile`, et `authenticated` ne lit pas `auth.users` : elle vient de `mon_email()` (0134). La
# sortie du foyer vient de `ma_sortie()` (0185) : aucune ligne tant qu'on est dans un foyer.
# Sans profil, la jointure rend le foyer et le prénom absents ; la ligne existe toujours.
LIT_MOI: Final[LiteralString] = """
    select public.mon_email() as email, p.display_name, p.role,
           h.id as household_id, h.name as household_name, s.left_at, s.scheduled_deletion_at, s.left_reason,
           nullif(btrim(s.other_first_name), '') as other_first_name
      from (select 1) as moi
      left join public.user_profile p on p.id = auth.uid()
      left join public.household h on h.id = p.household_id
      left join public.ma_sortie() s on true
"""


def _corps(personne: PersonneDeLaSession, ligne: dict[str, Any]) -> dict[str, Any]:
    foyer = {"id": ligne["household_id"], "name": ligne["household_name"]} if ligne["household_id"] else None
    moi = Moi.model_validate(
        {
            "id": personne.id,
            "email": ligne["email"],
            "display_name": ligne["display_name"],
            "household": foyer,
            "role": ligne["role"],
            "scheduled_deletion_at": ligne["scheduled_deletion_at"],
            "left_household_at": ligne["left_at"],
            "left_reason": ligne["left_reason"],
            "other_member_first_name": ligne["other_first_name"],
        }
    )
    return moi.model_dump(mode="json")


@router.get(
    "",
    operation_id="get_me",
    summary="La personne connectée",
    response_description="La personne, son adresse, son foyer, et sa sortie du foyer si elle en est partie.",
    response_model=Moi,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 412),
    },
)
async def lire_moi(request: Request, personne: PersonneDeLaSession) -> Response:
    await personne.curseur.execute(LIT_MOI)
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # `select … from (select 1)` rend toujours une ligne
    corps = _corps(personne, ligne)
    # L'`ETag` est celui des octets que `repond_ou_304` enverra : il change quand la représentation change.
    etag = etag_de_contenu(bytes(JSONResponse(corps).body))
    return repond_ou_304(request, etag, corps)


SUPPRESSION_INCOMPLETE: Final = (
    "Tes données sont effacées ; la suppression de ton adresse sera terminée automatiquement."
)


@router.delete(
    "",
    operation_id="delete_me",
    summary="Supprimer son compte",
    description=(
        "Exige une réauthentification de moins de 5 minutes. Deux transactions, dans cet ordre : (1) "
        "`efface_mes_donnees_avec_bilan()` (verrous du foyer, de l'invitation et de la personne ; données, "
        "liens, sessions, codes, clés d'accès, ligne de départ et sa copie ; le dernier membre emporte le "
        "foyer, sinon l'autre membre le garde et en devient responsable ; l'événement `compte_supprime` est "
        "écrit ; la personne est inscrite dans `compte_a_supprimer` ; le mail « départ de l'autre » est mis "
        "en file pour la personne restée), validée AVANT (2) la suppression du compte dans Auth (un compte "
        "déjà absent vaut succès). Après un `204`, la file des mails est vidée ; après un `503`, la tâche "
        "quotidienne l'enverra. Si Auth ne répond pas : `503 suppression_incomplete`, les données et les "
        "sessions sont parties, le compte Auth reste sans aucun accès et sa suppression se termine seule "
        "(`POST /internal/accounts/deletions`). Le cookie est vidé dans les deux cas. Sans "
        "`Idempotency-Key` : la table d'idempotence référence le profil, qui n'existe plus. Si la réponse "
        "se perd, un second `DELETE` (ou toute requête) avec le même cookie rend `401 compte_supprime` "
        "pendant 30 jours, quand la session était ouverte à la suppression ; un jeton inventé ou déjà "
        "refusé rend `401 pas_de_session`."
    ),
    status_code=204,
    response_class=Response,
    dependencies=[EXIGE_UNE_REAUTHENTIFICATION],
    responses={
        204: {
            "description": "Le compte est supprimé ; le cookie de session est vidé.",
            "headers": {"Set-Cookie": {"description": "Le cookie vidé.", "schema": {"type": "string"}}},
        },
        503: {
            **reponses_erreur(503)[503],
            "headers": {
                "Set-Cookie": {
                    "description": "Le cookie vidé : la session n'existe plus.",
                    "schema": {"type": "string"},
                }
            },
        },
        **reponses_erreur(403),
    },
)
async def supprime_mon_compte(
    request: Request, personne: PersonneDeLaSession, taches: BackgroundTasks
) -> Response:
    app = request.app
    # (1) Sa propre transaction, validée avant Auth : Auth supprime `auth.users`, que le profil référence ;
    # tant que l'effacement n'est pas validé, cette suppression l'attendrait (et il attendrait Auth).
    async with app.state.base.personne(personne.id) as curseur:
        await curseur.execute("select restant_id from public.efface_mes_donnees_avec_bilan()")
        bilan = await curseur.fetchone()
    assert bilan is not None  # noqa: S101  # la fonction rend toujours une ligne
    if bilan["restant_id"] is not None:
        taches.add_task(vide_la_file_apres_la_reponse, app.state.base, app.state.mails)
    reponse = Response(status_code=204)
    efface_le_cookie_de_session(reponse, app.state.settings)
    # (2) Auth. Les données et les sessions sont parties : un échec laisse le compte, sans plus rien dedans.
    try:
        await app.state.auth_admin.supprime_compte(personne.id)
    except AuthAdminError as erreur:
        # Le texte d'une erreur d'Auth ne porte que le statut et le code (ni e-mail ni mot de passe).
        journal.warning("Suppression du compte refusée ou impossible dans Auth : %s", erreur)
        raise Probleme(
            503,
            CODE_SUPPRESSION_INCOMPLETE,
            SUPPRESSION_INCOMPLETE,
            headers={"Set-Cookie": reponse.headers["set-cookie"]},
        ) from erreur
    return reponse


# Sous la RLS de la personne (`user_profile_update` : sa ligne, dans son foyer).
CHANGE_LE_PRENOM: Final[LiteralString] = (
    "update public.user_profile set display_name = %s where id = auth.uid()"
)


@routeur_du_prenom.patch(
    "",
    operation_id="update_me",
    summary="Changer son prénom",
    description=(
        "`application/merge-patch+json` : seul `display_name` se change (30 caractères au plus : lettres, "
        "espaces, tirets, apostrophes ; rendu en NFC) ; un corps vide ne change rien ; `display_name: null` "
        "est un `422` (le prénom ne se retire pas). Rend la fiche de `GET /me`. Sans profil, ou sorti du "
        "foyer pendant la requête : `403 aucun_foyer`. Pas d'`If-Match` : seule la personne change son "
        "prénom, deux onglets se départagent par le dernier écrit."
    ),
    response_model=Moi,
    responses=reponses_erreur(403, 422),
)
async def change_mon_prenom(corps: ChangementDeMoi, membre: PersonneDuFoyer) -> dict[str, Any]:
    personne = membre.personne
    if corps.display_name is not None:
        await personne.curseur.execute(CHANGE_LE_PRENOM, (corps.display_name,))
        if personne.curseur.rowcount == 0:
            # Un départ a supprimé le profil entre sa lecture et cette écriture, qui l'a attendu.
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    await personne.curseur.execute(LIT_MOI)
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # `select … from (select 1)` rend toujours une ligne
    return _corps(personne, ligne)
