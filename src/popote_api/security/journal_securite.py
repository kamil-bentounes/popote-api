"""Le journal de sécurité (migration 0136) : la liste fermée des événements et l'écriture.

L'écriture se fait par `public.journalise`, dans la transaction de l'appelant : le curseur vient de
`base.connexion()` ou de `base.service()` (jamais du contexte personne : `authenticated` n'a pas l'`execute`).
Un événement ne porte ni e-mail, ni IP, ni agent : des clés HMAC (`security/empreintes.py`) et des
identifiants.
"""

import logging
from enum import StrEnum
from uuid import UUID

import psycopg

from popote_api.infra.db import Curseur

journal = logging.getLogger(__name__)


class Evenement(StrEnum):
    """Les valeurs sont celles de la contrainte `security_event.kind` : un test compare les deux listes."""

    connexion_reussie = "connexion_reussie"
    connexion_ratee = "connexion_ratee"
    connexion_bloquee = "connexion_bloquee"
    deconnexion = "deconnexion"
    reauthentification_reussie = "reauthentification_reussie"
    reauthentification_ratee = "reauthentification_ratee"
    session_fermee = "session_fermee"
    mot_de_passe_change = "mot_de_passe_change"
    reinitialisation_demandee = "reinitialisation_demandee"
    reinitialisation_utilisee = "reinitialisation_utilisee"
    invitation_creee = "invitation_creee"
    invitation_acceptee = "invitation_acceptee"
    invitation_revoquee = "invitation_revoquee"
    compte_supprime = "compte_supprime"
    compte_repris = "compte_repris"
    verification_fuites_indisponible = "verification_fuites_indisponible"
    code_demande = "code_demande"
    connexion_par_code = "connexion_par_code"
    cle_ajoutee = "cle_ajoutee"
    connexion_par_cle = "connexion_par_cle"
    cle_suspecte = "cle_suspecte"
    cle_supprimee = "cle_supprimee"
    invitation_envoyee = "invitation_envoyee"
    invitation_renvoyee = "invitation_renvoyee"
    banque_debranchee = "banque_debranchee"
    mail_abandonne = "mail_abandonne"
    role_transfere = "role_transfere"
    foyer_quitte = "foyer_quitte"
    membre_retire = "membre_retire"
    depart_efface = "depart_efface"
    rappel_depart_envoye = "rappel_depart_envoye"
    renouvellement_demande = "renouvellement_demande"
    signalement_lu_par_proprietaire = "signalement_lu_par_proprietaire"


async def journalise(
    curseur: Curseur,
    evenement: Evenement,
    *,
    personne: UUID | None = None,
    session: UUID | None = None,
    invitation: UUID | None = None,
    cle_compte: bytes | None = None,
    cle_ip: bytes | None = None,
    request_id: str | None = None,
) -> None:
    """Écrit un événement dans la transaction du curseur. `cle_compte` et `cle_ip` viennent d'`Empreintes`."""
    await curseur.execute(
        "select public.journalise(%s, %s, %s, %s, %s, %s, %s)",
        (str(evenement), personne, session, invitation, cle_compte, cle_ip, request_id),
    )


async def journalise_sans_lever(
    curseur: Curseur,
    evenement: Evenement,
    *,
    personne: UUID | None = None,
    session: UUID | None = None,
    cle_compte: bytes | None = None,
    cle_ip: bytes | None = None,
    request_id: str | None = None,
) -> None:
    """Écrit l'événement d'un REFUS sans jamais faire échouer la transaction qui porte l'essai compté.

    Une erreur de la base annule la transaction entière, essai compris : l'écriture se fait donc dans un
    point de sauvegarde, que l'erreur annule seul. L'événement manque alors, le type de l'erreur est
    journalisé (jamais son message) et l'essai reste compté. Une connexion perdue lève encore à la
    validation : rien à protéger.
    """
    try:
        async with curseur.connection.transaction():
            await journalise(
                curseur,
                evenement,
                personne=personne,
                session=session,
                cle_compte=cle_compte,
                cle_ip=cle_ip,
                request_id=request_id,
            )
    except psycopg.Error as erreur:
        journal.error("Journal de sécurité : %s non écrit (%s)", evenement.value, type(erreur).__name__)
