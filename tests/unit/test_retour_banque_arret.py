"""L'arrêt de l'API attend les retours de la banque en cours : une session obtenue n'est pas perdue."""

import asyncio
import logging

import pytest
from _commun import reglages

from popote_api.main import create_app
from popote_api.security import retour_banque


async def _echange_en_cours(duree_s: float) -> asyncio.Task[retour_banque.Issue | None]:
    async def echange() -> None:
        await asyncio.sleep(duree_s)

    tache = asyncio.create_task(echange())
    retour_banque.ECHANGES_EN_COURS.add(tache)
    tache.add_done_callback(retour_banque.ECHANGES_EN_COURS.discard)
    return tache


async def test_l_arret_laisse_finir_les_echanges_en_cours() -> None:
    app = create_app(reglages("local"))
    async with app.router.lifespan_context(app):
        tache = await _echange_en_cours(0.05)
    assert tache.done() and not tache.cancelled()


async def test_l_arret_n_attend_pas_au_dela_de_son_delai(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(retour_banque, "ATTENTE_A_L_ARRET_S", 0.01)
    app = create_app(reglages("local"))
    with caplog.at_level(logging.WARNING, logger=retour_banque.__name__):
        async with app.router.lifespan_context(app):
            tache = await _echange_en_cours(60)
    assert not tache.done()
    assert "Retours de la banque inachevés à l'arrêt : 1." in caplog.text
    tache.cancel()
