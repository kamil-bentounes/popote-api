"""Un vrai serveur TLS local qui tient lieu de sites : la lecture d'un lien s'y joue sans réseau.

Le résolveur rend des IP publiques ; la connexion TCP vers ces IP est détournée vers le serveur local
(`anyio.connect_tcp`, que httpcore appelle), qui note l'IP demandée. Le certificat du serveur est signé par
une autorité de test, la seule que le client croit pendant le test.
"""

import asyncio
import datetime
import os
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import anyio
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from popote_api.infra import link_reading

SITE = "recettes.example"
OTHER_SITE = "autre.example"
PUBLIC_IP = "93.184.216.34"
OTHER_PUBLIC_IP = "93.184.216.35"
PUBLIC_IPV6 = "2606:2800:220:1:248:1893:25c8:1946"
HTML = "<html><head><title>Tarte aux poireaux</title></head><body>Préchauffer le four.</body></html>"


@dataclass(frozen=True)
class Certificates:
    authority: str
    chain: str
    key: str


@dataclass(frozen=True)
class Reply:
    status: int = 200
    headers: tuple[tuple[str, str], ...] = (("Content-Type", "text/html; charset=utf-8"),)
    body: bytes = HTML.encode()
    delay: float = 0.0
    corrupt_record_after_headers: bool = False


@dataclass
class Received:
    path: str
    headers: dict[str, str]


@dataclass
class LocalSite:
    """Le serveur local, ce qu'il a reçu, et les questions posées au résolveur.

    Une réponse se cherche par nom et chemin (`autre.example/robots.txt`), puis par chemin seul.
    """

    replies: dict[str, Reply] = field(default_factory=dict)
    received: list[Received] = field(default_factory=list)
    server_names: list[str] = field(default_factory=list)
    dialled: list[tuple[str, int]] = field(default_factory=list)
    refused_ips: set[str] = field(default_factory=set)
    names: dict[str, list[list[str]]] = field(default_factory=dict)
    questions: list[str] = field(default_factory=list)

    async def resolver(self, host: str) -> list[str]:
        """Chaque question prend la réponse suivante du nom ; la dernière se répète."""
        self.questions.append(host)
        answers = self.names[host]
        return answers.pop(0) if len(answers) > 1 else answers[0]


def authority_and_leaf() -> Certificates:
    now = datetime.datetime.now(datetime.UTC)
    authority_key = ec.generate_private_key(ec.SECP256R1())
    authority_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Autorité de test")])
    authority = (
        x509.CertificateBuilder()
        .subject_name(authority_name)
        .issuer_name(authority_name)
        .public_key(authority_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(authority_key.public_key()), critical=False)
        .sign(authority_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, SITE)]))
        .issuer_name(authority_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(SITE), x509.DNSName(OTHER_SITE)]), critical=False
        )
        .add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(authority_key.public_key()), critical=False
        )
        .sign(authority_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    return Certificates(
        authority=authority.public_bytes(pem).decode(),
        chain=leaf.public_bytes(pem).decode(),
        key=leaf_key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode(),
    )


def _server_context(certificates: Certificates, site: LocalSite, folder: Path) -> ssl.SSLContext:
    (folder / "chain.pem").write_text(certificates.chain)
    (folder / "key.pem").write_text(certificates.key)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(folder / "chain.pem", folder / "key.pem")

    def note_server_name(_: ssl.SSLObject, name: str | None, __: ssl.SSLContext) -> None:
        site.server_names.append(name or "")

    context.sni_callback = note_server_name
    return context


async def _serve(site: LocalSite, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
    path = head[0].split(" ")[1]
    headers = {name.lower(): value for name, value in (line.split(": ", 1) for line in head[1:] if line)}
    site.received.append(Received(path, headers))
    reply = site.replies.get(headers["host"] + path) or site.replies.get(path, Reply(status=404, body=b""))
    await asyncio.sleep(reply.delay)
    lines = [f"HTTP/1.1 {reply.status} X", *(f"{name}: {value}" for name, value in reply.headers)]
    lines += [f"Content-Length: {len(reply.body)}", "Connection: close", "", ""]
    if reply.corrupt_record_after_headers:
        writer.write("\r\n".join(lines).encode("latin-1"))
        await writer.drain()
        # Un enregistrement TLS de données dont le chiffré est faux, écrit sous la couche TLS.
        with socket.socket(fileno=os.dup(writer.get_extra_info("socket").fileno())) as raw:
            raw.sendall(b"\x17\x03\x03\x00\x20" + bytes(32))
    else:
        writer.write("\r\n".join(lines).encode("latin-1") + reply.body)
        await writer.drain()
    writer.close()


@asynccontextmanager
async def served_site(
    certificates: Certificates, monkeypatch: pytest.MonkeyPatch, folder: Path
) -> AsyncIterator[LocalSite]:
    """Le serveur local en marche, le client détourné vers lui et ne croyant que l'autorité de test."""
    site = LocalSite(names={SITE: [[PUBLIC_IP]], OTHER_SITE: [[OTHER_PUBLIC_IP]]})
    server = await asyncio.start_server(
        lambda reader, writer: _serve(site, reader, writer),
        "127.0.0.1",
        0,
        ssl=_server_context(certificates, site, folder),
    )
    port = server.sockets[0].getsockname()[1]
    connect = anyio.connect_tcp

    async def connect_to_local_server(remote_host: str, remote_port: int, **options: object) -> object:
        site.dialled.append((remote_host, remote_port))
        if remote_host in site.refused_ips:
            raise OSError("connexion refusée")
        return await connect("127.0.0.1", port)

    monkeypatch.setattr(anyio, "connect_tcp", connect_to_local_server)
    monkeypatch.setattr(
        link_reading, "TLS_CONTEXT", ssl.create_default_context(cadata=certificates.authority)
    )
    try:
        yield site
    finally:
        server.close()
        server.abort_clients()
        await server.wait_closed()


def redirect(location: str, status: int = 302) -> Reply:
    return Reply(status=status, headers=(("Location", location),), body=b"")


def html(body: bytes, *headers: tuple[str, str]) -> Reply:
    return Reply(headers=(("Content-Type", "text/html"), *headers), body=body)


def robots(text: str) -> Reply:
    return Reply(headers=(("Content-Type", "text/plain"),), body=text.encode())
