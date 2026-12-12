"""Lancer une passe d'envoi depuis l'application : la route interne, ou après la réponse d'un essai."""

import asyncio
import logging

from py_vapid import Vapid02
from starlette.datastructures import State

from popote_api.config import Settings
from popote_api.infra.push_file import FilePush
from popote_api.push.passe import Bilan, Expediteur, vide_la_file

journal = logging.getLogger(__name__)


def expediteur_de(reglages: Settings) -> Expediteur | None:
    """`None` si le push est coupé, ou s'il manque les clés ou l'origine où pointent les notifications."""
    privee, sujet, origine = reglages.vapid_private_key, reglages.vapid_subject, reglages.public_base_url
    if not reglages.push_actif or privee is None or sujet is None or origine is None:
        return None
    return Expediteur(
        vapid=Vapid02.from_raw(privee.get_secret_value().encode()),
        sujet=sujet,
        origine=str(origine).rstrip("/"),
        hotes_de_test=reglages.push_hotes_de_test_poses,
    )


async def passe_si_libre(etat: State, expediteur: Expediteur) -> Bilan:
    """Une passe à la fois par processus : elle tient seule ses cinq envois simultanés et ses connexions.

    Un appel qui la trouve en cours rend un bilan vide : celle qui tourne prend les lignes une à une jusqu'à
    vider la file, donc aussi celles nées depuis son départ.
    """
    verrou: asyncio.Lock = etat.passe_push
    if verrou.locked():
        return Bilan()
    async with verrou:
        return await vide_la_file(FilePush(etat.base), etat.client_push, expediteur)


async def vide_apres_la_reponse(etat: State) -> None:
    """Après la réponse d'un essai : le conteneur est éveillé, l'essai part tout de suite.

    Aucune erreur ne remonte, la réponse est partie : la ligne reste en file et le réveil par `pg_cron` (0192)
    la reprend. Le journal ne dit que le type de l'erreur, jamais son texte (une adresse peut s'y trouver).
    La passe se borne elle-même (`passe.BUDGET_S`), annulation comprise.
    """
    expediteur = expediteur_de(etat.settings)
    if expediteur is None:  # coupé depuis la mise en file
        return
    try:
        await passe_si_libre(etat, expediteur)
    except Exception as erreur:  # une tâche d'arrière-plan ne fait jamais échouer une réponse déjà partie
        journal.error("Passe après un essai push en échec : %s", type(erreur).__name__)
