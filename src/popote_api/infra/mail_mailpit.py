"""La boîte de la pile Supabase locale (Mailpit), par SMTP : local seulement (`mail_provider=mailpit`).

Le harnais de bout en bout du front y relit le code de connexion par l'API web de Mailpit. L'hôte est écrit
ici en dur, seul le port se règle : rien ne peut partir ailleurs que sur la machine. Ni l'adresse, ni l'objet,
ni le texte n'entrent dans un message d'exception.
"""

import asyncio
import smtplib
from email.message import EmailMessage
from email.utils import formataddr
from typing import Final

from popote_api.config import Settings
from popote_api.infra.mails import EnvoiParEnveloppe, MailIndisponible
from popote_api.infra.mails_textes import Enveloppe

HOTE: Final = "127.0.0.1"
EXPEDITEUR: Final = formataddr(("Popote", "bonjour@notre-popote.fr"))
# Par opération SMTP (connexion, salut, chaque commande) : une boîte locale répond en quelques millisecondes.
DELAI_S: Final = 3.0


class EnvoiMailpit(EnvoiParEnveloppe):
    def __init__(
        self,
        port: int,
        origines: frozenset[str],
        origine_publique: str | None = None,
        *,
        delai_s: float = DELAI_S,
    ) -> None:
        super().__init__(origines, origine_publique)
        self._port = port
        self._delai_s = delai_s

    def __repr__(self) -> str:
        return f"EnvoiMailpit(port={self._port})"

    async def _transmet(self, enveloppe: Enveloppe) -> None:
        message = EmailMessage()
        message["From"] = EXPEDITEUR
        message["To"] = enveloppe.destinataire
        message["Subject"] = enveloppe.objet
        message.set_content(enveloppe.texte)
        if enveloppe.html is not None:
            message.add_alternative(enveloppe.html, subtype="html")
        try:
            await asyncio.to_thread(self._depose, message)
        except (OSError, smtplib.SMTPException):
            raise MailIndisponible("La boîte locale (Mailpit) ne répond pas.") from None

    def _depose(self, message: EmailMessage) -> None:
        with smtplib.SMTP(HOTE, self._port, timeout=self._delai_s) as smtp:
            smtp.send_message(message)


def cree_envoi_mailpit(reglages: Settings) -> EnvoiMailpit:
    if reglages.mailpit_smtp_port is None:
        raise ValueError("Envoi Mailpit : mail_provider=mailpit exige mailpit_smtp_port.")
    origine_publique = reglages.public_base_url
    return EnvoiMailpit(
        reglages.mailpit_smtp_port,
        reglages.origines,
        str(origine_publique).rstrip("/") if origine_publique is not None else None,
    )
