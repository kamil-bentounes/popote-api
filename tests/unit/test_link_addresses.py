"""Le lien d'une recette vérifié avant toute connexion : l'adresse sans résolution, puis chaque IP résolue."""

import json
import socket
from collections.abc import Iterable
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path

import pytest

from popote_api.infra.link_reading import (
    CheckedAddress,
    LinkRefused,
    Reason,
    Resolver,
    check_address,
    check_ip,
    resolve_and_check,
    system_resolver,
)

VECTORS = json.loads((Path(__file__).parent / "hostile_link_addresses.json").read_text(encoding="utf-8"))


def test_the_table_holds_at_least_forty_hostile_addresses() -> None:
    assert len(VECTORS["urls"]) >= 40


@pytest.mark.parametrize("url", [vector["url"] for vector in VECTORS["urls"]], ids=lambda url: repr(url)[:60])
def test_a_hostile_address_is_refused_without_resolving(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_resolution(*args: object, **kwargs: object) -> None:
        raise AssertionError("aucune résolution pendant la vérification de l'adresse")

    monkeypatch.setattr(socket, "getaddrinfo", no_resolution)

    with pytest.raises(LinkRefused) as refused:
        check_address(url)
    assert refused.value.reason is Reason.ADDRESS


def test_an_address_longer_than_2048_characters_is_refused() -> None:
    url = "https://exemple.fr/" + "a" * (2048 - len("https://exemple.fr/") + 1)

    with pytest.raises(LinkRefused):
        check_address(url)


def test_an_address_of_2048_characters_is_accepted() -> None:
    url = "https://exemple.fr/" + "a" * (2048 - len("https://exemple.fr/"))

    assert check_address(url).host == "exemple.fr"


def test_the_length_bound_holds_on_the_address_once_its_empty_path_becomes_a_slash() -> None:
    url = "https://exemple.fr?" + "a" * (2048 - len("https://exemple.fr?"))

    with pytest.raises(LinkRefused):
        check_address(url)


def test_a_label_of_64_characters_is_refused_and_one_of_63_accepted() -> None:
    with pytest.raises(LinkRefused):
        check_address(f"https://{'a' * 64}.fr/")
    assert check_address(f"https://{'a' * 63}.fr/").host == f"{'a' * 63}.fr"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://www.marmiton.org/recettes/recette_gratin.aspx",
            CheckedAddress("www.marmiton.org", "/recettes/recette_gratin.aspx"),
        ),
        ("https://exemple.fr", CheckedAddress("exemple.fr", "/")),
        ("https://exemple.fr:443/a?b=1#etape-2", CheckedAddress("exemple.fr", "/a?b=1")),
        ("https://Exemple.FR./Gratin", CheckedAddress("exemple.fr", "/Gratin")),
        ("HTTPS://exemple.fr/x", CheckedAddress("exemple.fr", "/x")),
        ("https://xn--crme-6oa.fr/", CheckedAddress("xn--crme-6oa.fr", "/")),
        (
            "https://exemple.fr/r%C3%A9cette?q=cr%C3%A8me",
            CheckedAddress("exemple.fr", "/r%C3%A9cette?q=cr%C3%A8me"),
        ),
        ("https://cafe.be/", CheckedAddress("cafe.be", "/")),
        ("https://0x.fr/", CheckedAddress("0x.fr", "/")),
        ("https://123.fr/", CheckedAddress("123.fr", "/")),
    ],
)
def test_a_public_https_address_gives_its_host_and_target(url: str, expected: CheckedAddress) -> None:
    assert check_address(url) == expected


@pytest.mark.parametrize("text", [vector["ip"] for vector in VECTORS["ips"]])
def test_an_ip_outside_the_public_internet_is_refused(text: str) -> None:
    with pytest.raises(LinkRefused) as refused:
        check_ip(text)
    assert refused.value.reason is Reason.IP


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("93.184.216.34", IPv4Address("93.184.216.34")),
        ("2606:2800:220:1:248:1893:25c8:1946", IPv6Address("2606:2800:220:1:248:1893:25c8:1946")),
        ("::ffff:93.184.216.34", IPv4Address("93.184.216.34")),
    ],
)
def test_a_public_ip_passes_and_a_wrapped_ipv4_is_judged_and_kept_as_ipv4(
    text: str, expected: IPv4Address | IPv6Address
) -> None:
    assert check_ip(text) == expected


# --- Résolution : une seule, et chaque adresse vérifiée ------------------------------------------


def resolver_of(*addresses: str) -> tuple[list[str], Resolver]:
    questions: list[str] = []

    async def resolve(host: str) -> Iterable[str]:
        questions.append(host)
        return addresses

    return questions, resolve


async def test_every_resolved_address_is_kept_ipv4_first_without_duplicates() -> None:
    questions, resolver = resolver_of(
        "2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34", "93.184.216.34", "151.101.1.1"
    )

    addresses = await resolve_and_check("exemple.fr", resolver)

    assert addresses == (
        IPv4Address("93.184.216.34"),
        IPv4Address("151.101.1.1"),
        IPv6Address("2606:2800:220:1:248:1893:25c8:1946"),
    )
    assert questions == ["exemple.fr"]


@pytest.mark.parametrize(
    "addresses",
    [
        pytest.param(("93.184.216.34", "10.0.0.5"), id="une-privee-parmi-des-publiques"),
        pytest.param(("2606:2800:220:1:248:1893:25c8:1946", "::1"), id="bouclage-ipv6-parmi-des-publiques"),
        pytest.param(("10.0.0.5",), id="seulement-privee"),
        pytest.param((), id="aucune-adresse"),
    ],
)
async def test_one_refused_address_refuses_the_whole_name(addresses: tuple[str, ...]) -> None:
    _, resolver = resolver_of(*addresses)

    with pytest.raises(LinkRefused) as refused:
        await resolve_and_check("exemple.fr", resolver)
    assert refused.value.reason is Reason.IP


async def test_a_name_that_does_not_resolve_is_unreachable() -> None:
    async def failing(host: str) -> Iterable[str]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    with pytest.raises(LinkRefused) as refused:
        await resolve_and_check("exemple.fr", failing)
    assert refused.value.reason is Reason.UNREACHABLE


async def test_the_system_resolver_asks_once_for_port_443(monkeypatch: pytest.MonkeyPatch) -> None:
    questions: list[tuple[object, ...]] = []

    def getaddrinfo(*args: object, **kwargs: object) -> list[tuple[object, ...]]:
        questions.append(args[:2])
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    assert list(await system_resolver("exemple.fr")) == ["::1", "127.0.0.1"]
    assert questions == [("exemple.fr", 443)]
