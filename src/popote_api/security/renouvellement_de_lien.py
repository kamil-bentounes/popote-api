"""Redemander un lien d'invitation (0.4ter F9 ; R1, R8 ; spec § 4.5, § 4.7).

L'invité dont le lien ne marche plus le dit à l'hôte, sans compte. UN appel, `demande_un_renouvellement`
(0252) : les créneaux par IP puis par jeton envoyé, puis, pour un lien éligible seulement, la demande notée
et au plus un mail à l'hôte par 24 heures glissantes, mis en file dans la même transaction. Tout autre jeton
(inconnu, mal formé, accepté, annulé, sans adresse, sans hôte, échu depuis plus de sept jours) rend le même
résultat : la réponse ne dit jamais si le lien existe.

Ni le jeton ni son empreinte ne sont journalisés.
"""

from dataclasses import dataclass
from uuid import UUID

from popote_api.config import Settings
from popote_api.infra.db import Base
from popote_api.security.acceptation_invitation import Bloquee, empreinte_du_lien
from popote_api.security.empreintes import Empreintes


@dataclass(frozen=True, slots=True)
class Recue:
    """La demande est passée ; `mail` : la ligne mise en file pour l'hôte, nulle s'il n'y a rien à envoyer."""

    mail: UUID | None


async def demande_un_nouveau_lien(
    base: Base, empreintes: Empreintes, reglages: Settings, *, jeton: str, ip: str | None
) -> Recue | Bloquee:
    """Lève `PoivreAbsentError` sans poivre (la route répond 503), avant toute écriture."""
    cle_ip = empreintes.cle_ip_requise(ip)
    cle_du_jeton = empreintes.cle_de_renouvellement_requise(jeton)
    async with base.connexion() as curseur:
        await curseur.execute(
            "select attente_s, mail_id from public.demande_un_renouvellement(%s, %s, %s, %s, %s, %s)",
            (
                empreinte_du_lien(jeton),
                cle_ip,
                cle_du_jeton,
                reglages.renouvellement_demandes_par_ip,
                reglages.renouvellement_demandes_par_lien,
                reglages.renouvellement_fenetre_s,
            ),
        )
        ligne = await curseur.fetchone()
    if ligne is None:
        raise RuntimeError("demande_un_renouvellement n'a rien rendu")
    if ligne["attente_s"]:
        return Bloquee(ligne["attente_s"])
    return Recue(ligne["mail_id"])
