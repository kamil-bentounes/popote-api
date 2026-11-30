"""La réauthentification : un code reçu par mail ou une clé d'accès, valable 5 minutes pour les gestes
sensibles.

`POST /api/v1/me/reauthentication-codes` demande le code (envoyé à l'adresse de la session, APRÈS la
réponse) ;
`POST /api/v1/me/reauthentication` présente le code ou la réponse d'une clé de la personne (le défi vient de
`POST /api/v1/me/passkey-challenges`). La preuve est liée à la session qui l'a demandée.
"""

from typing import Final

from fastapi import APIRouter, BackgroundTasks, Request, Response

from popote_api.errors import (
    DEFI_D_AUTHENTIFICATION,
    PAS_DE_SESSION,
    PREUVE_INCORRECTE,
    Probleme,
    reponses_erreur,
)
from popote_api.infra.webauthn import CleStockeeIllisible, PartieDeConfiance
from popote_api.relais import ip_de
from popote_api.schemas.codes import CodeDemandeAccepte
from popote_api.schemas.reauthentification import Reauthentification, ReauthentificationParCle
from popote_api.security.code_de_connexion import envoie_le_courrier
from popote_api.security.codes import RENVOI_APRES_S, VIE_DU_CODE_S
from popote_api.security.connexion import Bloquee, Reauthentifiee
from popote_api.security.empreintes import PoivreAbsentError
from popote_api.security.reauth_preuves import (
    SessionPerimee,
    demande_le_code_de_reauth,
    tente_la_reauthentification_par_cle,
    tente_la_reauthentification_par_code,
)
from popote_api.security.session import PersonneDeLaSession

routeur_des_codes = APIRouter(prefix="/me/reauthentication-codes", tags=["moi"])
routeur_de_la_preuve = APIRouter(prefix="/me/reauthentication", tags=["moi"])

TROP_D_ESSAIS: Final = "Trop d'essais. Réessaie plus tard."
TROP_DE_DEMANDES: Final = "Trop de demandes. Réessaie plus tard."
INDISPONIBLE: Final = "La vérification est momentanément indisponible."
MESSAGE_DE_LA_DEMANDE: Final = "Un code vient d'être envoyé à ton adresse."
RETRY_AFTER = {"Retry-After": {"description": "Secondes à attendre.", "schema": {"type": "integer"}}}


async def _adresse_de_la_session(personne: PersonneDeLaSession) -> str | None:
    """L'adresse se lit sous la session de la personne, comme `GET /me` : jamais du client."""
    await personne.curseur.execute("select public.mon_email() as email")
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # `select` de fonction : toujours une ligne
    adresse: str | None = ligne["email"]
    return adresse


@routeur_des_codes.post(
    "",
    operation_id="request_reauthentication_code",
    summary="Demander un code pour confirmer que c'est bien soi",
    description=(
        "Envoie un code à six chiffres (10 minutes, 5 essais, usage unique) à l'adresse de la "
        "personne, APRÈS la réponse ; il n'est valable que pour la session qui l'a demandé. Le code "
        "de connexion de la personne n'est pas touché. 3 demandes par 15 minutes ; un code demandé il "
        "y a moins de 60 secondes par cette session n'est pas remplacé (le même `code_request_id` "
        "revient, aucun mail ne part). Sans `Idempotency-Key` : la demande est comptée et limitée par "
        "personne."
    ),
    status_code=202,
    response_model=CodeDemandeAccepte,
    response_description="Le code est demandé.",
    responses={429: {**reponses_erreur(429)[429], "headers": RETRY_AFTER}, **reponses_erreur(403, 503)},
)
async def demande_un_code(
    request: Request, personne: PersonneDeLaSession, taches: BackgroundTasks
) -> CodeDemandeAccepte:
    adresse = await _adresse_de_la_session(personne)
    if adresse is None:
        raise Probleme(403, "preuve_incorrecte", PREUVE_INCORRECTE)  # compte sans adresse
    app = request.app
    try:
        resultat = await demande_le_code_de_reauth(
            app.state.base,
            app.state.empreintes,
            empreinte_de_session=personne.empreinte_de_session,
            email=adresse,
            request_id=getattr(request.state, "request_id", None),
            maintenant=app.state.horloge(),
        )
    except PoivreAbsentError as erreur:
        raise Probleme(503, "service_indisponible", INDISPONIBLE) from erreur
    match resultat:
        case Bloquee(attente_s):
            raise Probleme(429, "trop_de_requetes", TROP_DE_DEMANDES, headers={"Retry-After": str(attente_s)})
        case SessionPerimee():
            raise Probleme(
                401, "pas_de_session", PAS_DE_SESSION, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION}
            )
    if resultat.courrier is not None:
        taches.add_task(envoie_le_courrier, app.state, resultat.courrier)
    return CodeDemandeAccepte(
        code_request_id=resultat.code_request_id,
        expires_in_s=VIE_DU_CODE_S,
        resend_after_s=RENVOI_APRES_S,
        message=MESSAGE_DE_LA_DEMANDE,
    )


@routeur_de_la_preuve.post(
    "",
    operation_id="reauthenticate",
    summary="Confirmer que c'est bien soi",
    description=(
        "Pose l'instant de réauthentification de la session qui fait la requête : les gestes "
        "sensibles l'acceptent pendant 5 minutes. La preuve est le code demandé à `POST "
        "/me/reauthentication-codes` (`method` : `email_code`, lié à CETTE session) ou la réponse de "
        "`navigator.credentials.get()` à un défi de `POST /me/passkey-challenges` (`method` : "
        "`passkey`, une clé de la personne). Mêmes limites d'essais que la connexion, comptées sur le "
        "compte de la personne : cinq preuves fausses bloquent aussi sa connexion. Une seule réponse "
        "pour toute preuve refusée (`403 preuve_incorrecte`). Sans `Idempotency-Key` : l'effet (un "
        "instant remis à jour) est naturellement idempotent."
    ),
    status_code=204,
    response_class=Response,
    responses={
        204: {"description": "La preuve est la bonne ; la session est réauthentifiée."},
        429: {**reponses_erreur(429)[429], "headers": RETRY_AFTER},
        **reponses_erreur(403, 422, 503),
    },
)
async def reauthentifie(
    corps: Reauthentification, request: Request, personne: PersonneDeLaSession
) -> Response:
    adresse = await _adresse_de_la_session(personne)
    if adresse is None:
        raise Probleme(403, "preuve_incorrecte", PREUVE_INCORRECTE)  # compte sans adresse
    app = request.app
    try:
        if isinstance(corps, ReauthentificationParCle):
            resultat = await tente_la_reauthentification_par_cle(
                app.state.base,
                app.state.empreintes,
                app.state.settings,
                PartieDeConfiance.des_reglages(app.state.settings),
                personne=personne.id,
                session=personne.session,
                empreinte_de_session=personne.empreinte_de_session,
                email=adresse,
                reponse=corps.credential,
                ip=ip_de(request),
                request_id=getattr(request.state, "request_id", None),
            )
        else:
            resultat = await tente_la_reauthentification_par_code(
                app.state.base,
                app.state.empreintes,
                app.state.settings,
                personne=personne.id,
                session=personne.session,
                empreinte_de_session=personne.empreinte_de_session,
                email=adresse,
                code_request_id=corps.code_request_id,
                code=corps.code,
                ip=ip_de(request),
                request_id=getattr(request.state, "request_id", None),
            )
    except (PoivreAbsentError, CleStockeeIllisible) as erreur:
        raise Probleme(503, "service_indisponible", INDISPONIBLE) from erreur
    match resultat:
        case Bloquee(attente_s):
            raise Probleme(429, "trop_de_requetes", TROP_D_ESSAIS, headers={"Retry-After": str(attente_s)})
        case Reauthentifiee():
            return Response(status_code=204)
        case _:
            raise Probleme(403, "preuve_incorrecte", PREUVE_INCORRECTE)
