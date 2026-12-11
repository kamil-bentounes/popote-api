"""Lire le lien d'une recette fourni par une personne, sans jamais atteindre un réseau interne (SSRF, API7).

L'adresse est vérifiée sans résolution ; puis le nom est résolu une seule fois, par nous, et chaque adresse
rendue est vérifiée : la connexion ne part que vers une adresse vérifiée, jamais vers le nom, qui ne sert
qu'au SNI, au certificat et à l'en-tête `Host`. Chaque redirection repart du début ; la durée et la taille
sont bornées sur toute la lecture.
"""

import asyncio
import ipaddress
import re
import socket
import ssl
import zlib
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address
from urllib.parse import urljoin, urlsplit

import httpx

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
TOTAL_SECONDS = 10.0
MAX_SIZE = 2 * 1024 * 1024  # octets reçus, et octets après décompression
MAX_REDIRECTS = 3
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
READABLE_ENCODINGS = frozenset({"identity", "gzip", "deflate"})
# Un en-tête gzip ou zlib, reconnu par zlib : `deflate` est en pratique envoyé dans l'un ou l'autre.
GZIP_OR_ZLIB = zlib.MAX_WBITS | 32
HEADERS = {"User-Agent": "PopoteLecture/1", "Accept": "text/html", "Accept-Encoding": "gzip, deflate"}
# Les autorités de certifi, comme httpx par défaut, sans lire `SSL_CERT_FILE` ni `SSL_CERT_DIR`.
TLS_CONTEXT = httpx.create_ssl_context(trust_env=False)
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
    REDIRECT = "redirect"
    STATUS = "status"
    CONTENT = "content"
    SIZE = "size"
    TIMEOUT = "timeout"


class LinkRefused(Exception):
    """Le lien n'est pas lu ; `reason` sert aux journaux et aux mesures, la personne voit un seul refus."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class CheckedAddress:
    host: str
    target: str

    @property
    def url(self) -> str:
        return f"https://{self.host}{self.target}"


@dataclass(frozen=True)
class Page:
    url: str
    html: str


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


async def read_page(url: str, resolver: Resolver = system_resolver) -> Page:
    """La page HTML du lien et son adresse finale ; `LinkRefused` pour ce qui ne se lit pas sans risque."""
    try:
        async with asyncio.timeout(TOTAL_SECONDS):
            return await _follow_redirects(url, resolver)
    except (TimeoutError, httpx.TimeoutException) as error:
        raise LinkRefused(Reason.TIMEOUT) from error
    except (httpx.TransportError, ssl.SSLError) as error:
        # httpcore ne traduit une erreur TLS qu'à la poignée de main ; un enregistrement faux ensuite passe.
        raise LinkRefused(Reason.UNREACHABLE) from error


async def _follow_redirects(url: str, resolver: Resolver) -> Page:
    for _ in range(MAX_REDIRECTS + 1):
        address = check_address(url)
        addresses = await resolve_and_check(address.host, resolver)
        # Un client par saut : ni cookie ni connexion ouverte ne passe d'un nom à l'autre.
        async with httpx.AsyncClient(
            verify=TLS_CONTEXT,
            trust_env=False,
            follow_redirects=False,
            timeout=TOTAL_SECONDS,
            headers=HEADERS,
        ) as client:
            response = await _send(client, address, addresses)
            try:
                if response.status_code not in REDIRECT_STATUSES:
                    return Page(address.url, await _read_html(response))
                url = _redirect_target(address, response)
            finally:
                await response.aclose()
    raise LinkRefused(Reason.REDIRECT)


async def _send(
    client: httpx.AsyncClient, address: CheckedAddress, addresses: tuple[IPAddress, ...]
) -> httpx.Response:
    """La réponse de la première adresse qui accepte la connexion, dans l'ordre, sans autre résolution."""
    *others, last = addresses
    for ip in others:
        try:
            return await client.send(_pinned_request(client, address, ip), stream=True)
        except httpx.ConnectError:
            continue
    return await client.send(_pinned_request(client, address, last), stream=True)


def _pinned_request(client: httpx.AsyncClient, address: CheckedAddress, ip: IPAddress) -> httpx.Request:
    netloc = f"[{ip}]" if ip.version == 6 else str(ip)
    return client.build_request(
        "GET",
        f"https://{netloc}{address.target}",
        headers={"Host": address.host},
        extensions={"sni_hostname": address.host},
    )


def _redirect_target(address: CheckedAddress, response: httpx.Response) -> str:
    location: str | None = response.headers.get("Location")
    if not location:
        raise LinkRefused(Reason.REDIRECT)
    try:
        return urljoin(address.url, location)
    except ValueError as error:
        raise LinkRefused(Reason.REDIRECT) from error


async def _read_html(response: httpx.Response) -> str:
    if response.status_code != httpx.codes.OK:
        raise LinkRefused(Reason.STATUS)
    media_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if media_type != "text/html" or encoding not in READABLE_ENCODINGS:
        raise LinkRefused(Reason.CONTENT)
    decompressor = None if encoding == "identity" else zlib.decompressobj(GZIP_OR_ZLIB)
    try:
        body = await _read_bounded(response, decompressor)
    except zlib.error as error:
        raise LinkRefused(Reason.CONTENT) from error
    return _decode(body, response.charset_encoding)


async def _read_bounded(response: httpx.Response, decompressor: "zlib._Decompress | None") -> bytes:
    """Le corps brut, décompressé ici par morceaux bornés : une bombe s'arrête au premier octet de trop."""
    received = 0
    body = bytearray()
    async for chunk in response.aiter_raw():
        received += len(chunk)
        if received > MAX_SIZE:
            raise LinkRefused(Reason.SIZE)
        body += chunk if decompressor is None else decompressor.decompress(chunk, MAX_SIZE + 1 - len(body))
        if len(body) > MAX_SIZE:
            raise LinkRefused(Reason.SIZE)
    return bytes(body)


def _decode(body: bytes, charset: str | None) -> str:
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except (LookupError, UnicodeError):  # jeu inconnu, ou qui refuse `replace` (`idna`, `undefined`)
        return body.decode("utf-8", errors="replace")
