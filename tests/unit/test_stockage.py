"""Le client de lecture de Supabase Storage (0.4ter F10b), contre un faux transport : aucun réseau."""

from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from _commun import reglages
from pydantic import SecretStr

from popote_api.infra.stockage import (
    TAILLE_D_UN_MORCEAU,
    LectureInterrompue,
    ObjetIntrouvable,
    Stockage,
    StockageIndisponible,
    cree_stockage,
)

URL = "https://projet.supabase.co"
CLE = "sb_secret_" + "k" * 30
SEAU = "photos-des-plats"
NOM = "11111111-2222-3333-4444-555555555555/plat du jour.jpg"

Reponse = Callable[[httpx.Request], httpx.Response]


def client(reponse: Reponse) -> tuple[Stockage, list[httpx.Request]]:
    vues: list[httpx.Request] = []

    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        vues.append(requete)
        return reponse(requete)

    config = reglages("local", supabase_url=URL, supabase_secret_key=CLE)
    return cree_stockage(config, transport=httpx.MockTransport(gestionnaire)), vues


async def tout_lire(morceaux: AsyncIterator[bytes]) -> list[bytes]:
    return [morceau async for morceau in morceaux]


class CorpsObserve(httpx.AsyncByteStream):
    """Un corps qui dit s'il a été fermé, et qui peut casser après son premier morceau."""

    def __init__(self, morceaux: list[bytes], casse_apres: int | None = None) -> None:
        self.morceaux = morceaux
        self.casse_apres = casse_apres
        self.ferme = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for rang, morceau in enumerate(self.morceaux):
            if rang == self.casse_apres:
                raise httpx.ReadError("connexion coupée")
            yield morceau

    async def aclose(self) -> None:
        self.ferme = True


async def test_lit_l_objet_par_morceaux_de_64_kio_au_plus_avec_la_cle_seule() -> None:
    contenu = bytes(range(256)) * 600  # 150 Kio
    stockage, vues = client(lambda _: httpx.Response(200, content=contenu))

    flux = await stockage.ouvre(SEAU, NOM)
    morceaux = await tout_lire(flux.morceaux)

    assert b"".join(morceaux) == contenu
    assert max(len(m) for m in morceaux) == TAILLE_D_UN_MORCEAU == 64 * 1024
    assert flux.taille == len(contenu)
    (requete,) = vues
    assert requete.method == "GET"
    assert str(requete.url) == (
        f"{URL}/storage/v1/object/authenticated/photos-des-plats/"
        "11111111-2222-3333-4444-555555555555/plat%20du%20jour.jpg"
    )
    assert requete.headers["apikey"] == CLE
    assert "authorization" not in requete.headers
    assert requete.headers["accept-encoding"] == "identity"


async def test_la_connexion_se_ferme_une_fois_l_objet_lu() -> None:
    corps = CorpsObserve([b"a" * 10, b"b" * 10])
    stockage, _ = client(lambda _: httpx.Response(200, stream=corps))

    flux = await stockage.ouvre(SEAU, NOM)
    assert not corps.ferme
    assert b"".join(await tout_lire(flux.morceaux)) == b"a" * 10 + b"b" * 10
    assert corps.ferme
    assert flux.taille is None  # sans `Content-Length`, la taille n'est pas inventée


async def test_un_flux_abandonne_avant_le_premier_octet_libere_sa_connexion() -> None:
    corps = CorpsObserve([b"a" * 10])
    stockage, _ = client(lambda _: httpx.Response(200, stream=corps))

    flux = await stockage.ouvre(SEAU, NOM)
    await flux.ferme()
    await flux.ferme()
    assert corps.ferme


async def test_une_coupure_en_cours_de_lecture_casse_le_flux_au_lieu_de_le_finir() -> None:
    corps = CorpsObserve([b"a" * 10, b"b" * 10], casse_apres=1)
    stockage, _ = client(lambda _: httpx.Response(200, stream=corps))

    flux = await stockage.ouvre(SEAU, NOM)
    with pytest.raises(LectureInterrompue) as erreur:
        await tout_lire(flux.morceaux)
    assert erreur.value.__cause__ is None and erreur.value.__suppress_context__
    assert corps.ferme


async def test_un_objet_absent_du_stockage_est_introuvable() -> None:
    stockage, _ = client(lambda _: httpx.Response(404, json={"error": "not_found"}))
    with pytest.raises(ObjetIntrouvable):
        await stockage.ouvre(SEAU, NOM)


@pytest.mark.parametrize(
    "reponse",
    [
        httpx.Response(400, json={"statusCode": "400"}),
        httpx.Response(500),
        httpx.Response(302, headers={"Location": "https://ailleurs.example/x"}),
        httpx.Response(200, content=b"x", headers={"Content-Encoding": "gzip"}),
    ],
    ids=["400", "500", "redirection", "compresse"],
)
async def test_toute_autre_reponse_rend_le_stockage_indisponible(reponse: httpx.Response) -> None:
    stockage, vues = client(lambda _: reponse)
    with pytest.raises(StockageIndisponible) as erreur:
        await stockage.ouvre(SEAU, NOM)
    assert CLE not in str(erreur.value)
    assert len(vues) == 1  # une redirection n'est pas suivie : la clé ne part pas ailleurs


async def test_un_stockage_injoignable_est_indisponible_sans_recopier_l_adresse() -> None:
    def coupe(requete: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refusée", request=requete)

    stockage, _ = client(coupe)
    with pytest.raises(StockageIndisponible) as erreur:
        await stockage.ouvre(SEAU, NOM)
    assert NOM not in str(erreur.value)


@pytest.mark.parametrize(
    "nom", ["../autre/x.jpg", "a/./x.jpg", "a//x.jpg", "/a/x.jpg", "a/x.jpg/", "a/..", ""]
)
async def test_un_nom_qui_sortirait_de_son_seau_ne_part_jamais(nom: str) -> None:
    stockage, vues = client(lambda _: httpx.Response(200, content=b"x"))
    with pytest.raises(ObjetIntrouvable):
        await stockage.ouvre(SEAU, nom)
    assert vues == []


async def test_un_seau_est_encode_comme_un_seul_segment() -> None:
    stockage, vues = client(lambda _: httpx.Response(200, content=b"x"))
    await tout_lire((await stockage.ouvre("seau/../autre", "a/x.jpg")).morceaux)
    assert vues[0].url.raw_path == b"/storage/v1/object/authenticated/seau%2F..%2Fautre/a/x.jpg"


async def test_non_configure_il_ne_part_rien() -> None:
    stockage = cree_stockage(reglages("local"))
    assert not stockage.configure
    with pytest.raises(StockageIndisponible):
        await stockage.ouvre(SEAU, NOM)


def test_une_cle_qui_ne_tient_pas_dans_un_en_tete_est_refusee_sans_etre_recopiee() -> None:
    with pytest.raises(ValueError) as erreur:
        Stockage(URL, SecretStr("sb_secret_avec espace"))
    assert "avec espace" not in str(erreur.value)
