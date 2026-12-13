"""Une passe : cinq travailleurs prennent UNE ligne à la fois, envoient hors transaction, classent.

Au moins une fois : une ligne envoyée dont le classement se perd est reprise et renvoyée. Une ligne n'attend
jamais en mémoire : son `TTL` est le temps qui lui reste au moment où elle est prise.
"""

import asyncio
import logging
from collections.abc import Callable, Collection, Coroutine, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol, assert_never
from uuid import UUID

import httpx
from py_vapid import Vapid02

from popote_api.infra.push_file import EtatVoulu, LigneDue
from popote_api.push.calme import reprise_apres_les_heures_calmes
from popote_api.push.charge import charge_utile
from popote_api.push.envoi import Issue, Resultat, envoie
from popote_api.push.garde_texte import TexteRefuseError, forme_le_texte, parametres_du_gabarit
from popote_api.push.types import DEFINITIONS, MONDE_ACTIF_PAR_DEFAUT, DefinitionDePush, TypeDePush

journal = logging.getLogger(__name__)

# Le total, nettoyage compris : la route a 25 s (normes § 3.6), `pg_net` attend 60 s.
BUDGET_S: Final = 15.0
# La fin du budget, réservée à rendre ou classer les lignes en cours.
NETTOYAGE_S: Final = 3.0
TRAVAILLEURS: Final = 5
LIGNES_MAX: Final = 50
# `differe_le_push` refuse un instant déjà passé à SON horloge : un report imminent est poussé d'autant.
REPORT_MIN: Final = timedelta(minutes=1)


class File(Protocol):
    async def prend(self, limite: int) -> list[LigneDue]: ...

    async def classe(
        self,
        ligne: LigneDue,
        etat: EtatVoulu,
        statut: int | None = None,
        reessayer_apres_s: int | None = None,
    ) -> str: ...

    async def rend(self, ligne: LigneDue) -> bool: ...

    async def differe(self, ligne: LigneDue, jusqua: datetime) -> bool: ...

    async def condition_vraie(self, ligne: LigneDue) -> bool: ...

    async def parametres(self, ligne: LigneDue) -> Mapping[str, object]: ...

    async def efface_l_abonnement(self, abonnement: UUID) -> bool: ...


@dataclass(frozen=True, slots=True)
class Expediteur:
    vapid: Vapid02
    # `mailto:` ou `https:` : le contact que le service de push lit dans le jeton.
    sujet: str
    # L'origine de l'appli, d'où partent les liens des notifications.
    origine: str
    hotes_de_test: Collection[str] = ()


@dataclass(slots=True)
class Bilan:
    sent: int = 0
    retrying: int = 0
    expired: int = 0
    refused: int = 0
    dropped: int = 0
    deferred: int = 0
    abandoned: int = 0
    abandoned_night: int = 0
    refused_text: int = 0


@dataclass(slots=True)
class _EnCours:
    ligne: LigneDue
    envoi_commence: bool = False
    resultat: Resultat | None = None


def _maintenant() -> datetime:
    return datetime.now(UTC)


async def vide_la_file(
    file: File,
    client: httpx.AsyncClient,
    expediteur: Expediteur,
    *,
    maintenant: Callable[[], datetime] = _maintenant,
) -> Bilan:
    """Rend la main en `BUDGET_S` au plus, une fois TOUS les nettoyages finis, même annulée.

    Le travail s'arrête à `BUDGET_S - NETTOYAGE_S` ; la ligne qu'un travailleur tient alors est rendue si
    son envoi n'a pas commencé, classée sinon. La première erreur (la base, un défaut) arrête la prise de
    nouvelles lignes et remonte telle quelle, une fois les autres travailleurs arrêtés.
    """
    bilan = Bilan()
    boucle = asyncio.get_running_loop()
    echeance = boucle.time() + BUDGET_S - NETTOYAGE_S
    erreurs: list[Exception] = []
    prises = 0

    async def travailleur() -> None:
        nonlocal prises
        # Aucun `await` entre le test et l'incrément : cinq travailleurs ne dépassent pas `LIGNES_MAX`.
        while not erreurs and prises < LIGNES_MAX and boucle.time() < echeance:
            prises += 1
            en_cours: _EnCours | None = None
            try:
                async with asyncio.timeout_at(echeance) as delai:
                    lignes = await file.prend(1)
                    if not lignes:
                        return
                    en_cours = _EnCours(lignes[0])
                    await _traite(file, client, expediteur, en_cours, bilan, maintenant())
                    en_cours = None
            except TimeoutError as erreur:
                if not delai.expired():
                    erreurs.append(erreur)
                return
            except Exception as erreur:  # remontée après le groupe, sans le défaire
                erreurs.append(erreur)
                return
            finally:
                if en_cours is not None:
                    await _jusqu_au_bout(_nettoie(file, en_cours, bilan))

    # `TaskGroup` attend tous les travailleurs, donc tous les nettoyages, avant de propager une annulation.
    async with asyncio.TaskGroup() as groupe:
        for _ in range(TRAVAILLEURS):
            groupe.create_task(travailleur())
    if erreurs:
        raise erreurs[0]
    return bilan


async def _jusqu_au_bout(nettoyage: Coroutine[Any, Any, None]) -> None:
    """Une annulation n'interrompt pas un nettoyage, borné par lui-même : elle est relancée une fois fini."""
    tache = asyncio.ensure_future(nettoyage)
    annulation: asyncio.CancelledError | None = None
    while not tache.done():
        try:
            await asyncio.shield(tache)
        except asyncio.CancelledError as erreur:
            annulation = erreur
    if annulation is not None:
        raise annulation


async def _nettoie(file: File, en_cours: _EnCours, bilan: Bilan) -> None:
    """Rend une ligne dont l'envoi n'a pas commencé ; classe les autres, sans réponse : en reprise."""
    try:
        async with asyncio.timeout(NETTOYAGE_S):
            if not en_cours.envoi_commence:
                await file.rend(en_cours.ligne)
            else:
                resultat = en_cours.resultat or Resultat(Issue.A_REESSAYER, None)
                await _conclut(file, en_cours.ligne, resultat, bilan)
    except Exception as erreur:
        # La ligne reste prise : passé sa prise (deux minutes), `prend_les_pushs` la reprend.
        journal.warning("Ligne push laissée prise : %s", type(erreur).__name__)


def _definition(kind: str) -> DefinitionDePush | None:
    try:
        return DEFINITIONS[TypeDePush(kind)]
    except ValueError:
        return None


def _monde_allume(definition: DefinitionDePush, reglages: Mapping[str, bool]) -> bool:
    if definition.monde is None:
        return True
    return reglages.get(definition.monde.value, MONDE_ACTIF_PAR_DEFAUT[definition.monde])


async def _traite(
    file: File,
    client: httpx.AsyncClient,
    expediteur: Expediteur,
    en_cours: _EnCours,
    bilan: Bilan,
    maintenant: datetime,
) -> None:
    ligne = en_cours.ligne
    definition = _definition(ligne.kind)
    if definition is None:
        if await file.classe(ligne, "abandoned") == "abandoned":
            bilan.abandoned += 1
        return
    if not _monde_allume(definition, ligne.reglages):
        if await file.classe(ligne, "dropped") == "dropped":
            bilan.dropped += 1
        return
    reprise = reprise_apres_les_heures_calmes(maintenant)
    if reprise is not None:
        match definition.aux_heures_calmes:
            case "differer":
                if await file.differe(ligne, max(reprise, maintenant + REPORT_MIN)):
                    bilan.deferred += 1
                elif await file.classe(ligne, "abandoned") == "abandoned":
                    bilan.abandoned += 1
                return
            case "abandonner":
                if await file.classe(ligne, "abandoned") == "abandoned":
                    bilan.abandoned_night += 1
                return
            case "passer":
                pass
            case autre:
                assert_never(autre)
    # Relue à chaque prise, y compris au sortir d'un report : ce qui était vrai la veille a pu cesser.
    if definition.condition is not None and not await file.condition_vraie(ligne):
        if await file.classe(ligne, "dropped") == "dropped":
            bilan.dropped += 1
        return
    texte = definition.texte
    # Un gabarit par forme : la forme est un paramètre, à lire comme les autres.
    if not isinstance(texte, str) or parametres_du_gabarit(texte):
        try:
            texte = forme_le_texte(texte, await file.parametres(ligne))
        except TexteRefuseError as refus:
            journal.warning("Texte push refusé (%s) : %s", definition.type.value, refus)
            if await file.classe(ligne, "abandoned") == "abandoned":
                bilan.refused_text += 1
            return
    en_cours.envoi_commence = True
    en_cours.resultat = await envoie(
        client,
        adresse=ligne.endpoint,
        p256dh=ligne.p256dh,
        auth=ligne.auth,
        ttl_s=ligne.ttl_restant_s,
        charge=charge_utile(texte, definition.chemin, expediteur.origine),
        definition=definition,
        vapid=expediteur.vapid,
        sujet=expediteur.sujet,
        hotes_de_test=expediteur.hotes_de_test,
    )
    await _conclut(file, ligne, en_cours.resultat, bilan)


async def _conclut(file: File, ligne: LigneDue, resultat: Resultat, bilan: Bilan) -> None:
    """Compte ce que la base a retenu : une ligne reprise ou classée entre-temps ne compte pas deux fois."""
    match resultat.issue:
        case Issue.ENVOYE:
            if await file.classe(ligne, "sent", resultat.statut) == "sent":
                bilan.sent += 1
        case Issue.EXPIRE | Issue.INVALIDE:
            # Ses lignes partent avec lui ; celles des autres appareils de la personne restent.
            if await file.efface_l_abonnement(ligne.subscription_id):
                bilan.expired += 1
        case Issue.A_REESSAYER | Issue.PANNE_INTERNE:
            # Une panne de NOTRE signature n'efface jamais un abonnement.
            match await file.classe(ligne, "retry", resultat.statut, resultat.reessayer_apres_s):
                case "queued":
                    bilan.retrying += 1
                case "abandoned":
                    bilan.abandoned += 1
        case Issue.REFUSE:
            if await file.classe(ligne, "abandoned", resultat.statut) == "abandoned":
                bilan.refused += 1
