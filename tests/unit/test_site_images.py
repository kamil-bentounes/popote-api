"""La lecture de l'image d'un site pour le relais (R13b) : une adresse refusée n'est pas relue de sitôt."""

from popote_api.api.images import MAX_REFUSALS_REMEMBERED, REFUSAL_MEMORY_S, SiteImages
from popote_api.infra.link_reading import LinkRefused, Reason, SiteImage

HOSTS = frozenset({"images.exemple.test"})
IMAGE = SiteImage(b"\xff\xd8\xff-quiche", "image/jpeg")


class Site:
    def __init__(self, refused: set[str] | None = None) -> None:
        self.refused = refused or set()
        self.calls: list[tuple[str, frozenset[str]]] = []

    async def read(self, url: str, hosts: frozenset[str]) -> SiteImage:
        self.calls.append((url, hosts))
        if url in self.refused:
            raise LinkRefused(Reason.STATUS)
        return IMAGE


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_an_image_is_read_on_the_allowed_hosts_only() -> None:
    site = Site()

    image = await SiteImages(HOSTS, site.read).read("https://images.exemple.test/quiche.jpg")

    assert image == IMAGE
    assert site.calls == [("https://images.exemple.test/quiche.jpg", HOSTS)]


async def test_a_refused_address_is_not_read_again_before_its_time() -> None:
    url = "https://images.exemple.test/absente.jpg"
    site, clock = Site(refused={url}), Clock()
    images = SiteImages(HOSTS, site.read, clock)

    first = await images.read(url)
    clock.now += REFUSAL_MEMORY_S - 1
    within = await images.read(url)
    clock.now += 1
    after = await images.read(url)

    assert (first, within, after) == (None, None, None)
    assert [called for called, _ in site.calls] == [url, url]


async def test_a_refusal_does_not_stop_the_other_addresses() -> None:
    refused = "https://images.exemple.test/absente.jpg"
    site = Site(refused={refused})
    images = SiteImages(HOSTS, site.read)

    await images.read(refused)

    assert await images.read("https://images.exemple.test/quiche.jpg") == IMAGE


async def test_the_memory_of_refusals_is_bounded_and_forgets_the_oldest_first() -> None:
    urls = [f"https://images.exemple.test/{number}.jpg" for number in range(MAX_REFUSALS_REMEMBERED + 1)]
    site = Site(refused=set(urls))
    images = SiteImages(HOSTS, site.read)
    for url in urls:
        await images.read(url)
    site.calls.clear()

    await images.read(urls[0])
    await images.read(urls[-1])

    assert [called for called, _ in site.calls] == [urls[0]]
