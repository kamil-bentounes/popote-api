"""Chiffre (RFC 8291), signe (VAPID, RFC 8292) et envoie un message de push.

Rien d'`httpx` ne sort d'ici : son exception cite l'adresse de l'abonné, un secret. Une cause propre à UNE
ligne (clé hors courbe, délai, panne réseau) devient un résultat, jamais une exception : un abonnement
empoisonné n'arrête pas la passe.
"""

import asyncio
import time
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Final
from urllib.parse import urlsplit

import http_ece
import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid02

from popote_api.push.adresse import adresse_push_valide
from popote_api.push.cles import decode_auth, decode_p256dh
from popote_api.push.types import DefinitionDePush

# `httpx` borne chaque phase, pas la durée totale : `asyncio.timeout` borne le tout.
DELAI: Final = httpx.Timeout(5.0, connect=3.0)
DELAI_MURAL_S: Final = 8.0
# RFC 8292 : la signature vit 24 h au plus.
VIE_DE_LA_SIGNATURE_S: Final = 12 * 3600
RETRY_AFTER_MAX_S: Final = 86_400


class Issue(StrEnum):
    ENVOYE = "sent"  # 201 seulement (RFC 8030 § 5)
    EXPIRE = "expired"  # 404 (RFC 8030 § 7.3) ; 410 traité pareil
    A_REESSAYER = "retry"  # 429, 5xx, délai, réseau
    REFUSE = "refused"  # 3xx, autre 2xx, autre 4xx : définitif
    INVALIDE = "invalid"  # l'abonnement stocké est inexploitable (clé hors courbe) : il sera supprimé
    PANNE_INTERNE = "internal"  # notre signature VAPID a échoué : on réessaie, on ne supprime rien


@dataclass(frozen=True, slots=True)
class Resultat:
    issue: Issue
    statut: int | None
    reessayer_apres_s: int | None = None


def nouveau_client() -> httpx.AsyncClient:
    """Aucune redirection suivie, aucun proxy lu dans l'environnement : l'adresse reçue reste telle quelle."""
    return httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=DELAI, http2=False)


def delai_de_reprise(valeur: str | None, maintenant: datetime) -> int | None:
    """`Retry-After` : un entier de secondes ou une date HTTP (RFC 9110 § 10.2.3) ; illisible : `None`."""
    if not valeur:
        return None
    if valeur.isascii() and valeur.isdigit():
        # Au-delà de sept chiffres c'est déjà le plafond ; `int` refuse les nombres de plus de 4300 chiffres.
        return RETRY_AFTER_MAX_S if len(valeur) > 7 else min(int(valeur), RETRY_AFTER_MAX_S)
    try:
        date = parsedate_to_datetime(valeur)
    except (TypeError, ValueError):
        return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=UTC)
    return max(0, min(int((date - maintenant).total_seconds()), RETRY_AFTER_MAX_S))


def classe(statut: int, retry_after: str | None, maintenant: datetime) -> Resultat:
    if statut == 201:
        return Resultat(Issue.ENVOYE, statut)
    if statut in (404, 410):
        return Resultat(Issue.EXPIRE, statut)
    if statut == 429 or 500 <= statut <= 599:
        return Resultat(Issue.A_REESSAYER, statut, delai_de_reprise(retry_after, maintenant))
    return Resultat(Issue.REFUSE, statut)


def chiffre(charge: bytes, p256dh: str, auth: str) -> bytes:
    """`aes128gcm` (RFC 8188) avec une clé éphémère et le secret d'authentification de l'abonné (RFC 8291)."""
    corps: bytes = http_ece.encrypt(
        charge,
        # Web Push impose P-256 (RFC 8291 § 3.1, la clé `p256dh` de l'abonné) : le navigateur ne déchiffre
        # rien d'autre. semgrep, qui demande P-384, est écarté pour cette seule ligne.
        # nosemgrep: python.cryptography.security.insufficient-ec-key-size.insufficient-ec-key-size
        private_key=ec.generate_private_key(ec.SECP256R1()),
        dh=decode_p256dh(p256dh),
        auth_secret=decode_auth(auth),
        version="aes128gcm",
    )
    return corps


def audience(adresse: str) -> str:
    """L'origine du service, normalisée : hôte en minuscules, sans le port 443."""
    morceaux = urlsplit(adresse)
    port = f":{morceaux.port}" if morceaux.port not in (None, 443) else ""
    return f"{morceaux.scheme}://{(morceaux.hostname or '').lower()}{port}"


def en_tetes(
    adresse: str, ttl_s: int, definition: DefinitionDePush, vapid: Vapid02, sujet: str
) -> dict[str, str]:
    revendications = {
        "aud": audience(adresse),
        "sub": sujet,
        "exp": int(time.time()) + VIE_DE_LA_SIGNATURE_S,
    }
    return {
        **vapid.sign(revendications),
        # Le temps RESTANT avant l'échéance de la ligne, pas la durée du type.
        "TTL": str(max(1, ttl_s)),
        "Urgency": definition.urgence,
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
    }


async def envoie(
    client: httpx.AsyncClient,
    *,
    adresse: str,
    p256dh: str,
    auth: str,
    ttl_s: int,
    charge: bytes,
    definition: DefinitionDePush,
    vapid: Vapid02,
    sujet: str,
    hotes_de_test: Collection[str] = (),
) -> Resultat:
    """Ne lève jamais pour une cause propre à UNE ligne."""
    # Défense en profondeur : l'adresse est revérifiée à chaque envoi.
    if not adresse_push_valide(adresse, hotes_de_test=hotes_de_test):
        return Resultat(Issue.REFUSE, None)
    try:
        corps = chiffre(charge, p256dh, auth)
    except (
        ValueError,
        http_ece.ECEException,
    ):  # les clés de l'abonné seulement : hors courbe, base64, taille
        return Resultat(Issue.INVALIDE, None)
    try:
        entetes = en_tetes(adresse, ttl_s, definition, vapid, sujet)
    except Exception:  # NOTRE signature a échoué : une panne de service, jamais la faute de l'abonné
        return Resultat(Issue.PANNE_INTERNE, None)
    statut: int | None = None
    retry_after: str | None = None
    try:
        async with asyncio.timeout(DELAI_MURAL_S):
            # `stream` : l'état et les en-têtes se lisent, jamais le corps de la réponse.
            async with client.stream(
                "POST", adresse, content=corps, headers=entetes, follow_redirects=False
            ) as reponse:
                statut, retry_after = reponse.status_code, reponse.headers.get("retry-after")
    except (httpx.HTTPError, TimeoutError):
        # On sort du bloc `except` avant de rendre : aucun `__context__` ne porte l'exception d'`httpx`.
        pass
    if statut is None:
        return Resultat(Issue.A_REESSAYER, None)
    return classe(statut, retry_after, datetime.now(UTC))
