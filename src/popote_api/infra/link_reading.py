"""Lire le lien d'une recette fourni par une personne, sans jamais atteindre un réseau interne (SSRF, API7).

L'adresse est vérifiée sans résolution ; puis le nom est résolu une seule fois, par nous, et chaque adresse
rendue est vérifiée : la connexion ne part que vers une adresse vérifiée, jamais vers le nom, qui ne sert
qu'au SNI, au certificat et à l'en-tête `Host`. Chaque redirection repart du début ; la durée et la taille
sont bornées sur toute la lecture. Le `robots.txt` de chaque nom est lu par le même chemin et juge chaque
saut.

L'image d'une recette du catalogue se lit par le même chemin (`read_image`), et seulement chez les hôtes
admis : à chaque saut, l'hôte doit en être, et le corps doit être l'image que son type annonce. Le
`robots.txt` d'un hôte admis suit ses redirections hors de la liste (RFC 9309 § 2.3.1.2) : elle borne d'où
vient l'image, pas d'où viennent les règles.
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

from popote_api.infra.robots import RobotsRules, parse_robots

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
# Le minimum que la RFC 9309 demande de savoir lire ; au-delà, des règles tronquées laisseraient passer.
MAX_ROBOTS_SIZE = 500 * 1024
ROBOTS_AGENT = "PopoteLecture"
MAX_REDIRECTS = 3
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
READABLE_ENCODINGS = frozenset({"identity", "gzip", "deflate"})
# Un en-tête gzip ou zlib, reconnu par zlib : `deflate` est en pratique envoyé dans l'un ou l'autre.
GZIP_OR_ZLIB = zlib.MAX_WBITS | 32
HEADERS = {"User-Agent": "PopoteLecture/1", "Accept-Encoding": "gzip, deflate"}
PAGE_ACCEPT = "text/html"
IMAGE_ACCEPT = "image/jpeg, image/png, image/webp"
# Un serveur strict sur la négociation rendrait 406 à `text/html`, qui vaudrait « tout permis ».
ROBOTS_ACCEPT = "*/*"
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
    ROBOTS = "robots"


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


@dataclass(frozen=True)
class SiteImage:
    content: bytes
    media_type: str


# Le début de chaque type admis : un corps qui n'est pas l'image annoncée n'est jamais gardé.
IMAGE_SIGNATURES: dict[str, Callable[[bytes], bool]] = {
    "image/jpeg": lambda content: content.startswith(b"\xff\xd8\xff"),
    "image/png": lambda content: content.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/webp": lambda content: content[:4] == b"RIFF" and content[8:12] == b"WEBP",
}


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
    return await _within_limits(_Reading(resolver).page(url))


async def read_image(url: str, hosts: frozenset[str], resolver: Resolver = system_resolver) -> SiteImage:
    """L'image JPEG, PNG ou WEBP de l'adresse, lue chez les seuls `hosts`, redirections comprises."""
    return await _within_limits(_Reading(resolver).image(url, hosts))


async def _within_limits[T](reading: Awaitable[T]) -> T:
    try:
        async with asyncio.timeout(TOTAL_SECONDS):
            return await reading
    except (TimeoutError, httpx.TimeoutException) as error:
        raise LinkRefused(Reason.TIMEOUT) from error
    except (httpx.TransportError, ssl.SSLError) as error:
        # httpcore ne traduit une erreur TLS qu'à la poignée de main ; un enregistrement faux ensuite passe.
        raise LinkRefused(Reason.UNREACHABLE) from error


class _Reading:
    """Une lecture : chaque nom n'y est résolu qu'une fois, et son `robots.txt` n'y est lu qu'une fois."""

    def __init__(self, resolver: Resolver) -> None:
        self._resolver = resolver
        self._addresses: dict[str, tuple[IPAddress, ...]] = {}
        self._robots: dict[str, RobotsRules] = {}

    async def page(self, url: str) -> Page:
        address, html = await self._follow_redirects(url, PAGE_ACCEPT, _read_html, check_robots=True)
        return Page(address.url, html)

    async def image(self, url: str, hosts: frozenset[str]) -> SiteImage:
        _, image = await self._follow_redirects(
            url, IMAGE_ACCEPT, _read_image, check_robots=True, hosts=hosts
        )
        return image

    async def _follow_redirects[T](
        self,
        url: str,
        accept: str,
        read: Callable[[httpx.Response], Awaitable[T]],
        *,
        check_robots: bool,
        hosts: frozenset[str] | None = None,
    ) -> tuple[CheckedAddress, T]:
        for _ in range(MAX_REDIRECTS + 1):
            address = check_address(url)
            if hosts is not None and address.host not in hosts:
                raise LinkRefused(Reason.ADDRESS)
            addresses = await self._resolve(address.host)
            if check_robots:
                await self._check_robots(address)
            # Un client par saut : ni cookie ni connexion ouverte ne passe d'une requête à l'autre.
            async with httpx.AsyncClient(
                verify=TLS_CONTEXT,
                trust_env=False,
                follow_redirects=False,
                timeout=TOTAL_SECONDS,
                headers={**HEADERS, "Accept": accept},
            ) as client:
                response = await _send(client, address, addresses)
                try:
                    if response.status_code not in REDIRECT_STATUSES:
                        return address, await read(response)
                    url = _redirect_target(address, response)
                finally:
                    await response.aclose()
        raise LinkRefused(Reason.REDIRECT)

    async def _resolve(self, host: str) -> tuple[IPAddress, ...]:
        if host not in self._addresses:
            self._addresses[host] = await resolve_and_check(host, self._resolver)
        return self._addresses[host]

    async def _check_robots(self, address: CheckedAddress) -> None:
        if address.host not in self._robots:
            _, rules = await self._follow_redirects(
                f"https://{address.host}/robots.txt", ROBOTS_ACCEPT, _read_robots, check_robots=False
            )
            self._robots[address.host] = rules
        # Hors de la boucle : des règles hostiles coûtent jusqu'à quelques dixièmes de seconde de calcul.
        if not await asyncio.to_thread(self._robots[address.host].allows, address.target):
            raise LinkRefused(Reason.ROBOTS)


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
    if _media_type(response) != "text/html":
        raise LinkRefused(Reason.CONTENT)
    return _decode(await _read_body(response, MAX_SIZE), response.charset_encoding)


async def _read_image(response: httpx.Response) -> SiteImage:
    if response.status_code != httpx.codes.OK:
        raise LinkRefused(Reason.STATUS)
    media_type = _media_type(response)
    if (signature := IMAGE_SIGNATURES.get(media_type)) is None:
        raise LinkRefused(Reason.CONTENT)
    content = await _read_body(response, MAX_SIZE)
    if not signature(content):
        raise LinkRefused(Reason.CONTENT)
    return SiteImage(content, media_type)


def _media_type(response: httpx.Response) -> str:
    content_type: str = response.headers.get("Content-Type", "")
    return content_type.partition(";")[0].strip().lower()


async def _read_robots(response: httpx.Response) -> RobotsRules:
    """Absent ou refusé (4xx), tout est permis ; en erreur, tout est interdit (RFC 9309 § 2.3.1).

    Le type annoncé n'est pas lu : bien des serveurs rendent `robots.txt` sous un autre que `text/plain`.
    """
    if response.is_client_error:
        return RobotsRules()
    if not response.is_success:
        raise LinkRefused(Reason.ROBOTS)
    text = (await _read_body(response, MAX_ROBOTS_SIZE)).decode("utf-8-sig", errors="replace")
    # Hors de la boucle, comme la lecture des règles : 500 Kio de règles coûtent des centièmes de seconde.
    return await asyncio.to_thread(parse_robots, text, ROBOTS_AGENT)


async def _read_body(response: httpx.Response, max_size: int) -> bytes:
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding not in READABLE_ENCODINGS:
        raise LinkRefused(Reason.CONTENT)
    decompressor = None if encoding == "identity" else zlib.decompressobj(GZIP_OR_ZLIB)
    try:
        return await _read_bounded(response, decompressor, max_size)
    except zlib.error as error:
        raise LinkRefused(Reason.CONTENT) from error


async def _read_bounded(
    response: httpx.Response, decompressor: "zlib._Decompress | None", max_size: int
) -> bytes:
    """Le corps brut, décompressé ici par morceaux bornés : une bombe s'arrête au premier octet de trop."""
    received = 0
    body = bytearray()
    async for chunk in response.aiter_raw():
        received += len(chunk)
        if received > max_size:
            raise LinkRefused(Reason.SIZE)
        body += chunk if decompressor is None else decompressor.decompress(chunk, max_size + 1 - len(body))
        if len(body) > max_size:
            raise LinkRefused(Reason.SIZE)
    return bytes(body)


def _decode(body: bytes, charset: str | None) -> str:
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except (LookupError, UnicodeError):  # jeu inconnu, ou qui refuse `replace` (`idna`, `undefined`)
        return body.decode("utf-8", errors="replace")
