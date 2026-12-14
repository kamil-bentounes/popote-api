"""La lecture d'un lien contre un vrai serveur TLS local : IP épinglée, redirections, taille, durée, robots.

Aucune pile Supabase requise. Le résolveur rend des IP publiques ; la connexion TCP vers ces IP est
détournée vers le serveur local (`anyio.connect_tcp`, que httpcore appelle), qui note l'IP demandée.
Le certificat du serveur est signé par une autorité de test, la seule que le client croit pendant le test.
"""

import asyncio
import datetime
import gzip
import io
import logging
import os
import socket
import ssl
import time
import tracemalloc
import zlib
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field

import anyio
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from popote_api import journal
from popote_api.infra import link_reading
from popote_api.infra.link_reading import LinkRefused, Page, Reason, SiteImage, read_image, read_page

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


def _authority_and_leaf() -> Certificates:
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


@pytest.fixture(scope="module")
def certificates() -> Certificates:
    return _authority_and_leaf()


def _server_context(
    certificates: Certificates, site: LocalSite, tmp_path_factory: pytest.TempPathFactory
) -> ssl.SSLContext:
    folder = tmp_path_factory.mktemp("tls")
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


@pytest.fixture
async def site(
    certificates: Certificates, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> AsyncIterator[LocalSite]:
    site = LocalSite(names={SITE: [[PUBLIC_IP]], OTHER_SITE: [[OTHER_PUBLIC_IP]]})
    server = await asyncio.start_server(
        lambda reader, writer: _serve(site, reader, writer),
        "127.0.0.1",
        0,
        ssl=_server_context(certificates, site, tmp_path_factory),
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


async def read(site: LocalSite, url: str) -> Page:
    return await read_page(url, site.resolver)


async def refusal(site: LocalSite, url: str) -> Reason:
    with pytest.raises(LinkRefused) as refused:
        await read(site, url)
    return refused.value.reason


def redirect(location: str, status: int = 302) -> Reply:
    return Reply(status=status, headers=(("Location", location),), body=b"")


def html(body: bytes, *headers: tuple[str, str]) -> Reply:
    return Reply(headers=(("Content-Type", "text/html"), *headers), body=body)


def robots(text: str) -> Reply:
    return Reply(headers=(("Content-Type", "text/plain"),), body=text.encode())


def pages(site: LocalSite) -> list[str]:
    """Les chemins demandés, hors `robots.txt`."""
    return [request.path for request in site.received if request.path != "/robots.txt"]


async def test_la_page_est_lue_par_l_ip_verifiee_avec_le_nom_en_sni_et_en_host(site: LocalSite) -> None:
    site.replies["/tarte?part=4"] = Reply()

    page = await read(site, "https://Recettes.Example./tarte?part=4#etapes")

    assert page == Page(url=f"https://{SITE}/tarte?part=4", html=HTML)
    assert site.dialled == [(PUBLIC_IP, 443)] * 2
    assert site.server_names == [SITE] * 2
    assert [request.path for request in site.received] == ["/robots.txt", "/tarte?part=4"]
    for request in site.received:
        assert request.headers["host"] == SITE
        assert request.headers["user-agent"] == "PopoteLecture/1"
        assert request.headers["accept-encoding"] == "gzip, deflate"
    assert [request.headers["accept"] for request in site.received] == ["*/*", "text/html"]


async def test_une_ipv6_est_epinglee_entre_crochets(site: LocalSite) -> None:
    site.names[SITE] = [[PUBLIC_IPV6]]
    site.replies["/"] = Reply()

    assert (await read(site, f"https://{SITE}")).html == HTML
    assert site.dialled == [(PUBLIC_IPV6, 443)] * 2


async def test_le_certificat_est_verifie_contre_le_nom(site: LocalSite) -> None:
    site.names["ailleurs.example"] = [[PUBLIC_IP]]
    site.replies["/"] = Reply()

    assert await refusal(site, "https://ailleurs.example/") == Reason.UNREACHABLE
    assert site.received == []


async def test_un_nom_qui_resout_vers_une_adresse_privee_ne_connecte_rien(site: LocalSite) -> None:
    site.names[SITE] = [["10.0.0.5"]]

    assert await refusal(site, f"https://{SITE}/") == Reason.IP
    assert site.dialled == []


async def test_un_nom_a_deux_adresses_dont_une_privee_est_refuse(site: LocalSite) -> None:
    site.names[SITE] = [[PUBLIC_IP, "127.0.0.1"]]

    assert await refusal(site, f"https://{SITE}/") == Reason.IP
    assert site.dialled == []


async def test_rebinding_la_connexion_part_vers_l_ip_de_la_seule_resolution(site: LocalSite) -> None:
    site.names[SITE] = [[PUBLIC_IP], ["127.0.0.1"]]
    site.replies["/"] = Reply()

    await read(site, f"https://{SITE}/")

    assert site.questions == [SITE]
    assert site.dialled == [(PUBLIC_IP, 443)] * 2


async def test_si_la_premiere_ip_refuse_la_connexion_la_suivante_verifiee_est_essayee(
    site: LocalSite,
) -> None:
    site.names[SITE] = [[PUBLIC_IPV6, PUBLIC_IP, OTHER_PUBLIC_IP]]
    site.refused_ips = {PUBLIC_IP}
    site.replies["/"] = Reply()

    assert (await read(site, f"https://{SITE}/")).html == HTML
    assert site.questions == [SITE]
    assert site.dialled == [(PUBLIC_IP, 443), (OTHER_PUBLIC_IP, 443)] * 2


async def test_si_aucune_ip_ne_repond_le_lien_est_injoignable(site: LocalSite) -> None:
    site.refused_ips = {PUBLIC_IP}

    assert await refusal(site, f"https://{SITE}/") == Reason.UNREACHABLE


async def test_trois_redirections_reverifiees_et_chaque_nom_resolu_une_fois(site: LocalSite) -> None:
    site.replies |= {
        "/1": redirect("/2", 301),
        "/2": redirect(f"https://{OTHER_SITE}/3", 307),
        "/3": redirect(f"//{SITE}/fin?x=1", 308),
        "/fin?x=1": Reply(),
    }

    page = await read(site, f"https://{SITE}/1")

    assert page.url == f"https://{SITE}/fin?x=1"
    assert site.questions == [SITE, OTHER_SITE]
    assert [(request.headers["host"], request.path) for request in site.received] == [
        (SITE, "/robots.txt"),
        (SITE, "/1"),
        (SITE, "/2"),
        (OTHER_SITE, "/robots.txt"),
        (OTHER_SITE, "/3"),
        (SITE, "/fin?x=1"),
    ]
    assert site.dialled == [(PUBLIC_IP, 443)] * 3 + [(OTHER_PUBLIC_IP, 443)] * 2 + [(PUBLIC_IP, 443)]


async def test_une_quatrieme_redirection_est_refusee(site: LocalSite) -> None:
    site.replies |= {f"/{step}": redirect(f"/{step + 1}") for step in range(1, 5)}
    site.replies["/5"] = Reply()

    assert await refusal(site, f"https://{SITE}/1") == Reason.REDIRECT
    assert pages(site) == ["/1", "/2", "/3", "/4"]


@pytest.mark.parametrize(
    ("location", "reason"),
    [
        ("https://169.254.169.254/latest/meta-data/", Reason.ADDRESS),
        ("http://recettes.example/", Reason.ADDRESS),
        ("https://localhost/", Reason.ADDRESS),
        ("https://recettes.example:8443/", Reason.ADDRESS),
        ("https://prive.example/", Reason.IP),
    ],
)
async def test_une_redirection_est_verifiee_comme_une_adresse_neuve(
    site: LocalSite, location: str, reason: Reason
) -> None:
    site.names["prive.example"] = [["192.168.1.1"]]
    site.replies["/"] = redirect(location)

    assert await refusal(site, f"https://{SITE}/") == reason
    assert site.dialled == [(PUBLIC_IP, 443)] * 2


@pytest.mark.parametrize("location", ["", "https://[x/"])
async def test_une_redirection_sans_destination_lisible_est_refusee(site: LocalSite, location: str) -> None:
    site.replies["/"] = Reply(status=302, headers=(("Location", location),) if location else (), body=b"")

    assert await refusal(site, f"https://{SITE}/") == Reason.REDIRECT


async def test_aucun_cookie_ni_autorisation_n_est_envoye_meme_apres_une_redirection(site: LocalSite) -> None:
    site.replies["/robots.txt"] = Reply(status=404, headers=(("Set-Cookie", "robot=1; Path=/"),), body=b"")
    site.replies["/"] = Reply(
        status=302, headers=(("Location", "/suite"), ("Set-Cookie", "session=1; Path=/"))
    )
    site.replies["/suite"] = Reply()

    await read(site, f"https://{SITE}/")

    assert [request.path for request in site.received] == ["/robots.txt", "/", "/suite"]
    for request in site.received:
        assert "cookie" not in request.headers
        assert "authorization" not in request.headers


@pytest.mark.parametrize("status", [204, 304, 404, 500])
async def test_une_reponse_autre_que_200_est_refusee(site: LocalSite, status: int) -> None:
    site.replies["/"] = Reply(status=status, body=b"")

    assert await refusal(site, f"https://{SITE}/") == Reason.STATUS


@pytest.mark.parametrize(
    "headers",
    [
        (("Content-Type", "application/pdf"),),
        (),
        (("Content-Type", "text/html, application/pdf"),),
        (("Content-Type", "text/html"), ("Content-Encoding", "br")),
        (("Content-Type", "text/html"), ("Content-Encoding", "gzip, gzip")),
    ],
)
async def test_seul_le_html_en_clair_gzip_ou_deflate_est_lu(
    site: LocalSite, headers: tuple[tuple[str, str], ...]
) -> None:
    site.replies["/"] = Reply(headers=headers, body=b"%PDF-1.7")

    assert await refusal(site, f"https://{SITE}/") == Reason.CONTENT


def _gzip(data: bytes) -> bytes:
    return gzip.compress(data, mtime=0)


@pytest.mark.parametrize(
    ("encoding", "compress"),
    [("gzip", _gzip), ("deflate", zlib.compress), ("GZIP", _gzip)],
)
async def test_une_page_compressee_est_decompressee(
    site: LocalSite, encoding: str, compress: Callable[[bytes], bytes]
) -> None:
    site.replies["/"] = html(compress(HTML.encode()), ("Content-Encoding", encoding))

    assert (await read(site, f"https://{SITE}/")).html == HTML


async def test_un_corps_compresse_illisible_est_refuse(site: LocalSite) -> None:
    site.replies["/"] = html(b"pas du gzip", ("Content-Encoding", "gzip"))

    assert await refusal(site, f"https://{SITE}/") == Reason.CONTENT


async def test_une_bombe_de_decompression_s_arrete_a_2_mo(site: LocalSite) -> None:
    bomb = _gzip(b"a" * 3 * 1024 * 1024)
    assert len(bomb) < 5 * 1024
    site.replies["/"] = html(bomb, ("Content-Encoding", "gzip"))

    assert await refusal(site, f"https://{SITE}/") == Reason.SIZE


async def test_une_bombe_ne_gonfle_jamais_en_memoire(site: LocalSite) -> None:
    bomb = _gzip(bytes(100 * 1024 * 1024))
    assert len(bomb) < link_reading.MAX_SIZE
    site.replies["/"] = html(bomb, ("Content-Encoding", "gzip"))

    tracemalloc.start()
    try:
        assert await refusal(site, f"https://{SITE}/") == Reason.SIZE
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * link_reading.MAX_SIZE


async def test_2_mo_decompresses_passent_un_octet_de_plus_non(site: LocalSite) -> None:
    site.replies["/juste"] = html(_gzip(b"a" * link_reading.MAX_SIZE), ("Content-Encoding", "gzip"))
    site.replies["/trop"] = html(_gzip(b"a" * (link_reading.MAX_SIZE + 1)), ("Content-Encoding", "gzip"))

    assert len((await read(site, f"https://{SITE}/juste")).html) == link_reading.MAX_SIZE
    assert await refusal(site, f"https://{SITE}/trop") == Reason.SIZE


async def test_2_mo_compresses_au_plus_meme_si_la_decompression_est_petite(site: LocalSite) -> None:
    padded = _gzip(HTML.encode()) + bytes(link_reading.MAX_SIZE)
    site.replies["/"] = html(padded, ("Content-Encoding", "gzip"))

    assert await refusal(site, f"https://{SITE}/") == Reason.SIZE


async def test_une_page_en_clair_de_plus_de_2_mo_est_refusee(site: LocalSite) -> None:
    site.replies["/juste"] = html(b"a" * link_reading.MAX_SIZE)
    site.replies["/trop"] = html(b"a" * (link_reading.MAX_SIZE + 1))

    assert len((await read(site, f"https://{SITE}/juste")).html) == link_reading.MAX_SIZE
    assert await refusal(site, f"https://{SITE}/trop") == Reason.SIZE


async def test_un_enregistrement_tls_corrompu_rend_le_lien_injoignable(site: LocalSite) -> None:
    site.replies["/"] = Reply(body=b"x" * 1000, corrupt_record_after_headers=True)

    assert await refusal(site, f"https://{SITE}/") == Reason.UNREACHABLE


async def test_une_reponse_trop_lente_est_coupee(site: LocalSite, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(link_reading, "TOTAL_SECONDS", 0.3)
    site.replies["/"] = Reply(delay=5)

    started = asyncio.get_running_loop().time()
    assert await refusal(site, f"https://{SITE}/") == Reason.TIMEOUT
    assert asyncio.get_running_loop().time() - started < 2


async def test_la_duree_couvre_toute_la_chaine_de_redirections(
    site: LocalSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(link_reading, "TOTAL_SECONDS", 0.5)
    site.replies["/3"] = Reply()
    site.replies["/1"] = Reply(status=302, headers=(("Location", "/2"),), body=b"", delay=0.3)
    site.replies["/2"] = Reply(status=302, headers=(("Location", "/3"),), body=b"", delay=0.3)

    assert await refusal(site, f"https://{SITE}/1") == Reason.TIMEOUT


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/html; charset=iso-8859-1", "Crème brûlée".encode("latin-1")),
        ("text/html; charset=inconnu", "Crème brûlée".encode()),
        ("text/html; charset=undefined", "Crème brûlée".encode()),
        ("text/html; charset=idna", "Crème brûlée".encode()),
        ("text/html", "Crème brûlée".encode()),
    ],
)
async def test_le_texte_suit_le_jeu_de_caracteres_annonce_sinon_utf8(
    site: LocalSite, content_type: str, body: bytes
) -> None:
    site.replies["/"] = Reply(headers=(("Content-Type", content_type),), body=body)

    assert (await read(site, f"https://{SITE}/")).html == "Crème brûlée"


async def test_un_robots_txt_qui_interdit_refuse_sans_demander_la_page(site: LocalSite) -> None:
    site.replies["/robots.txt"] = robots("User-agent: *\nDisallow: /tarte")
    site.replies["/menu"] = Reply()

    assert await refusal(site, f"https://{SITE}/tarte?part=4") == Reason.ROBOTS
    assert pages(site) == []
    assert (await read(site, f"https://{SITE}/menu")).html == HTML


@pytest.mark.parametrize("status", [401, 403, 404, 410, 429])
async def test_un_robots_txt_absent_ou_refuse_permet_tout(site: LocalSite, status: int) -> None:
    site.replies["/robots.txt"] = Reply(status=status, body=b"User-agent: *\nDisallow: /")
    site.replies["/"] = Reply()

    assert (await read(site, f"https://{SITE}/")).html == HTML


@pytest.mark.parametrize("status", [500, 503, 304])
async def test_un_robots_txt_en_erreur_serveur_interdit_tout(site: LocalSite, status: int) -> None:
    site.replies["/robots.txt"] = Reply(status=status, body=b"")
    site.replies["/"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.ROBOTS
    assert pages(site) == []


async def test_un_robots_txt_injoignable_refuse_le_lien(site: LocalSite) -> None:
    site.replies["/robots.txt"] = Reply(body=b"x" * 1000, corrupt_record_after_headers=True)
    site.replies["/"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.UNREACHABLE
    assert pages(site) == []


async def test_le_robots_txt_du_nom_suivant_est_lu_a_chaque_redirection(site: LocalSite) -> None:
    site.replies[f"{OTHER_SITE}/robots.txt"] = robots("User-agent: PopoteLecture\nDisallow: /")
    site.replies["/"] = redirect(f"https://{OTHER_SITE}/tarte")
    site.replies["/tarte"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.ROBOTS
    assert pages(site) == ["/"]


async def test_les_regles_deja_lues_jugent_chaque_redirection_sur_le_meme_nom(site: LocalSite) -> None:
    site.replies["/robots.txt"] = robots("User-agent: *\nDisallow: /prive")
    site.replies["/"] = redirect("/prive/tarte")
    site.replies["/prive/tarte"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.ROBOTS
    assert [request.path for request in site.received] == ["/robots.txt", "/"]


async def test_le_robots_txt_suit_ses_redirections_verifiees_comme_des_adresses_neuves(
    site: LocalSite,
) -> None:
    site.replies[f"{SITE}/robots.txt"] = redirect(f"https://{OTHER_SITE}/regles.txt", 301)
    site.replies[f"{OTHER_SITE}/regles.txt"] = robots("User-agent: *\nDisallow: /")
    site.replies["/"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.ROBOTS
    assert site.questions == [SITE, OTHER_SITE]
    assert pages(site) == ["/regles.txt"]


async def test_une_redirection_du_robots_txt_vers_une_adresse_interne_refuse_le_lien(site: LocalSite) -> None:
    site.replies["/robots.txt"] = redirect("https://169.254.169.254/robots.txt")
    site.replies["/"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.ADDRESS
    assert pages(site) == []


async def test_un_robots_txt_compresse_est_lu(site: LocalSite) -> None:
    site.replies["/robots.txt"] = Reply(
        headers=(("Content-Type", "text/plain"), ("Content-Encoding", "gzip")),
        body=_gzip(b"User-agent: *\nDisallow: /"),
    )
    site.replies["/"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.ROBOTS


@pytest.mark.parametrize(
    "reply",
    [
        Reply(headers=(("Content-Type", "text/html"),), body=b"User-agent: *\nDisallow: /"),
        Reply(headers=(), body="\ufeffUser-agent: *\nDisallow: /".encode()),
    ],
)
async def test_le_robots_txt_se_lit_quel_que_soit_son_type_et_malgre_une_marque_d_ordre(
    site: LocalSite, reply: Reply
) -> None:
    site.replies["/robots.txt"] = reply
    site.replies["/"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.ROBOTS


async def test_un_robots_txt_de_plus_de_500_kio_est_refuse(site: LocalSite) -> None:
    rules = b"User-agent: *\nDisallow: /prive\n"
    limit = link_reading.MAX_ROBOTS_SIZE
    site.replies[f"{SITE}/robots.txt"] = Reply(headers=(), body=rules + b"#" * (limit - len(rules)))
    site.replies[f"{OTHER_SITE}/robots.txt"] = Reply(headers=(), body=rules + b"#" * (limit + 1 - len(rules)))
    site.replies["/"] = Reply()

    assert (await read(site, f"https://{SITE}/")).html == HTML
    assert await refusal(site, f"https://{OTHER_SITE}/") == Reason.SIZE


async def test_un_robots_txt_compresse_de_plus_de_500_kio_est_refuse_meme_petit_une_fois_lu(
    site: LocalSite,
) -> None:
    padded = _gzip(b"User-agent: *\nDisallow: /prive") + bytes(link_reading.MAX_ROBOTS_SIZE)
    site.replies["/robots.txt"] = Reply(headers=(("Content-Encoding", "gzip"),), body=padded)
    site.replies["/"] = Reply()

    assert await refusal(site, f"https://{SITE}/") == Reason.SIZE


async def test_des_regles_hostiles_ne_bloquent_pas_la_boucle(site: LocalSite) -> None:
    rule = "Allow: /*" + "a" * 30 + "ba\n"
    count = (link_reading.MAX_ROBOTS_SIZE - 20) // len(rule)
    site.replies["/robots.txt"] = robots("User-agent: *\n" + rule * count)
    target = "/" + "a" * 2_000
    site.replies[target] = Reply()
    gaps: list[float] = []

    # Le temps de calcul du fil de la boucle entre deux tours, non le temps écoulé : un runner chargé
    # retarde la boucle sans qu'elle calcule, et ce retard ne dit rien du code.
    async def tick() -> None:
        while True:
            before = time.thread_time()
            await asyncio.sleep(0)
            gaps.append(time.thread_time() - before)

    ticker = asyncio.create_task(tick())
    try:
        assert (await read(site, f"https://{SITE}{target}")).html == HTML
    finally:
        ticker.cancel()
    assert max(gaps) < 0.01


@pytest.fixture
def log_output() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    output = io.StringIO()
    journal.configure(output)
    try:
        yield output
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


async def test_les_journaux_ne_contiennent_ni_l_adresse_ni_le_contenu(
    site: LocalSite, log_output: io.StringIO
) -> None:
    site.names["chemin-secret.example"] = [["10.0.0.5"]]
    site.replies["/chemin-secret"] = Reply()

    await read(site, f"https://{SITE}/chemin-secret")
    await refusal(site, "https://chemin-secret.example/")

    written = log_output.getvalue()
    for secret in ("chemin-secret", SITE, PUBLIC_IP, "Tarte aux poireaux"):
        assert secret not in written


JPEG = b"\xff\xd8\xff\xe0" + bytes(60)
PNG = b"\x89PNG\r\n\x1a\n" + bytes(60)
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes(60)


def image(body: bytes, media_type: str) -> Reply:
    return Reply(headers=(("Content-Type", media_type),), body=body)


async def image_refusal(site: LocalSite, url: str, hosts: frozenset[str] = frozenset({SITE})) -> Reason:
    with pytest.raises(LinkRefused) as refused:
        await read_image(url, hosts, site.resolver)
    return refused.value.reason


@pytest.mark.parametrize(
    ("body", "media_type"), [(JPEG, "image/jpeg"), (PNG, "image/png"), (WEBP, "image/webp")]
)
async def test_l_image_d_un_hote_admis_est_lue_par_le_meme_chemin_que_la_page(
    site: LocalSite, body: bytes, media_type: str
) -> None:
    site.replies |= {
        "/robots.txt": robots("User-agent: *\nDisallow: /prive/"),
        "/plat.img": image(body, media_type),
    }

    read = await read_image(f"https://{SITE}/plat.img", frozenset({SITE}), site.resolver)

    assert read == SiteImage(body, media_type)
    assert [request.path for request in site.received] == ["/robots.txt", "/plat.img"]
    assert site.received[1].headers["accept"] == "image/jpeg, image/png, image/webp"
    assert site.dialled == [(PUBLIC_IP, 443)] * 2


async def test_un_hote_hors_de_la_liste_n_est_jamais_contacte(site: LocalSite) -> None:
    site.replies["/plat.jpg"] = image(JPEG, "image/jpeg")

    assert await image_refusal(site, f"https://{SITE}/plat.jpg", frozenset({OTHER_SITE})) == Reason.ADDRESS
    assert (site.questions, site.received) == ([], [])


async def test_une_redirection_vers_un_hote_hors_de_la_liste_est_refusee(site: LocalSite) -> None:
    site.replies |= {"/plat.jpg": redirect(f"https://{OTHER_SITE}/plat.jpg"), "/robots.txt": robots("")}
    site.replies[f"{OTHER_SITE}/plat.jpg"] = image(JPEG, "image/jpeg")

    assert await image_refusal(site, f"https://{SITE}/plat.jpg") == Reason.ADDRESS
    assert [(request.headers["host"], request.path) for request in site.received] == [
        (SITE, "/robots.txt"),
        (SITE, "/plat.jpg"),
    ]


async def test_l_image_interdite_par_robots_n_est_pas_lue(site: LocalSite) -> None:
    site.replies |= {
        "/robots.txt": robots("User-agent: *\nDisallow: /"),
        "/plat.jpg": image(JPEG, "image/jpeg"),
    }

    assert await image_refusal(site, f"https://{SITE}/plat.jpg") == Reason.ROBOTS
    assert pages(site) == []


@pytest.mark.parametrize(
    ("body", "media_type"),
    [
        (b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>", "image/svg+xml"),
        (HTML.encode(), "text/html"),
        (b"<html><script>alert(1)</script></html>", "image/png"),
        (PNG, "image/jpeg"),
        (b"GIF89a" + bytes(60), "image/gif"),
    ],
)
async def test_ce_qui_n_est_pas_l_image_annoncee_est_refuse(
    site: LocalSite, body: bytes, media_type: str
) -> None:
    site.replies["/plat"] = image(body, media_type)

    assert await image_refusal(site, f"https://{SITE}/plat") == Reason.CONTENT


async def test_une_image_absente_est_refusee(site: LocalSite) -> None:
    assert await image_refusal(site, f"https://{SITE}/disparue.jpg") == Reason.STATUS


async def test_une_image_trop_lourde_est_refusee(site: LocalSite) -> None:
    site.replies["/lourde.jpg"] = image(JPEG + bytes(link_reading.MAX_SIZE), "image/jpeg")

    assert await image_refusal(site, f"https://{SITE}/lourde.jpg") == Reason.SIZE
