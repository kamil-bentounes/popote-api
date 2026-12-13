"""`/api/v1/me/push-settings` : un interrupteur de notifications par monde et par personne.

Seuls les mondes qui gouvernent au moins un type du registre se lisent et se règlent ; un autre est un `404`.
La passe d'envoi lit les mêmes interrupteurs (`push/passe.py`). Les fonctions SQL (0180) lisent `auth.uid()` :
la route ne passe jamais l'identifiant de la personne. Sans `Idempotency-Key` ni `If-Match` : le `PUT` est
idempotent et le réglage n'est écrit que par sa personne.
"""

from typing import Annotated, Final, LiteralString

from fastapi import APIRouter, Path

from popote_api.errors import Probleme, reponses_erreur
from popote_api.push.types import DEFINITIONS, MONDE_ACTIF_PAR_DEFAUT, mondes_reglables
from popote_api.schemas.push import ReglageDemande, ReglagePush, ReglagesPush
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/me/push-settings", tags=["push"])

LECTURE: Final[LiteralString] = "select world, enabled from public.mes_reglages_push()"
REGLAGE: Final[LiteralString] = "select public.regle_mon_push(%s, %s)"


@router.get(
    "",
    operation_id="list_my_push_settings",
    summary="Mes notifications, monde par monde",
    description=(
        "Un interrupteur par monde qui gouverne au moins une notification : le choix de la personne, ou la "
        "valeur par défaut du monde. Les notifications sans monde (l'essai) n'y figurent pas."
    ),
    response_model=ReglagesPush,
    responses=reponses_erreur(),
)
async def lit_les_reglages(personne: PersonneDeLaSession) -> ReglagesPush:
    await personne.curseur.execute(LECTURE)
    choix = {ligne["world"]: ligne["enabled"] for ligne in await personne.curseur.fetchall()}
    return ReglagesPush(
        items=[
            ReglagePush(world=monde, enabled=choix.get(monde.value, MONDE_ACTIF_PAR_DEFAUT[monde]))
            for monde in mondes_reglables(DEFINITIONS.values())
        ]
    )


@router.put(
    "/{world}",
    operation_id="set_my_push_setting",
    summary="Allumer ou couper les notifications d'un monde",
    description=(
        "`404 monde_push_introuvable` pour un monde inconnu ou qui ne gouverne aucune notification. Sans "
        "`Idempotency-Key` ni `If-Match` : poser deux fois la même valeur rend le même résultat."
    ),
    response_model=ReglagePush,
    responses=reponses_erreur(404, 422),
)
async def regle_un_monde(
    personne: PersonneDeLaSession,
    world: Annotated[str, Path(description="Le monde : `budget`, `fridge`, `week` ou `household`.")],
    corps: ReglageDemande,
) -> ReglagePush:
    monde = {reglable.value: reglable for reglable in mondes_reglables(DEFINITIONS.values())}.get(world)
    if monde is None:
        raise Probleme(404, "monde_push_introuvable", "Ces notifications n'existent pas.")
    await personne.curseur.execute(REGLAGE, (monde.value, corps.enabled))
    return ReglagePush(world=monde, enabled=corps.enabled)
