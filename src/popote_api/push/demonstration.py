"""Le faux déclencheur de l'essai (Budget cœur C14) : les neuf notifications du Budget, une fois chacune.

Chacune part avec son vrai texte et son vrai écran, formés et revérifiés comme à l'envoi, mais sans que sa
condition soit vraie : le propriétaire voit sur son téléphone ce que le budget lui enverra. Les réglages et
les heures calmes ne comptent pas : on la demande, comme l'essai de l'écran Notifications.
"""

import asyncio
import contextlib
from typing import Final
from uuid import UUID

import httpx

from popote_api.infra.push_file import FilePush, LigneDue
from popote_api.push.charge import charge_utile
from popote_api.push.envoi import envoie
from popote_api.push.garde_texte import forme_le_texte
from popote_api.push.passe import Bilan, Expediteur, conclut
from popote_api.push.types import DEFINITIONS, TypeDePush

# Celle qui a viré, posé le budget ou proposé : un prénom de démonstration, jamais celui d'un membre.
PRENOM_DE_DEMONSTRATION: Final = "Léa"
# Sous le délai de 25 s de la route. Une ligne pas encore classée reste prise : la passe la reprendra
# et l'écartera, sa condition étant fausse.
DELAI_S: Final = 15.0


async def envoie_la_demonstration(
    file: FilePush,
    client: httpx.AsyncClient,
    expediteur: Expediteur,
    personne: UUID,
    demonstration: UUID,
    *,
    delai_s: float = DELAI_S,
) -> tuple[int, Bilan]:
    """Le nombre de lignes prises, et ce que leur envoi a donné ; une démonstration rejouée ne prend rien."""
    bilan = Bilan()
    lignes = await file.prend_la_demonstration_budget(personne, demonstration)

    async def une(ligne: LigneDue) -> None:
        definition = DEFINITIONS[TypeDePush(ligne.kind)]
        texte = forme_le_texte(definition.texte, {"prenom": PRENOM_DE_DEMONSTRATION})
        resultat = await envoie(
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
        await conclut(file, ligne, resultat, bilan)

    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(delai_s), asyncio.TaskGroup() as groupe:
            for ligne in lignes:
                groupe.create_task(une(ligne))
    return len(lignes), bilan
