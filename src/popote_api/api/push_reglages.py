"""`/api/v1/me/push-settings` et `/api/v1/me/notification-settings` : l'écran Notifications (R4).

Un interrupteur par monde et par personne ; les quatre mondes figurent toujours et se règlent tous,
même ceux qui ne gouvernent encore aucun type (P-A5). La passe d'envoi lit les mêmes interrupteurs
(`push/passe.py`). Les fonctions SQL (0180, 0296) lisent `auth.uid()` : la route passe la session de la
requête, jamais l'identifiant de la personne. Le `PUT` est sans `Idempotency-Key` ni `If-Match` :
idempotent, et le réglage n'est écrit que par sa personne.
"""

from typing import Annotated, Final, LiteralString

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import Probleme, reponses_erreur
from popote_api.push.calme import DEBUT, FIN
from popote_api.push.types import MONDE_ACTIF_PAR_DEFAUT, Monde
from popote_api.schemas.push import (
    AppareilsNotifies,
    CetAppareil,
    HeuresCalmes,
    ReglageDemande,
    ReglagePush,
    ReglagePushPose,
    ReglagesDeNotification,
    ReglagesPush,
    SujetDeNotification,
)
from popote_api.schemas.reglages import SettingsCards, SettingsPatch
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/me", tags=["push"])

LECTURE: Final[LiteralString] = "select world, enabled from public.mes_reglages_push()"
REGLAGE: Final[LiteralString] = "select public.regle_mon_push(%s, %s)"
APPAREIL: Final[LiteralString] = "select activated, subscription_id from public.mon_etat_d_appareil(%s)"
HEURES_CALMES: Final = HeuresCalmes(
    start=DEBUT.strftime("%H:%M"), end=FIN.strftime("%H:%M"), tz="Europe/Paris", fixed=True
)


async def _interrupteurs(personne: PersonneDeLaSession) -> dict[Monde, bool]:
    """Le choix de la personne, ou la valeur par défaut du monde ; dans l'ordre de l'écran."""
    await personne.curseur.execute(LECTURE)
    choix = {ligne["world"]: ligne["enabled"] for ligne in await personne.curseur.fetchall()}
    return {monde: choix.get(monde.value, MONDE_ACTIF_PAR_DEFAUT[monde]) for monde in Monde}


@router.get(
    "/push-settings",
    operation_id="list_my_push_settings",
    summary="Mes notifications, monde par monde",
    description="Les quatre mondes, toujours : le choix de la personne, ou la valeur par défaut du monde.",
    response_model=ReglagesPush,
    responses=reponses_erreur(),
)
async def lit_les_reglages(personne: PersonneDeLaSession) -> ReglagesPush:
    interrupteurs = await _interrupteurs(personne)
    return ReglagesPush(
        items=[ReglagePush(world=monde, enabled=actif) for monde, actif in interrupteurs.items()]
    )


@router.get(
    "/notification-settings",
    operation_id="get_my_notification_settings",
    summary="L'écran Notifications",
    description=(
        "Les quatre sujets, cet appareil (celui de la session qui fait la requête) et le nombre "
        "d'appareils qui reçoivent, les heures calmes (fixes) ; la cuisine en session prévient toujours. "
        "Une personne partie du foyer y accède."
    ),
    response_model=ReglagesDeNotification,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 412),
    },
)
async def lit_l_ecran(request: Request, personne: PersonneDeLaSession) -> Response:
    interrupteurs = await _interrupteurs(personne)
    await personne.curseur.execute(APPAREIL, (personne.session,))
    appareil = await personne.curseur.fetchone()
    assert appareil is not None  # noqa: S101  # un agrégat rend toujours une ligne
    abonnement = appareil["subscription_id"]
    body = ReglagesDeNotification(
        subjects=[
            SujetDeNotification(subject=monde, enabled=actif) for monde, actif in interrupteurs.items()
        ],
        devices=AppareilsNotifies(
            activated=appareil["activated"],
            this_device=CetAppareil(subscribed=abonnement is not None, subscription_id=abonnement),
        ),
        quiet_hours=HEURES_CALMES,
        kitchen_always=True,
    ).model_dump(mode="json", by_alias=True)
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@router.put(
    "/push-settings/{world}",
    operation_id="set_my_push_setting",
    summary="Allumer ou couper les notifications d'un monde",
    description=(
        "`404 monde_push_introuvable` hors des quatre mondes. Sans `Idempotency-Key` ni `If-Match` : "
        "poser deux fois la même valeur rend le même résultat. `patch.cards` est vide : aucune carte de "
        "« Réglages » ne montre un sujet."
    ),
    response_model=ReglagePushPose,
    responses=reponses_erreur(404, 422),
)
async def regle_un_monde(
    request: Request,
    personne: PersonneDeLaSession,
    world: Annotated[str, Path(description="Le monde : `fridge`, `week`, `budget` ou `household`.")],
    corps: ReglageDemande,
) -> ReglagePushPose:
    if world not in Monde:
        raise Probleme(404, "monde_push_introuvable", "Ces notifications n'existent pas.")
    monde = Monde(world)
    await personne.curseur.execute(REGLAGE, (monde.value, corps.enabled))
    return ReglagePushPose(
        world=monde,
        enabled=corps.enabled,
        patch=SettingsPatch(cards=SettingsCards(), server_now=request.app.state.horloge()),
    )
