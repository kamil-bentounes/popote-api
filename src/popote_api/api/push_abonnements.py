"""`/api/v1/push-config` et `/api/v1/me/push-subscriptions` : abonner un appareil aux notifications.

Contexte « personne » : les fonctions SQL (0179) lisent `auth.uid()` ; la route passe la session de la
requête, jamais l'identifiant de la personne. L'adresse et les clés d'un abonnement sont des secrets : aucune
réponse, aucun journal ni aucune erreur de validation ne les répète (le `422` ne cite que le chemin du
champ). Les `POST` sont à clé d'idempotence ; `GET` et `DELETE` le sont par nature. « Les derniers envois »
d'un appareil disent la date et le sujet, jamais le texte : il n'est pas gardé (0190).
"""

from typing import Annotated, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import (
    DEFI_D_AUTHENTIFICATION,
    PAS_DE_SESSION,
    Probleme,
    ValeurRefusee,
    reponses_erreur,
)
from popote_api.pagination import (
    Page,
    Parametres,
    Position,
    Tri,
    construit_page,
    lire_curseur,
    parametres_de_page,
)
from popote_api.push.adresse import adresse_push_valide
from popote_api.push.lancement import expediteur_de, vide_apres_la_reponse
from popote_api.push.types import DEFINITIONS
from popote_api.schemas.push import (
    AbonnementCree,
    AbonnementDemande,
    AbonnementPush,
    ConfigurationPush,
    EnvoiPush,
    EnvoisPush,
    EssaiEnFile,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDeLaSession

routeur_de_la_configuration = APIRouter(tags=["push"])
routeur_de_l_abonnement = APIRouter(
    prefix="/me/push-subscriptions", tags=["push"], route_class=RouteIdempotente
)
router = APIRouter(prefix="/me/push-subscriptions", tags=["push"])

TRI: Final = Tri(nom="push-subscriptions", cle="created_at", type_cle="instant", descendant=True)
ENREGISTRE: Final[LiteralString] = (
    "select id, etat from public.enregistre_mon_abonnement_push(%s, %s, %s, %s)"
)
LISTE: Final[LiteralString] = (
    "select id, session_id, created_at, browser, os from public.mes_abonnements_push(%s, %s, %s)"
)
RETRAIT: Final[LiteralString] = "select public.retire_mon_abonnement_push(%s) as retire"
ENVOIS: Final[LiteralString] = "select public.mes_derniers_envois(%s) as envois"
ESSAI: Final[LiteralString] = "select etat, retry_after_s from public.met_en_file_mon_essai_push(%s)"
ADRESSE_REFUSEE: Final = "Cette adresse n'est pas celle d'un service de notifications connu."
INDISPONIBLE: Final = "Les notifications ne sont pas disponibles pour l'instant."
INTROUVABLE: Final = "Cet abonnement n'existe pas."


@routeur_de_la_configuration.get(
    "/push-config",
    operation_id="get_push_config",
    summary="De quoi s'abonner aux notifications",
    description=(
        "La clé publique VAPID (`applicationServerKey`) et `enabled`. Sans clés posées sur le serveur, ou "
        "avec l'interrupteur d'urgence coupé, `enabled` vaut `false` ; `public_key` est `null` sans clés."
    ),
    response_model=ConfigurationPush,
    responses=reponses_erreur(),
)
async def lit_la_configuration(request: Request, personne: PersonneDeLaSession) -> ConfigurationPush:
    del personne  # la route exige une session ; la configuration est la même pour tous
    reglages = request.app.state.settings
    return ConfigurationPush(enabled=reglages.push_enabled, public_key=reglages.vapid_public_key)


@routeur_de_l_abonnement.post(
    "",
    operation_id="create_my_push_subscription",
    summary="Abonner cet appareil aux notifications",
    description=(
        "Enregistre l'abonnement (`PushSubscription.toJSON()`) pour la session qui fait la requête : un par "
        "session, cinq par personne au plus (`409 trop_d_abonnements_push`). Une adresse déjà inscrite par "
        "une autre personne avec d'autres clés est un `409 abonnement_push_conflit`. L'adresse doit être "
        "celle d'un service de push connu (`422` sinon). `503 push_indisponible` sans clés VAPID. Ni "
        "l'adresse ni les clés ne sont rendues ou journalisées."
    ),
    status_code=201,
    response_model=AbonnementCree,
    responses={
        201: {
            "description": "L'appareil est abonné.",
            "headers": {
                "Location": {"description": "La ressource de l'abonnement.", "schema": {"type": "string"}}
            },
        },
        **reponses_erreur(401, 409, 422, 503),
    },
)
async def abonne_cet_appareil(
    corps: AbonnementDemande, personne: PersonneDeLaSession, request: Request, response: Response
) -> AbonnementCree:
    reglages = request.app.state.settings
    if reglages.vapid_private_key is None:
        raise Probleme(503, "push_indisponible", INDISPONIBLE)
    if not adresse_push_valide(corps.endpoint, hotes_de_test=reglages.push_hotes_de_test_poses):
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body", "endpoint"),
                    "msg": "",
                    "ctx": {"error": ValeurRefusee(ADRESSE_REFUSEE)},
                }
            ]
        )
    await personne.curseur.execute(
        ENREGISTRE, (corps.endpoint, corps.keys.p256dh, corps.keys.auth, personne.session)
    )
    ligne = await personne.curseur.fetchone()
    if ligne is None:
        msg = "enregistre_mon_abonnement_push rend toujours une ligne."
        raise RuntimeError(msg)
    match ligne["etat"]:
        case "limite":
            raise Probleme(
                409, "trop_d_abonnements_push", "Tu as déjà cinq appareils avec des notifications."
            )
        case "conflit":
            raise Probleme(
                409, "abonnement_push_conflit", "Cet appareil est déjà abonné pour quelqu'un d'autre."
            )
        case "session_inconnue":
            raise Probleme(
                401, "pas_de_session", PAS_DE_SESSION, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION}
            )
    response.headers["Location"] = f"/api/v1/me/push-subscriptions/{ligne['id']}"
    return AbonnementCree(id=ligne["id"])


@routeur_de_l_abonnement.post(
    "/{id}/test-notifications",
    operation_id="send_my_test_push_notification",
    summary="Envoyer une notification d'essai à un appareil",
    description=(
        "Met en file une notification d'essai pour cet abonnement seul ; elle part juste après la réponse. "
        "Cinq essais par heure et par personne (`429 quota_notifications_essai`, `Retry-After` : les "
        "secondes avant la prochaine place), comptés à part : retirer l'abonnement ne rend pas les essais. "
        "Un abonnement d'une autre personne ou inconnu est un `404`. `503 push_indisponible` si le serveur "
        "ne peut pas envoyer (clés absentes ou interrupteur d'urgence coupé)."
    ),
    status_code=202,
    response_model=EssaiEnFile,
    response_description="L'essai est en file.",
    responses={
        429: {
            **reponses_erreur(429)[429],
            "headers": {
                "Retry-After": {"description": "Secondes à attendre.", "schema": {"type": "integer"}}
            },
        },
        **reponses_erreur(404, 422, 503),
    },
)
async def envoie_un_essai(
    personne: PersonneDeLaSession,
    id: Annotated[UUID, Path(description="UUID de l'abonnement.")],
    request: Request,
    taches: BackgroundTasks,
) -> EssaiEnFile:
    # Le même critère que la passe : un essai qu'elle ne pourrait pas envoyer n'est ni mis en file ni compté.
    if expediteur_de(request.app.state.settings) is None:
        raise Probleme(503, "push_indisponible", INDISPONIBLE)
    await personne.curseur.execute(ESSAI, (id,))
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # la fonction rend toujours une ligne
    match ligne["etat"]:
        case "introuvable":
            raise Probleme(404, "abonnement_push_introuvable", INTROUVABLE)
        case "quota":
            raise Probleme(
                429,
                "quota_notifications_essai",
                "Cinq essais par heure au plus : réessaie plus tard.",
                headers={"Retry-After": str(ligne["retry_after_s"])},
            )
    taches.add_task(vide_apres_la_reponse, request.app.state)
    return EssaiEnFile(state="queued")


@router.get(
    "",
    operation_id="list_my_push_subscriptions",
    summary="Mes appareils qui reçoivent les notifications",
    description="La plus récente inscription d'abord. Jamais l'adresse ni les clés.",
    response_model=Page[AbonnementPush],
    responses=reponses_erreur(400, 422),
)
async def liste_les_abonnements(
    personne: PersonneDeLaSession, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Page[AbonnementPush]:
    position = lire_curseur(TRI, page.cursor)
    apres = (position.cle, position.identifiant) if position else (None, None)
    await personne.curseur.execute(LISTE, (page.limit + 1, *apres))
    abonnements = [
        AbonnementPush(
            id=ligne["id"],
            browser=ligne["browser"],
            os=ligne["os"],
            created_at=ligne["created_at"],
            current=ligne["session_id"] == personne.session,
        )
        for ligne in await personne.curseur.fetchall()
    ]
    return construit_page(abonnements, page.limit, TRI, lambda a: Position(a.created_at, a.id))


@router.delete(
    "/{id}",
    operation_id="delete_my_push_subscription",
    summary="Retirer un appareil des notifications",
    description=(
        "Un abonnement d'une autre personne ou inconnu est un `404`. Pas d'`Idempotency-Key` : l'effet est "
        "idempotent."
    ),
    status_code=204,
    response_class=Response,
    responses=reponses_erreur(404, 422),
)
async def retire_un_abonnement(
    personne: PersonneDeLaSession, id: Annotated[UUID, Path(description="UUID de l'abonnement.")]
) -> Response:
    await personne.curseur.execute(RETRAIT, (id,))
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if not ligne["retire"]:
        raise Probleme(404, "abonnement_push_introuvable", INTROUVABLE)
    return Response(status_code=204)


@router.get(
    "/{id}/deliveries",
    operation_id="list_my_push_deliveries",
    summary="Les derniers envois vers un appareil",
    description=(
        "Les envois réussis des trois derniers jours, le plus récent d'abord, cinquante au plus : la date "
        "et le sujet, jamais le texte. Un abonnement d'une autre personne ou inconnu est un `404`."
    ),
    response_model=EnvoisPush,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 404, 412, 422),
    },
)
async def lit_les_derniers_envois(
    request: Request,
    personne: PersonneDeLaSession,
    id: Annotated[UUID, Path(description="UUID de l'abonnement.")],
) -> Response:
    await personne.curseur.execute(ENVOIS, (id,))
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if ligne["envois"] is None:
        raise Probleme(404, "abonnement_push_introuvable", INTROUVABLE)
    sujets = {type_.value: definition.sujet_des_envois for type_, definition in DEFINITIONS.items()}
    # Un type retiré du registre n'a plus de sujet : sa ligne, de trois jours au plus, n'est pas montrée.
    body = EnvoisPush(
        items=[
            EnvoiPush(sent_at=envoi["sent_at"], subject=sujets[envoi["kind"]])
            for envoi in ligne["envois"]
            if envoi["kind"] in sujets
        ]
    ).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)
