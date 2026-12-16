"""Les avis de sécurité par mail (0.4bis S10b ; NIST SP 800-63B-4 § 4.6, FIDO « User Communications »).

Trois événements préviennent la personne : une connexion par code sur un compte qui a au moins une clé
d'accès, une clé ajoutée, une clé retirée. L'avis part APRÈS la réponse (tâche d'arrière-plan), donc après
la validation de la transaction de la route : une transaction annulée n'envoie rien, et un échec d'envoi ne
change ni le statut ni le cookie.

L'adresse et la présence d'une clé se lisent dans une transaction à part, celle de la personne
(`base.personne`) : la route n'a ni l'une ni l'autre sous la main (la connexion par code n'a pas de contexte
de personne). L'avis part vers la boîte qui reçoit déjà les codes : il avertit si la boîte n'est pas volée.
Rien de ce qui sort d'ici ne porte l'adresse, l'adresse IP ni le texte de l'agent ; les journaux ne disent
que le type d'une erreur.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from starlette.datastructures import State

from popote_api.infra.db import Base
from popote_api.infra.mails import GenreDAvis, MessageAvis, TypeDeMail, envoie_sans_remonter
from popote_api.security.appareil import Appareil

journal = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AvisDemande:
    """Ce que la route sait au moment de la réponse ; l'adresse se lit plus tard."""

    personne: UUID = field(repr=False)
    genre: GenreDAvis
    appareil: Appareil
    quand: datetime


async def envoie_l_avis(app_state: State, demande: AvisDemande) -> None:
    """Après la réponse : rien n'en remonte, une erreur se journalise par son type seul."""
    try:
        adresse = await _adresse_a_prevenir(app_state.base, demande)
    except Exception as erreur:  # une tâche d'arrière-plan ne fait jamais échouer une réponse déjà partie
        journal.error("Mail (avis) non envoyé : lecture du compte impossible (%s)", type(erreur).__name__)
        return
    if adresse is None:
        if demande.genre is not GenreDAvis.connexion_par_code:
            # Une clé ajoutée ou retirée prévient toujours : ce silence-là ne doit pas passer inaperçu.
            journal.error("Mail (avis) non envoyé : aucune adresse sur le compte (%s)", demande.genre.value)
        return
    try:
        message = MessageAvis(adresse, demande.genre, demande.appareil, demande.quand)
    except ValueError as erreur:  # une adresse de compte avec un blanc : le mail n'est pas écrit
        journal.error("Mail (avis) non envoyé : message invalide (%s)", type(erreur).__name__)
        return
    await envoie_sans_remonter(app_state.mails.envoie_l_avis, message, TypeDeMail.avis)


async def _adresse_a_prevenir(base: Base, demande: AvisDemande) -> str | None:
    """L'adresse du compte, ou `None` s'il n'y a personne à prévenir : compte sans adresse ou, pour une
    connexion par code, sans clé d'accès (le code est alors la voie ordinaire, pas un repli)."""
    async with base.personne(demande.personne) as curseur:
        await curseur.execute("select public.mon_email() as email")
        ligne = await curseur.fetchone()
        if ligne is None or not ligne["email"]:
            return None
        if demande.genre is GenreDAvis.connexion_par_code:
            await curseur.execute("select count(*) as n from public.mes_cles()")
            decompte = await curseur.fetchone()
            if decompte is None or decompte["n"] == 0:
                return None
        return str(ligne["email"])
