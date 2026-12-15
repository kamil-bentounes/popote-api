"""`Base` sans serveur : ce qui dépend seulement de la configuration."""

import base64
import importlib
import logging
import time
from uuid import uuid4

import httpx
import pytest
from _commun import CLES_DES_MODELES, DSN, reglages
from psycopg_pool import PoolClosed

from popote_api.infra.db import FILTRE_DU_POOL, Base, BaseIndisponibleError, ServiceIndisponibleError
from popote_api.main import build_routes, create_app

CLE_DE_SYNCHRO = base64.b64encode(bytes(32)).decode()


async def test_sans_pool_api_la_personne_n_a_pas_de_base() -> None:
    with pytest.raises(BaseIndisponibleError):
        async with Base(None, None).personne(uuid4()):
            pass


async def test_sans_pool_interne_le_service_n_a_pas_de_base() -> None:
    with pytest.raises(ServiceIndisponibleError):
        async with Base(None, None).service():
            pass


def test_sans_pool_api_les_points_de_controle_n_ont_pas_de_base() -> None:
    with pytest.raises(BaseIndisponibleError):
        Base(None, None).graphe()


async def test_le_pool_des_points_de_controle_s_ouvre_et_se_ferme_avec_la_base() -> None:
    base = Base.depuis_dsn(DSN, None)
    await base.ouvre()
    assert not base.graphe().closed
    await base.ferme()
    assert base.graphe().closed


async def test_ouvrir_et_fermer_sans_pool_ne_fait_rien() -> None:
    base = Base(None, None)
    await base.ouvre()
    await base.ferme()


async def test_le_demarrage_n_attend_pas_de_connexion_et_l_arret_ferme_les_pools() -> None:
    # Adresse injoignable : si le démarrage attendait une connexion, il échouerait ou tarderait.
    app = create_app(reglages("essai", database_url_internal=DSN, internal_secret="i" * 32))
    build_routes(app)  # la mesure ne vise que l'attente d'une connexion
    debut = time.monotonic()
    async with app.router.lifespan_context(app):
        assert time.monotonic() - debut < 1
    with pytest.raises(PoolClosed):
        async with app.state.base.personne(uuid4()):
            pass


async def test_sans_adresse_interne_le_demarrage_avertit_et_la_base_de_service_manque(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(reglages("essai"))
    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass
    assert "POPOTE_DATABASE_URL_INTERNAL" in caplog.text
    assert app.state.base.service_configure is False


async def test_avec_l_adresse_interne_le_demarrage_n_avertit_pas(caplog: pytest.LogCaptureFixture) -> None:
    app = create_app(
        reglages(
            "essai",
            database_url_internal=DSN,
            internal_secret="i" * 32,
            supabase_url="https://p.supabase.co",
            supabase_secret_key="sb_secret_" + "k" * 30,
            public_base_url="https://essai.notre-popote.fr",
            ai=CLES_DES_MODELES,
            sync_token_key=CLE_DE_SYNCHRO,
        )
    )
    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass
    assert caplog.messages == []
    assert app.state.base.service_configure is True


async def test_readyz_sans_base_configuree_rend_503() -> None:
    app = create_app(reglages("local"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        reponse = await client.get("/api/readyz")
    assert reponse.status_code == 503


@pytest.mark.parametrize(
    "module",
    [
        "psycopg.connection_async",
        "psycopg.generators",
        "psycopg.transaction",
        "psycopg.waiting",
        "psycopg_pool.pool_async",
        "psycopg_pool.sched_async",
    ],
)
def test_le_journal_de_chaque_module_de_psycopg_est_filtre(module: str) -> None:
    Base(None, None)
    assert FILTRE_DU_POOL in importlib.import_module(module).logger.filters


@pytest.mark.parametrize(
    ("modele", "arguments"),
    [
        ("discarding expired connection %s", ("<psycopg.AsyncConnection (host=db.interne port=5432)>",)),
        ("error connecting in %r: %s", ("pool-1", "connection to server at db.interne failed")),
        ("error ignored in rollback on %s", ("<psycopg.AsyncConnection [INTRANS] (host=db.interne)>",)),
    ],
)
def test_le_filtre_ne_garde_que_le_modele_du_message(modele: str, arguments: tuple[str, ...]) -> None:
    enregistrement = logging.LogRecord("psycopg.pool", logging.WARNING, "x", 1, modele, arguments, None)
    FILTRE_DU_POOL.filter(enregistrement)
    assert "db.interne" not in enregistrement.getMessage()
    assert enregistrement.getMessage().startswith(modele.partition("%")[0].rstrip(" :"))


async def test_sans_pool_api_la_connexion_n_a_pas_de_base() -> None:
    with pytest.raises(BaseIndisponibleError):
        async with Base(None, None).connexion():
            pass


async def test_sans_poivre_hors_local_le_demarrage_avertit_sans_le_poivre(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(reglages("essai", database_url_internal=DSN, identity_pepper=None))
    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass
    assert "POPOTE_IDENTITY_PEPPER" in caplog.text
    assert app.state.empreintes.disponible is False


async def test_avec_le_poivre_le_demarrage_n_avertit_pas_et_ne_le_journalise_pas(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(
        reglages(
            "essai",
            database_url_internal=DSN,
            internal_secret="i" * 32,
            supabase_url="https://p.supabase.co",
            supabase_secret_key="sb_secret_" + "k" * 30,
            public_base_url="https://essai.notre-popote.fr",
            ai=CLES_DES_MODELES,
            sync_token_key=CLE_DE_SYNCHRO,
        )
    )
    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass
    assert caplog.messages == []
    assert app.state.empreintes.disponible is True


async def test_hors_local_sans_adresse_publique_le_demarrage_le_dit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(reglages("essai"))
    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass
    assert "POPOTE_PUBLIC_BASE_URL absente" in caplog.text


async def test_en_local_le_mail_absent_n_avertit_pas(caplog: pytest.LogCaptureFixture) -> None:
    app = create_app(reglages("local"))
    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass
    assert "MAIL_PROVIDER" not in caplog.text


@pytest.mark.parametrize("env", ["essai", "prod"])
async def test_hors_local_sans_poivre_le_conteneur_demarre_et_les_cles_manquent(env: str) -> None:
    """Le poivre manque encore sur l'essai : le démarrage ne le refuse pas, la route répond 503."""
    app = create_app(reglages(env, identity_pepper=None))
    async with app.router.lifespan_context(app):
        pass
    assert app.state.empreintes.disponible is False
