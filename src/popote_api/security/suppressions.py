"""La fin des suppressions de compte : vider Auth pour chaque personne que `efface_mes_donnees` a inscrite.

`efface_mes_donnees` efface les données et inscrit la personne dans `compte_a_supprimer` ; le compte Auth part
ensuite, par `DELETE /me` ou, si Auth était en panne, par ce module. La ligne part avec `auth.users`.
"""

import logging
from dataclasses import dataclass
from typing import Final

from popote_api.infra.auth_admin import AuthAdmin, AuthAdminError, AuthIndisponible
from popote_api.infra.db import Base

journal = logging.getLogger(__name__)

PERSONNES_PAR_PASSAGE: Final = 50


@dataclass(frozen=True, slots=True)
class Bilan:
    supprimes: int
    en_echec: int


async def termine_les_suppressions(base: Base, auth_admin: AuthAdmin) -> Bilan:
    """Un passage, les plus anciennes d'abord. Rejouer ne change rien : un `404` d'Auth vaut succès."""
    async with base.service() as curseur:
        await curseur.execute(
            "select person_id from public.comptes_a_supprimer(%s) as t (person_id)", (PERSONNES_PAR_PASSAGE,)
        )
        personnes = [ligne["person_id"] for ligne in await curseur.fetchall()]
    supprimes = en_echec = 0
    for rang, personne in enumerate(personnes):
        try:
            await auth_admin.supprime_compte(personne)
        except AuthIndisponible as erreur:
            # Auth ne répond pas : les suivants échoueraient de même, chacun après son délai. On s'arrête.
            journal.warning("Auth indisponible, passage interrompu : %s", erreur)
            en_echec += len(personnes) - rang
            break
        except AuthAdminError as erreur:
            journal.warning("Suppression d'un compte refusée ou impossible dans Auth : %s", erreur)
            en_echec += 1
        else:
            supprimes += 1
    return Bilan(supprimes, en_echec)
