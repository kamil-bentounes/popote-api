"""La liste des banques gardée en mémoire : un seul appel à la fois, 24 heures, jamais un échec gardé."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from popote_api.infra.banque import BanqueDeLaListe, BanqueIndisponible
from popote_api.infra.banque_liste import DUREE, ListeDesBanques

MAINTENANT = datetime(2026, 11, 20, 8, tzinfo=UTC)
UNE = (BanqueDeLaListe("Banque d'exemple", "FR", None, 15_552_000, ()),)


class BanqueQuiCompte:
    """Ne fait que la liste ; `porte` retient la réponse tant qu'on ne l'ouvre pas."""

    def __init__(self) -> None:
        self.appels: list[str] = []
        self.porte = asyncio.Event()
        self.porte.set()
        self.echoue = False

    async def banques(self, country: str) -> tuple[BanqueDeLaListe, ...]:
        self.appels.append(country)
        await self.porte.wait()
        if self.echoue:
            raise BanqueIndisponible("en panne")
        return UNE


async def test_des_demandes_simultanees_ne_font_qu_un_appel() -> None:
    banque, liste = BanqueQuiCompte(), ListeDesBanques()
    banque.porte.clear()
    demandes = [asyncio.create_task(liste.lit(banque, MAINTENANT)) for _ in range(5)]  # type: ignore[arg-type]
    await asyncio.sleep(0)
    banque.porte.set()
    assert await asyncio.gather(*demandes) == [UNE] * 5
    assert banque.appels == ["FR"]


async def test_la_liste_sert_24_heures_puis_se_relit() -> None:
    banque, liste = BanqueQuiCompte(), ListeDesBanques()
    await liste.lit(banque, MAINTENANT)  # type: ignore[arg-type]
    await liste.lit(banque, MAINTENANT + DUREE - timedelta(seconds=1))  # type: ignore[arg-type]
    assert len(banque.appels) == 1
    await liste.lit(banque, MAINTENANT + DUREE)  # type: ignore[arg-type]
    assert len(banque.appels) == 2


async def test_un_echec_atteint_chaque_demande_en_attente_et_n_est_pas_garde() -> None:
    banque, liste = BanqueQuiCompte(), ListeDesBanques()
    banque.porte.clear()
    banque.echoue = True
    demandes = [asyncio.create_task(liste.lit(banque, MAINTENANT)) for _ in range(3)]  # type: ignore[arg-type]
    await asyncio.sleep(0)
    banque.porte.set()
    resultats = await asyncio.gather(*demandes, return_exceptions=True)
    assert all(isinstance(resultat, BanqueIndisponible) for resultat in resultats)
    assert len(banque.appels) == 1
    banque.echoue = False
    assert await liste.lit(banque, MAINTENANT) == UNE  # type: ignore[arg-type]
    assert len(banque.appels) == 2


async def test_une_demande_annulee_n_annule_pas_l_appel_des_autres() -> None:
    banque, liste = BanqueQuiCompte(), ListeDesBanques()
    banque.porte.clear()
    premiere = asyncio.create_task(liste.lit(banque, MAINTENANT))  # type: ignore[arg-type]
    seconde = asyncio.create_task(liste.lit(banque, MAINTENANT))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    premiere.cancel()
    banque.porte.set()
    assert await seconde == UNE
    with pytest.raises(asyncio.CancelledError):
        await premiere
    assert len(banque.appels) == 1
