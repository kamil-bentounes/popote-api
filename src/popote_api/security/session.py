"""Qui est là : lit le cookie de session et ouvre le contexte « personne » (spec § 3.10, § 4).

Montée sur le routeur `/api/v1` : toute route qu'on y ajoute l'exige, sans que son auteur y pense. Elle rend
la personne ET le curseur de la transaction où la session a été lue : la route travaille dans cette
transaction, avec la RLS de la personne (un seul emprunt au pool par requête). Une route qui appelle un
service extérieur se déclare `RouteSansTransaction` : la connexion revient au pool avant qu'elle commence.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import Depends, Request
from fastapi.routing import APIRoute
from fastapi.security import APIKeyCookie

from popote_api.config import NOM_DU_COOKIE_DE_SESSION
from popote_api.errors import (
    AUCUN_FOYER,
    CODE_AUCUN_FOYER,
    COMPTE_SUPPRIME,
    DEFI_D_AUTHENTIFICATION,
    ETAT_SESSION_VALIDEE,
    PAS_DE_SESSION,
    SESSION_FERMEE,
    Probleme,
    reponses_erreur,
)
from popote_api.infra.db import (
    Base,
    CompteSupprimeError,
    Curseur,
    Profil,
    SessionFermeeError,
    SessionRefuseeError,
)
from popote_api.security.debit import limite_par_personne
from popote_api.security.jeton import JetonMalFormeError, empreinte_du_jeton

journal = logging.getLogger(__name__)

# Dit au contrat OpenAPI que `/api/v1` s'ouvre par le cookie de session (`securitySchemes`, `security`).
# Sans effet à l'exécution : `auto_error=False`, et la lecture du cookie reste celle de `personne_connectee`,
# qui connaît le nom configuré en local.
COOKIE_DU_CONTRAT: Final = Depends(
    APIKeyCookie(name=NOM_DU_COOKIE_DE_SESSION, scheme_name="session", auto_error=False)
)

# Ce que la dépendance peut rendre à toute route de `/api/v1`, déclaré une fois sur le routeur.
_DEFI_DU_CONTRAT: Final[dict[str, Any]] = {
    "WWW-Authenticate": {"description": 'Le défi : `Cookie realm="popote"`.', "schema": {"type": "string"}}
}
REPONSES_DE_SESSION: Final[dict[int | str, dict[str, Any]]] = {
    **reponses_erreur(500, 503),
    401: {**reponses_erreur(401)[401], "headers": _DEFI_DU_CONTRAT},
}


@dataclass(frozen=True, slots=True)
class PersonneConnectee:
    """La personne de la session, et la transaction qui agit comme elle."""

    id: UUID
    session: UUID  # la session présentée : la réauthentification et la déconnexion visent celle-ci
    reauth_at: datetime
    # Ce qui identifie la session sans la révéler : la clé de la limite de débit par personne.
    empreinte_de_session: bytes
    profil: Profil | None  # lu avec la session, sous la RLS de la personne ; `None` : pas encore de foyer
    curseur: Curseur  # fermé dans une `RouteSansTransaction` : s'en servir lève


class RouteSansTransaction(APIRoute):
    """Une route qui appelle un service extérieur : la session lue, sa connexion revient au pool avant elle.

    Un appel extérieur dure des secondes ; tenir pendant ce temps l'un des cinq emplacements du pool
    affamerait les autres requêtes de l'instance (`503 base_indisponible`). La route ouvre ses transactions,
    courtes, par `base.personne(id)`. Elle ne garde pas sa réponse (`RouteIdempotente` l'écrit dans la
    transaction de la session) : son idempotence vient de son effet, écrite dans la liste blanche de
    `tests/unit/test_posts_idempotents.py`.
    """


def _refus(raison: str, code: str = "pas_de_session", detail: str = PAS_DE_SESSION) -> Probleme:
    # La raison seule, jamais le cookie : ni un jeton valide, ni un jeton qu'on vient d'inventer.
    journal.info("Session refusée : %s", raison)
    return Probleme(401, code, detail, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION})


def _jeton(request: Request) -> str | None:
    return request.cookies.get(request.app.state.settings.nom_du_cookie_de_session)


async def session_ouverte(request: Request) -> bool:
    """Vrai si le cookie de la requête ouvre une session, lue comme le ferait `personne_connectee`.

    Pour les refus que FastAPI rend avant la dépendance (JSON invalide, adresse ou méthode inconnue) : une
    personne connectée garde leur vrai statut au lieu d'un `401` qui la déconnecterait.
    """
    jeton = _jeton(request)
    if jeton is None:
        return False
    try:
        empreinte = empreinte_du_jeton(jeton)
    except JetonMalFormeError:
        return False
    base: Base = request.app.state.base
    try:
        async with base.session(empreinte):
            return True
    except SessionRefuseeError:
        return False


async def personne_connectee(request: Request) -> AsyncIterator[PersonneConnectee]:
    """Le contexte « personne » de la requête ; sinon `401` (`session_fermee`, `compte_supprime`, ou
    `pas_de_session`)."""
    jeton = _jeton(request)
    if jeton is None:
        raise _refus("absente")
    try:
        empreinte = empreinte_du_jeton(jeton)
    except JetonMalFormeError as erreur:
        raise _refus("mal_formee") from erreur
    base: Base = request.app.state.base
    async with AsyncExitStack() as pile:
        try:
            lue, curseur = await pile.enter_async_context(base.session(empreinte))
        except SessionFermeeError as erreur:
            raise _refus("fermee", "session_fermee", SESSION_FERMEE) from erreur
        except CompteSupprimeError as erreur:
            raise _refus("compte_supprime", "compte_supprime", COMPTE_SUPPRIME) from erreur
        except SessionRefuseeError as erreur:
            raise _refus("inconnue") from erreur
        setattr(request.state, ETAT_SESSION_VALIDEE, True)
        # La limite par personne ne se compte qu'une fois la session validée : un cookie inventé n'ouvre
        # aucun compteur. Sa clé est l'identifiant de la personne (toutes ses sessions comptent ensemble).
        await limite_par_personne(request, str(lue.personne))
        if isinstance(request.scope.get("route"), RouteSansTransaction):
            await pile.aclose()
        yield PersonneConnectee(lue.personne, lue.session, lue.reauth_at, empreinte, lue.profil, curseur)


# `scope="function"` : la transaction se valide quand la route a fini, AVANT que la réponse parte. Sans cela
# FastAPI garderait la connexion du pool jusqu'à la fin de l'envoi de la réponse.
EXIGE_UNE_PERSONNE: Final = Depends(personne_connectee, scope="function")
# Dans la signature d'une route : `personne: PersonneDeLaSession`. Même `Depends` que celui du routeur, donc
# résolu une seule fois par requête.
PersonneDeLaSession = Annotated[PersonneConnectee, EXIGE_UNE_PERSONNE]


@dataclass(frozen=True, slots=True)
class MembreDuFoyer:
    """Une personne de la session qui a un profil : son foyer et son rôle (`owner` ou `member`)."""

    personne: PersonneConnectee
    foyer: UUID
    role: str


async def membre_du_foyer(personne: PersonneDeLaSession) -> MembreDuFoyer:
    """Exige un profil : `403 aucun_foyer` sinon. Celui que la session a lu, sans autre aller-retour."""
    if personne.profil is None:
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    return MembreDuFoyer(personne, personne.profil.foyer, personne.profil.role)


# Dans la signature d'une route de foyer : `membre: PersonneDuFoyer` ; `dependencies=[EXIGE_UN_FOYER]` pour
# une route qui ne lit pas le membre. Toute route de foyer la prend ; `tests/unit/test_routes_de_foyer.py`
# énumère les routes et garde la liste fermée de celles qui ne l'ont pas.
EXIGE_UN_FOYER: Final = Depends(membre_du_foyer, scope="function")
PersonneDuFoyer = Annotated[MembreDuFoyer, EXIGE_UN_FOYER]
