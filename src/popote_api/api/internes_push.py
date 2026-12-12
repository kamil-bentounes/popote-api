"""`POST /internal/push/dispatch` : vide la file d'envoi push, appelée par `pg_cron` ou l'exploitation.

Idempotente par construction : une ligne prise est verrouillée et son état relu en base, un rejeu ne trouve
plus rien à envoyer. Le corps signé est ignoré (`pg_net` envoie `{}`). La réponse ne contient que des
nombres et `cron_alive` : ni identifiant, ni adresse.
"""

import logging

from fastapi import Request

from popote_api.api.internes import nouveau_routeur
from popote_api.errors import Probleme
from popote_api.infra.push_file import FilePush
from popote_api.push.lancement import expediteur_de, passe_si_libre

journal = logging.getLogger(__name__)

# Les états de `etat_du_reveil_push` (0192) où le réveil fait son travail : il dort faute de travail, ou son
# dernier appel a abouti.
REVEIL_SAIN = frozenset({"inactif_sans_travail", "ok"})

router = nouveau_routeur()


@router.post("/push/dispatch")
async def vide_la_file_push(request: Request) -> dict[str, int | bool]:
    """Une passe (15 s au plus), encadrée de deux relevés de la file.

    `overdue` et `cron_alive` sont relevés avant la passe : une panne du réveil se voit même si cette passe
    rattrape tout. `abandoned` (24 h) et `remaining` le sont après.
    """
    expediteur = expediteur_de(request.app.state.settings)
    if expediteur is None:
        journal.warning("Passe d'envoi refusée : push_non_configure.")
        raise Probleme(503, "push_indisponible", "Les notifications ne sont pas disponibles pour l'instant.")
    file = FilePush(request.app.state.base)
    avant = await file.retard()
    bilan = await passe_si_libre(request.app.state, expediteur)
    apres = await file.retard()
    return {
        "sent": bilan.sent,
        "retrying": bilan.retrying,
        "expired": bilan.expired,
        "refused": bilan.refused,
        "dropped": bilan.dropped,
        "deferred": bilan.deferred,
        "abandoned": apres.abandoned_24h,
        "overdue": avant.overdue,
        "remaining": apres.due,
        "cron_alive": avant.reveil in REVEIL_SAIN,
    }
