"""Lire le lien d'une recette fourni par une personne, sans jamais atteindre un réseau interne (SSRF, API7).

L'adresse est vérifiée sans résolution ; puis le nom est résolu une seule fois, par nous, et chaque adresse
rendue est vérifiée : la connexion ne part que vers une adresse vérifiée, jamais vers le nom.
"""

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address
from urllib.parse import urlsplit

type IPAddress = IPv4Address | IPv6Address
type Resolver = Callable[[str], Awaitable[Iterable[str]]]

MAX_URL_LENGTH = 2048
HTTPS_PORT = 443
# Étiquette DNS (RFC 1123) : lettres, chiffres et tirets, ni en tête ni en fin, 63 caractères au plus.
LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
# Un dernier nom numérique ou hexadécimal fait lire l'hôte comme une IPv4 (`127.1`, `0x7f.0x1`) : WHATWG.
NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")
INTERNAL_NAMES = frozenset({"localhost"})
INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".corp", ".intranet", ".arpa")
# Des réseaux que `is_global` laisse passer, selon la version de Python, ou qui mènent à une IPv4 cachée.
REFUSED_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "100.64.0.0/10",
        "192.0.0.0/24",
        "192.88.99.0/24",
        "198.18.0.0/15",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "2001::/32",
        "2002::/16",
    )
)


class Reason(StrEnum):
    ADDRESS = "address"
    IP = "ip"
    UNREACHABLE = "unreachable"


class LinkRefused(Exception):
    """Le lien n'est pas lu ; `reason` sert aux journaux et aux mesures, la personne voit un seul refus."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class CheckedAddress:
    host: str
    target: str


def check_address(url: str) -> CheckedAddress:
    """L'hôte et la cible (chemin et requête) d'une adresse `https` publique, sans rien résoudre."""
    if len(url) > MAX_URL_LENGTH or not (url.isascii() and url.isprintable()) or " " in url:
        raise LinkRefused(Reason.ADDRESS)
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as error:
        raise LinkRefused(Reason.ADDRESS) from error
    if parts.scheme != "https" or "@" in parts.netloc or port not in {None, HTTPS_PORT}:
        raise LinkRefused(Reason.ADDRESS)
    host = (parts.hostname or "").removesuffix(".")
    if not _is_public_name(host):
        raise LinkRefused(Reason.ADDRESS)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    # Le chemin vide devient « / » : l'adresse lue peut dépasser d'un caractère celle reçue.
    if len(f"https://{host}{target}") > MAX_URL_LENGTH:
        raise LinkRefused(Reason.ADDRESS)
    return CheckedAddress(host, target)


def _is_public_name(host: str) -> bool:
    labels = host.split(".")
    return (
        len(labels) >= 2
        and len(host) <= 253
        and all(LABEL.fullmatch(label) for label in labels)
        and not NUMERIC_LABEL.fullmatch(labels[-1])
        and host not in INTERNAL_NAMES
        and not host.endswith(INTERNAL_SUFFIXES)
    )


def check_ip(text: str) -> IPAddress:
    """L'adresse, si elle est publique ; une IPv4 enveloppée dans une IPv6 est jugée et rendue en IPv4."""
    try:
        address: IPAddress = ipaddress.ip_address(text)
    except ValueError as error:
        raise LinkRefused(Reason.IP) from error
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if not _is_public(address):
        raise LinkRefused(Reason.IP)
    return address


def _is_public(address: IPAddress) -> bool:
    if isinstance(address, IPv6Address) and (address.scope_id or address.is_site_local):
        return False
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not any(address in network for network in REFUSED_NETWORKS)
    )


async def system_resolver(host: str) -> list[str]:
    entries = await asyncio.get_running_loop().getaddrinfo(host, HTTPS_PORT, type=socket.SOCK_STREAM)
    return [str(entry[4][0]) for entry in entries]


async def resolve_and_check(host: str, resolver: Resolver = system_resolver) -> tuple[IPAddress, ...]:
    """Les adresses du nom, IPv4 d'abord, toutes vérifiées : une seule refusée refuse le nom entier.

    Refuser le tout, et non trier, ferme le rebinding mixte : un nom qui rend une adresse publique et une
    privée ne laisse pas choisir celle qui répondra.
    """
    try:
        texts = await resolver(host)
    except OSError as error:
        raise LinkRefused(Reason.UNREACHABLE) from error
    addresses = list(dict.fromkeys(check_ip(text) for text in texts))
    if not addresses:
        raise LinkRefused(Reason.IP)
    return tuple(sorted(addresses, key=lambda address: address.version))
