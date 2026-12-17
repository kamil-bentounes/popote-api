"""`POST /api/v1/invitations/inspections`, `/codes`, `/acceptances` et `/renewal-requests` : lire et accepter
un lien d'invitation, ou en redemander un à l'hôte.

Publiques (`ROUTES_PUBLIQUES`) : la personne invitée n'a pas encore de compte. Sans `Idempotency-Key` :
exemption écrite (`docs/normes-api.md`), car sans personne il n'y a pas de clé d'idempotence, et rejouer une
réponse garderait en base le cookie d'une session. Le lien voyage dans le CORPS de la requête, jamais dans
l'adresse : il n'entre dans aucun journal d'accès, aucune table d'idempotence, aucun `repr`.
"""

import logging
from typing import Final

from fastapi import APIRouter, BackgroundTasks, Request, Response

from popote_api.errors import CODE_COMPTE_EXISTANT, Probleme, reponses_erreur
from popote_api.infra.file_d_envoi import vide_la_file_apres_la_reponse
from popote_api.relais import ip_de
from popote_api.routes_publiques import ACCEPTATION, CODES_D_INVITATION, INSPECTION, RENOUVELLEMENT
from popote_api.schemas.connexion import SessionOuverte
from popote_api.schemas.invitations import (
    AcceptationDemandee,
    CodeDInvitationAccepte,
    CodeDInvitationDemande,
    InspectionDemandee,
    InvitationInspectee,
    RenouvellementDemande,
    RenouvellementRecu,
)
from popote_api.security.acceptation_invitation import (
    Bloquee,
    CodeIncorrect,
    CompteExistant,
    DejaDansUnFoyer,
    Demandee,
    EtatDuLien,
    FoyerComplet,
    Inconnue,
    Inspectee,
    LienRefuse,
    Occupee,
    SessionDifferente,
    accepte,
    demande_le_code,
    inspecte,
)
from popote_api.security.code_de_connexion import envoie_le_courrier
from popote_api.security.codes import VIE_DU_CODE_S
from popote_api.security.connexion import Ouverte
from popote_api.security.cookie import pose_le_cookie_de_session
from popote_api.security.empreintes import PoivreAbsentError
from popote_api.security.renouvellement_de_lien import demande_un_nouveau_lien

journal = logging.getLogger(__name__)
router = APIRouter(tags=["invitations"])

INCONNUE: Final = "Ce lien d'invitation n'existe pas."
TROP_D_ESSAIS: Final = "Trop d'essais. Réessaie plus tard."
INDISPONIBLE: Final = "L'invitation est momentanément indisponible."
CODE_INCORRECT: Final = "Code incorrect ou expiré."
RENOUVELLEMENT_RECU: Final = "Si ce lien existe, la personne qui t'a invité le sait."
REESSAYER_APRES_S: Final = 2
MOTS: Final = {
    EtatDuLien.expiree: ("invitation_expiree", "Ce lien d'invitation a expiré."),
    EtatDuLien.utilisee: ("invitation_utilisee", "Ce lien d'invitation a déjà servi."),
    EtatDuLien.revoquee: ("invitation_revoquee", "Ce lien d'invitation a été annulé."),
}
ENTETE_RETRY_AFTER: Final = {
    "headers": {"Retry-After": {"description": "Secondes à attendre.", "schema": {"type": "integer"}}}
}


def _refus_du_lien(refus: Bloquee | Inconnue | LienRefuse) -> Probleme:
    match refus:
        case Bloquee(attente_s):
            return Probleme(429, "trop_de_requetes", TROP_D_ESSAIS, headers={"Retry-After": str(attente_s)})
        case LienRefuse(etat, hote):
            code, detail = MOTS[etat]
            extensions = {"host_first_name": hote} if hote else None
            return Probleme(410, code, detail, extensions=extensions)
        case _:
            return Probleme(404, "invitation_inconnue", INCONNUE)


@router.post(
    INSPECTION,
    operation_id="inspect_invitation",
    summary="Lire un lien d'invitation",
    description=(
        "Dit si le lien est valide, les deux prénoms, la couleur de l'hôte et si l'invité devra taper un "
        "code (`needs_mail_code`) ; "
        "note la première ouverture. Jamais d'adresse. Un jeton inconnu ou mal formé rend le même `404`. Un "
        "lien échu depuis moins de sept jours rend `410 invitation_expiree` avec `host_first_name`. Sans "
        "`Idempotency-Key` (route publique)."
    ),
    response_model=InvitationInspectee,
    responses={
        429: {**reponses_erreur(429)[429], **ENTETE_RETRY_AFTER},
        **reponses_erreur(400, 403, 404, 410, 500, 503),
    },
)
async def inspecte_le_lien(corps: InspectionDemandee, request: Request) -> InvitationInspectee:
    app = request.app
    try:
        resultat = await inspecte(
            app.state.base, app.state.empreintes, app.state.settings, jeton=corps.token, ip=ip_de(request)
        )
    except PoivreAbsentError as erreur:
        raise Probleme(503, "service_indisponible", INDISPONIBLE) from erreur
    if isinstance(resultat, Inspectee):
        return InvitationInspectee(
            host_first_name=resultat.host_first_name,
            host_color_slot=resultat.host_color_slot,
            invited_first_name=resultat.invited_first_name,
            expires_at=resultat.expires_at,  # type: ignore[arg-type]
            needs_mail_code=resultat.needs_mail_code,
        )
    raise _refus_du_lien(resultat)


@router.post(
    CODES_D_INVITATION,
    operation_id="request_invitation_code",
    summary="Demander le code d'un lien d'invitation",
    description=(
        "Quand l'hôte a vu le lien (`needs_mail_code`), l'invité prouve sa boîte par un code à six chiffres "
        "(10 minutes, 5 essais) envoyé APRÈS la réponse à l'adresse DE L'INVITATION, jamais à une adresse du "
        "client. Un code de moins de 60 secondes n'est pas remplacé (le même `code_request_id` revient, "
        "aucun mail ne part). Un jeton inconnu ou mal formé rend `404`, un lien échu, utilisé ou révoqué "
        "`410`, comme l'inspection. Mêmes limites que l'acceptation (par IP et par lien) : `429`. Sans "
        "`Idempotency-Key` (route publique)."
    ),
    status_code=202,
    response_model=CodeDInvitationAccepte,
    responses={
        429: {**reponses_erreur(429)[429], **ENTETE_RETRY_AFTER},
        **reponses_erreur(400, 403, 404, 410, 422, 500, 503),
    },
)
async def demande_le_code_du_lien(
    corps: CodeDInvitationDemande, request: Request, taches: BackgroundTasks
) -> CodeDInvitationAccepte:
    app = request.app
    try:
        resultat = await demande_le_code(
            app.state.base,
            app.state.empreintes,
            app.state.settings,
            jeton=corps.token,
            ip=ip_de(request),
            maintenant=app.state.horloge(),
        )
    except PoivreAbsentError as erreur:
        raise Probleme(503, "service_indisponible", INDISPONIBLE) from erreur
    if not isinstance(resultat, Demandee):
        raise _refus_du_lien(resultat)
    if resultat.courrier is not None:
        taches.add_task(envoie_le_courrier, app.state, resultat.courrier)
    return CodeDInvitationAccepte(code_request_id=resultat.code_request_id, expires_in_s=VIE_DU_CODE_S)


@router.post(
    ACCEPTATION,
    operation_id="accept_invitation",
    summary="Accepter une invitation",
    description=(
        "Crée ou reprend le compte de l'adresse DU LIEN (jamais celle du client, aucun mot de "
        "passe), l'ajoute au foyer et ouvre la session (cookie `__Host-popote_session`). "
        "`first_name` : le prénom corrigé par l'invité (`422` s'il est refusé), sinon celui de "
        "l'invitation. Quand l'hôte a vu le lien (`needs_mail_code`), `code_request_id` et `code` "
        "(reçu à l'adresse de l'invitation) sont exigés : `401 code_incorrect` pour tout code "
        "absent, faux, échu ou épuisé, avant tout `409`. `409` : `compte_existant` (l'adresse a "
        "déjà un compte avec foyer : entrer par code, lien non consommé) ou `foyer_complet`. Une "
        "erreur après la preuve ne brûle ni le lien ni le code. Sans `Idempotency-Key` (route "
        "publique)."
    ),
    status_code=201,
    response_model=SessionOuverte,
    responses={
        201: {
            "headers": {
                "Set-Cookie": {"description": "Le cookie de session.", "schema": {"type": "string"}},
            }
        },
        429: {**reponses_erreur(429)[429], **ENTETE_RETRY_AFTER},
        503: {**reponses_erreur(503)[503], **ENTETE_RETRY_AFTER},
        **reponses_erreur(400, 401, 403, 404, 409, 410, 422, 500),
    },
)
async def accepte_le_lien(
    corps: AcceptationDemandee, request: Request, reponse_http: Response
) -> Response | SessionOuverte:
    app = request.app
    try:
        resultat = await accepte(
            app.state.base,
            app.state.empreintes,
            app.state.settings,
            app.state.auth_admin,
            jeton=corps.token,
            first_name=corps.first_name,
            code_request_id=corps.code_request_id,
            code=corps.code,
            jeton_de_session=request.cookies.get(app.state.settings.nom_du_cookie_de_session),
            ip=ip_de(request),
            agent=request.headers.get("user-agent"),
            request_id=getattr(request.state, "request_id", None),
        )
    except PoivreAbsentError as erreur:
        raise Probleme(503, "service_indisponible", INDISPONIBLE) from erreur
    match resultat:
        case Ouverte(jeton, session, _):
            pose_le_cookie_de_session(reponse_http, app.state.settings, jeton)
            return SessionOuverte(id=session)
        case CodeIncorrect():
            raise Probleme(401, "code_incorrect", CODE_INCORRECT)
        case FoyerComplet():
            raise Probleme(409, "foyer_complet", "Ce foyer a déjà ses deux membres.")
        case SessionDifferente():
            raise Probleme(409, "session_differente", "Cette session n'est pas celle de l'adresse invitée.")
        case DejaDansUnFoyer():
            raise Probleme(409, "deja_dans_un_foyer", "Tu fais déjà partie d'un foyer.")
        case CompteExistant():
            raise Probleme(409, CODE_COMPTE_EXISTANT, "Un compte existe déjà pour cette adresse.")
        case Occupee():
            raise Probleme(
                503, "service_indisponible", INDISPONIBLE, headers={"Retry-After": str(REESSAYER_APRES_S)}
            )
        case _:
            raise _refus_du_lien(resultat)


@router.post(
    RENOUVELLEMENT,
    operation_id="request_invitation_renewal",
    summary="Redemander un lien d'invitation",
    description=(
        "L'invité dont le lien ne marche plus prévient l'hôte. Un lien connu, ni accepté ni annulé, dont "
        "l'hôte est encore là et l'adresse gardée, échu depuis moins de sept jours ou encore valable, note "
        "la demande (l'hôte la lit dans sa liste d'invitations) et met en file au plus un mail à l'hôte par "
        "24 heures glissantes, envoyé APRÈS la réponse. Tout autre jeton, même mal formé, rend la même "
        "réponse `202`. Limitée par IP et par jeton : `429`. Sans `Idempotency-Key` (route publique)."
    ),
    status_code=202,
    response_model=RenouvellementRecu,
    responses={
        429: {**reponses_erreur(429)[429], **ENTETE_RETRY_AFTER},
        **reponses_erreur(400, 403, 422, 500, 503),
    },
)
async def redemande_un_lien(
    corps: RenouvellementDemande, request: Request, taches: BackgroundTasks
) -> RenouvellementRecu:
    app = request.app
    try:
        resultat = await demande_un_nouveau_lien(
            app.state.base, app.state.empreintes, app.state.settings, jeton=corps.token, ip=ip_de(request)
        )
    except PoivreAbsentError as erreur:
        raise Probleme(503, "service_indisponible", INDISPONIBLE) from erreur
    if isinstance(resultat, Bloquee):
        raise _refus_du_lien(resultat)
    if resultat.mail is not None:
        taches.add_task(vide_la_file_apres_la_reponse, app.state.base, app.state.mails, [resultat.mail])
    return RenouvellementRecu(message=RENOUVELLEMENT_RECU)
