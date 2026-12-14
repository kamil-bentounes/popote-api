"""Le client de lecture de Supabase Storage : un objet, en flux, pour l'export des photos (0.4ter F10b).

Avec le client d'administration d'Auth et `infra/storage.py` (l'image d'une recette, entière et bornée), c'est
l'un des trois modules qui lisent la clé secrète du projet (spec § 5.1).
Elle va dans `apikey` seul, comme pour Auth, et ouvre l'objet quel que soit son seau : la route qui s'en sert
a déjà vérifié en base, dans le contexte de la personne, que l'objet est à elle (`public.mon_export_photo`).

Garde-fous : délais finis, aucune redirection suivie (la clé ne part pas vers un `Location`), aucun mandataire
du poste (`trust_env=False`), aucune compression (les octets sortent tels que le stockage les garde), et un
nom d'objet qui sortirait de son seau (`..`, `.`, segment vide) ne part jamais. Le fichier n'est jamais tout
en mémoire : il passe par morceaux de 64 Kio au plus.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Final
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from popote_api.config import Settings, est_valeur_d_en_tete

journal = logging.getLogger(__name__)

TAILLE_D_UN_MORCEAU: Final = 64 * 1024
DELAI_CONNEXION_S: Final = 3.0
DELAI_LECTURE_S: Final = 10.0
# Jusqu'aux en-têtes de la réponse : bien en deçà des 25 s de la requête, qui couvrent aussi le flux.
DELAI_D_OUVERTURE_S: Final = 12.0
CHEMIN_DES_OBJETS: Final = "/storage/v1/object/authenticated"
SEGMENTS_INTERDITS: Final = frozenset({"", ".", ".."})


class StockageError(Exception):
    """Base des erreurs du stockage. Le texte n'en contient ni la clé ni le nom de l'objet."""


class ObjetIntrouvable(StockageError):
    """Le stockage n'a pas cet objet, ou son nom ne désigne pas un objet de son seau."""


class StockageIndisponible(StockageError):
    """Le stockage n'a pas rendu l'objet : non configuré, injoignable, trop lent ou réponse imprévue."""


class LectureInterrompue(StockageError):
    """Le flux s'est coupé après les en-têtes : la réponse est déjà partie, elle ne peut que s'interrompre."""


@dataclass(frozen=True, slots=True)
class Flux:
    """Un objet ouvert : sa taille si le stockage la donne, ses morceaux, et de quoi tout fermer.

    `ferme` se rappelle sans risque ; il libère la connexion même si les morceaux n'ont jamais été lus
    (le client est parti avant le premier octet).
    """

    taille: int | None
    morceaux: AsyncGenerator[bytes]
    _pile: AsyncExitStack

    async def ferme(self) -> None:
        await self.morceaux.aclose()
        await self._pile.aclose()


class Stockage:
    """Lit un objet du stockage. Sans état partagé : un client HTTP par objet, fermé avec son flux.

    Non configuré (`url` ou `cle` à `None`), chaque lecture lève `StockageIndisponible` sans rien envoyer.
    """

    def __init__(
        self,
        url: str | None,
        cle: SecretStr | None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if cle is not None and not est_valeur_d_en_tete(cle.get_secret_value()):
            # Sinon h11 recopierait la clé dans son message d'erreur, et ce message finirait au journal.
            raise ValueError("Clé du stockage non transmissible dans un en-tête.")
        self._url = url
        self._cle = cle
        self._transport = transport

    @property
    def configure(self) -> bool:
        return self._url is not None and self._cle is not None

    async def ouvre(self, seau: str, nom: str) -> Flux:
        """Ouvre l'objet `nom` du seau `seau`. Lève `ObjetIntrouvable` ou `StockageIndisponible`."""
        if self._url is None or self._cle is None:
            raise StockageIndisponible("Le stockage n'est pas configuré.")
        adresse = self._url + _chemin_de_l_objet(seau, nom)
        en_tetes = {"apikey": self._cle.get_secret_value(), "Accept-Encoding": "identity"}
        delais = httpx.Timeout(DELAI_LECTURE_S, connect=DELAI_CONNEXION_S, pool=DELAI_CONNEXION_S)
        async with AsyncExitStack() as pile:
            try:
                async with asyncio.timeout(DELAI_D_OUVERTURE_S):
                    client = await pile.enter_async_context(
                        httpx.AsyncClient(
                            timeout=delais, transport=self._transport, follow_redirects=False, trust_env=False
                        )
                    )
                    reponse = await pile.enter_async_context(client.stream("GET", adresse, headers=en_tetes))
            except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as erreur:
                raise StockageIndisponible("Le stockage est injoignable ou trop lent.") from erreur
            if reponse.status_code == 404:
                raise ObjetIntrouvable("Le stockage n'a pas cet objet.")
            if reponse.status_code != 200:
                raise StockageIndisponible(f"Le stockage a répondu HTTP {reponse.status_code}.")
            if reponse.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise StockageIndisponible("Le stockage a compressé l'objet sans qu'on le demande.")
            # À partir d'ici, c'est le flux qui ferme la connexion.
            a_fermer = pile.pop_all()
            return Flux(_taille(reponse), _morceaux(reponse, a_fermer), a_fermer)


async def _morceaux(reponse: httpx.Response, pile: AsyncExitStack) -> AsyncGenerator[bytes]:
    async with pile:
        try:
            async for morceau in reponse.aiter_bytes(TAILLE_D_UN_MORCEAU):
                yield morceau
        except httpx.HTTPError as erreur:
            journal.warning("Lecture d'un objet du stockage interrompue : %s", type(erreur).__name__)
            raise LectureInterrompue("Le flux du stockage s'est coupé.") from None


def _taille(reponse: httpx.Response) -> int | None:
    valeur = reponse.headers.get("Content-Length", "")
    return int(valeur) if valeur.isascii() and valeur.isdigit() else None


def _chemin_de_l_objet(seau: str, nom: str) -> str:
    """Le chemin d'un objet : le seau en un seul segment, le nom segment par segment, chacun encodé."""
    segments = nom.split("/")
    if not seau or any(segment in SEGMENTS_INTERDITS for segment in segments):
        raise ObjetIntrouvable("Ce nom ne désigne pas un objet de son seau.")
    return "/".join([CHEMIN_DES_OBJETS, quote(seau, safe=""), *(quote(s, safe="") for s in segments)])


def cree_stockage(settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> Stockage:
    """Le client de l'application. Non configuré (adresse ou clé absente) : 503 à chaque lecture."""
    if settings.supabase_url is None or settings.supabase_secret_key is None:
        return Stockage(None, None, transport=transport)
    # `AnyHttpUrl` écrit l'adresse avec une barre finale ; le chemin des objets commence par la sienne.
    return Stockage(str(settings.supabase_url).rstrip("/"), settings.supabase_secret_key, transport=transport)
