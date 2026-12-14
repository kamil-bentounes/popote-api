"""La boîte Mailpit de la pile Supabase locale, par SMTP : le harnais de bout en bout du front y relit."""

import asyncio
import email
import email.policy
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pytest
from _commun import reglages
from pydantic import ValidationError

from popote_api.config import Settings
from popote_api.infra.mail_mailpit import EnvoiMailpit
from popote_api.infra.mails import MailIndisponible, MessageCode, cree_envoi_mail

ADRESSE = "sam@exemple.fr"
CODE = "042317"


def message_de_code() -> MessageCode:
    return MessageCode(ADRESSE, CODE, 10, datetime.now(UTC) + timedelta(minutes=10))


class ServeurSmtp:
    """Un serveur SMTP minimal sur 127.0.0.1 : il garde le contenu de chaque `DATA` reçu."""

    def __init__(self, *, muet: bool = False) -> None:
        self.recus: list[EmailMessage] = []
        self._muet = muet  # vrai : il accepte la connexion et ne salue jamais

    async def sert(self, lecteur: asyncio.StreamReader, ecrivain: asyncio.StreamWriter) -> None:
        if self._muet:
            await lecteur.read()
            return
        ecrivain.write(b"220 boite locale\r\n")
        while ligne := await lecteur.readline():
            commande = ligne.decode("ascii").strip().upper()
            if commande.startswith("DATA"):
                ecrivain.write(b"354 fin par un point\r\n")
                contenu = await lecteur.readuntil(b"\r\n.\r\n")
                message = email.message_from_bytes(contenu[: -len(b".\r\n")], policy=email.policy.default)
                assert isinstance(message, EmailMessage)
                self.recus.append(message)
                ecrivain.write(b"250 range\r\n")
            elif commande.startswith("QUIT"):
                ecrivain.write(b"221 au revoir\r\n")
                await ecrivain.drain()
                break
            else:
                ecrivain.write(b"250 ok\r\n")
            await ecrivain.drain()
        ecrivain.close()


@asynccontextmanager
async def serveur(*, muet: bool = False) -> AsyncIterator[tuple[ServeurSmtp, int]]:
    smtp = ServeurSmtp(muet=muet)
    ecoute = await asyncio.start_server(smtp.sert, "127.0.0.1", 0, limit=2**20)
    try:
        yield smtp, ecoute.sockets[0].getsockname()[1]
    finally:
        ecoute.close()


async def test_le_code_arrive_dans_la_boite_avec_son_texte_et_son_html() -> None:
    async with serveur() as (smtp, port):
        envoi = EnvoiMailpit(port, frozenset({"http://localhost:56373"}), "http://localhost:56373")
        assert await envoi.envoie_le_code(message_de_code()) is None

    [recu] = smtp.recus
    assert recu["To"] == ADRESSE
    assert recu["From"] == "Popote <bonjour@notre-popote.fr>"
    assert recu["Subject"] == "Ton code de connexion Popote"
    texte = recu.get_body(preferencelist=("plain",))
    html = recu.get_body(preferencelist=("html",))
    assert texte is not None and CODE in texte.get_content()
    assert html is not None and CODE in html.get_content()


async def test_une_boite_injoignable_rend_le_mail_indisponible_sans_rien_recopier() -> None:
    async with serveur() as (_, port):
        pass  # le port est fermé à la sortie du bloc
    with pytest.raises(MailIndisponible) as erreur:
        await EnvoiMailpit(port, frozenset()).envoie_le_code(message_de_code())
    assert ADRESSE not in str(erreur.value) and CODE not in str(erreur.value)
    assert erreur.value.__cause__ is None and erreur.value.__suppress_context__


async def test_une_boite_qui_ne_repond_pas_rend_la_main_a_son_delai() -> None:
    async with serveur(muet=True) as (_, port):
        debut = asyncio.get_running_loop().time()
        with pytest.raises(MailIndisponible):
            await EnvoiMailpit(port, frozenset(), delai_s=0.2).envoie_le_code(message_de_code())
        assert asyncio.get_running_loop().time() - debut < 2


def test_le_fournisseur_mailpit_envoie_vers_le_port_de_la_pile() -> None:
    envoi = cree_envoi_mail(reglages("local", mail_provider="mailpit", mailpit_smtp_port=56325))
    assert type(envoi) is EnvoiMailpit
    assert repr(envoi) == "EnvoiMailpit(port=56325)"


def test_mailpit_exige_son_port() -> None:
    with pytest.raises(ValidationError, match="mailpit_smtp_port"):
        reglages("local", mail_provider="mailpit")


@pytest.mark.parametrize("env", ["essai", "prod"])
def test_mailpit_est_refuse_hors_local(env: str) -> None:
    with pytest.raises(ValidationError, match="mail_provider"):
        Settings.model_validate(
            {
                "env": env,
                "relay_secret": "s" * 32,
                "database_url": "postgresql://x:y@127.0.0.1:1/rien",
                "mail_provider": "mailpit",
                "mailpit_smtp_port": 56325,
            }
        )
