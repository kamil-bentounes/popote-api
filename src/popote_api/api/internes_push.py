"""`POST /internal/push/dispatch` : vide la file d'envoi push, appelée par `pg_cron` ou l'exploitation.

Idempotente par construction : une ligne prise est verrouillée et son état relu en base, un rejeu ne trouve
plus rien à envoyer. Le corps signé est ignoré (`pg_net` envoie `{}`). La réponse ne contient que des
nombres et `cron_alive` : ni identifiant, ni adresse.
"""

import asyncio
import logging

from fastapi import Request
from py_vapid import Vapid02

from popote_api.api.internes import nouveau_routeur
from popote_api.config import Settings
from popote_api.errors import Probleme
from popote_api.infra.push_file import FilePush
from popote_api.push.passe import Bilan, Expediteur, vide_la_file

journal = logging.getLogger(__name__)

# Les états de `etat_du_reveil_push` (0192) où le réveil fait son travail : il dort faute de travail, ou son
# dernier appel a abouti.
REVEIL_SAIN = frozenset({"inactif_sans_travail", "ok"})

router = nouveau_routeur()


def _expediteur(reglages: Settings) -> Expediteur | None:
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


@router.post("/push/dispatch")
async def vide_la_file_push(request: Request) -> dict[str, int | bool]:
    """Une passe (15 s au plus), encadrée de deux relevés de la file.

    `overdue` et `cron_alive` sont relevés avant la passe : une panne du réveil se voit même si cette passe
    rattrape tout. `abandoned` (24 h) et `remaining` le sont après.
    """
    expediteur = _expediteur(request.app.state.settings)
    if expediteur is None:
        journal.warning("Passe d'envoi refusée : push_non_configure.")
        raise Probleme(503, "push_indisponible", "Les notifications ne sont pas disponibles pour l'instant.")
    file = FilePush(request.app.state.base)
    avant = await file.retard()
    # Une passe à la fois par processus : elle tient seule ses cinq envois simultanés et ses connexions.
    # Un appel qui la trouve en cours ne fait que relever la file : celle qui tourne fait le travail.
    verrou: asyncio.Lock = request.app.state.passe_push
    if verrou.locked():
        bilan = Bilan()
    else:
        async with verrou:
            bilan = await vide_la_file(file, request.app.state.client_push, expediteur)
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
