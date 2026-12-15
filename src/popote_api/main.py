"""La fabrique de l'application. Lancement : `uvicorn --factory popote_api.main:create_app`."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Depends, FastAPI
from pydantic import SecretStr

from popote_api import contrat, erreurs_base, errors, journal, limites, relais, suivi
from popote_api.api import (
    budget_banque_retour,
    cles_publiques,
    codes,
    connexion,
    health,
    internes,
    internes_budget,
    internes_demonstration,
    internes_push,
    invitations_publiques,
    v1,
)
from popote_api.api.images import SiteImages
from popote_api.config import Env, Settings
from popote_api.domain.news import NEWS_FILE, latest_news
from popote_api.ia import maillons
from popote_api.ia.assistant import build_assistant
from popote_api.ia.graphes.classe_operations import ModelLabelClassifier
from popote_api.ia.graphes.filtres_du_menu import PhraseFilterReader
from popote_api.ia.graphes.lire_une_photo import PhotoReader
from popote_api.ia.graphes.ranger_une_phrase import PhraseReader
from popote_api.ia.graphes.remplacer_un_aliment import FoodReplacer
from popote_api.ia.llm_config import load_llm_config
from popote_api.ia.outils.ecrans import load_catalogue
from popote_api.ia.routeur import DatabaseStore, Router
from popote_api.ia.telemetrie import cut_telemetry
from popote_api.identifiant import Identifiant
from popote_api.infra.auth_admin import cree_auth_admin
from popote_api.infra.banque_fabrique import construit_la_banque
from popote_api.infra.banque_liste import ListeDesBanques
from popote_api.infra.db import Base, SondeBase
from popote_api.infra.link_reading import read_page
from popote_api.infra.mails import cree_envoi_mail
from popote_api.infra.plan_worker import PlanWorker
from popote_api.infra.storage import create_storage
from popote_api.push.envoi import nouveau_client
from popote_api.routes_publiques import ROUTES_PUBLIQUES
from popote_api.security import retour_banque
from popote_api.security.debit import Debit, LimiteParAdresse
from popote_api.security.empreintes import Empreintes
from popote_api.security.origine import garde_origine
from popote_api.security.session import session_ouverte
from popote_api.trace import Trace

avertissements = logging.getLogger(__name__)

__all__ = ["ROUTES_PUBLIQUES", "create_app"]


def _secret(valeur: SecretStr | None) -> str | None:
    return valeur.get_secret_value() if valeur else None


def create_app(settings: Settings | None = None, *, horloge: Callable[[], float] = time.monotonic) -> FastAPI:
    # POPOTE_ENV et les autres réglages viennent de l'environnement du processus.
    settings = settings or Settings()  # type: ignore[call-arg]
    cut_telemetry()
    # Avant tout le reste : une configuration des modèles refusée empêche de démarrer.
    llm_config = load_llm_config()
    if settings.json_logs:
        journal.configure()
    else:
        journal.tait_les_journaux_bavards()
    suivi.configure(settings)
    base = Base.depuis_dsn(
        _secret(settings.database_url),
        _secret(settings.database_url_internal),
        emetteur=settings.emetteur_des_jetons,
    )

    empreintes = Empreintes.depuis(settings)
    auth_admin = cree_auth_admin(settings)
    mails = cree_envoi_mail(settings)
    plan_worker = PlanWorker(base)
    client_push = nouveau_client()
    catalogue = load_catalogue()
    assistant = build_assistant(settings.ai, llm_config, catalogue)

    @asynccontextmanager
    async def cycle_de_vie(application: FastAPI) -> AsyncIterator[None]:
        build_routes(application)
        if not empreintes.disponible:
            avertissements.warning(
                "POPOTE_IDENTITY_PEPPER absent : le journal de sécurité s'écrit sans clés de compte ni d'IP, "
                "et les limites par clé refusent plutôt que de compter sans clé."
            )
        if not base.service_configure:
            avertissements.warning(
                "POPOTE_DATABASE_URL_INTERNAL absente : le contexte service est indisponible (503)."
            )
        if not auth_admin.configure:
            avertissements.warning(
                "POPOTE_SUPABASE_URL ou POPOTE_SUPABASE_SECRET_KEY absente : l'administration d'Auth, les "
                "images des recettes et la lecture des photos de l'export sont indisponibles (503)."
            )
        if settings.public_base_url is None and settings.relais_exige:
            avertissements.warning(
                "POPOTE_PUBLIC_BASE_URL absente : les liens des mails ne peuvent pas être écrits."
            )
        if (
            settings.public_base_url is not None
            and settings.relais_exige
            and str(settings.public_base_url).rstrip("/") not in settings.origines
        ):
            avertissements.warning(
                "POPOTE_PUBLIC_BASE_URL n'est pas l'une des origines du front de l'environnement : "
                "les liens d'invitation seront refusés à l'envoi."
            )
        if not settings.sync_token_keys:
            avertissements.warning(
                "POPOTE_SYNC_TOKEN_KEY absente : la cuisine ne signe aucun jeton de synchro, et tout geste "
                "hors ligne est refusé (422)."
            )
        if not settings.secrets_internes:
            avertissements.warning(
                "POPOTE_INTERNAL_SECRET absente : toute route /internal/* répond 404 (fermée par défaut)."
            )
        if not settings.ai.assistant_available:
            avertissements.warning("Assistant indisponible : aucune clé de modèle.")
        elif settings.ai.absent_tiers:
            avertissements.warning(
                "Clé de modèle absente, palier écarté : %s.", ", ".join(settings.ai.absent_tiers)
            )
        publication = None
        try:
            await base.ouvre()  # sans attendre de connexion : le démarrage ne dépend pas de la base
            if assistant is not None and settings.database_url is not None:
                # Les limites des maillons ne se comptent en base qu'une fois le miroir publié.
                publication = asyncio.create_task(maillons.publish_at_startup(base, llm_config))
            yield
        finally:
            if publication is not None:
                publication.cancel()
                await asyncio.wait([publication])
            if assistant is not None:
                await assistant.aclose()
            await retour_banque.laisse_finir_les_echanges()
            await plan_worker.close()
            await client_push.aclose()
            await base.ferme()
            suivi.flush()

    # Le contrat n'est publié ni en prod, ni sous une forme interactive. Pas de redirection de
    # barre finale : `/api/x/` n'est pas `/api/x`, et une redirection révélerait la route.
    app = FastAPI(
        lifespan=cycle_de_vie,
        title="Popote",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None if settings.env is Env.prod else "/api/openapi.json",
        redirect_slashes=False,
        # Fermé par défaut : toute route d'écriture, présente ou future, passe par la garde d'origine.
        dependencies=[Depends(garde_origine)],
    )
    app.state.settings = settings
    app.state.llm_config = llm_config
    app.state.catalogue = catalogue
    app.state.assistant = assistant  # `None` sans clé de modèle ; les tests y posent un modèle simulé
    app.state.base = base
    app.state.empreintes = empreintes
    app.state.debit = Debit(horloge)
    app.state.horloge_debit = horloge  # la même que le débit : les tests l'avancent à la main
    app.state.derniers_avertissements_internes = {}
    app.state.horloge = lambda: datetime.now(
        UTC
    )  # l'instant des échéances de `reauth_at` ; les tests la remplacent
    app.state.horloge_unix = time.time  # l'instant de la signature interne ; les tests la remplacent
    app.state.sonde = SondeBase(base.repond if settings.database_url else None)
    app.state.auth_admin = auth_admin
    app.state.storage = create_storage(settings)  # l'image d'une recette, une photo de l'export
    app.state.mails = mails
    app.state.plan_worker = plan_worker
    # Sans clé de modèle, une phrase du menu est refusée en `503` et les filtres choisis passent ; « Ranger »
    # en une phrase ou en photos rend `503 lecture_indisponible`. Les tests y posent un lecteur simulé.
    # Les lecteurs partagent les clients de l'assistant, qui les ferme à l'arrêt.
    router = Router(llm_config, assistant.clients, DatabaseStore(base)) if assistant is not None else None
    app.state.menu_filter_reader = PhraseFilterReader(router) if router is not None else None
    app.state.stock_recap_reader = PhraseReader(router) if router is not None else None
    app.state.stock_photo_reader = PhotoReader(router) if router is not None else None
    # Sans clé de modèle, « Remplacer » ne propose que les voisins de la table : hors table, `503`.
    app.state.food_replacer = FoodReplacer(router) if router is not None else None
    # Sans clé de modèle, seule une page qui publie sa recette se lit. Les tests y posent des faux.
    app.state.recipe_reader = None if assistant is None else assistant.recipe_reader(base)
    app.state.recipe_inventor = None if assistant is None else assistant.recipe_inventor(base)
    app.state.recipe_fixer = None if assistant is None else assistant.recipe_fixer(base)
    app.state.page_reader = read_page
    # Sans hôte admis, l'image d'un site ne se lit pas : la carte se montre sans photo.
    app.state.site_images = SiteImages(settings.hotes_des_images_admis)
    app.state.banque_configuree = construit_la_banque(settings)  # les tests y posent une banque en mémoire
    app.state.liste_des_banques = ListeDesBanques()
    # Sans clé de modèle, rien ne part au modèle ; avec, rien non plus tant que `budget_classement_par_modele`
    # est fermé.
    app.state.classeur_des_libelles = ModelLabelClassifier(router) if router is not None else None
    app.state.news = latest_news(NEWS_FILE)  # un fichier invalide arrête le démarrage
    app.state.client_push = client_push  # les tests le remplacent par un faux service de push
    app.state.passe_push = asyncio.Lock()

    # Le dernier middleware ajouté est le plus extérieur. De l'extérieur vers l'intérieur : `Identifiant`,
    # `Trace`, `Acces`, `Garde`, `LimiteParAdresse` (un refus de débit ne lit pas le corps), puis les
    # limites de `limites.py` : `SansCache`, `Delai` (qui enveloppe aussi la lecture du corps), `TypeJson`,
    # `TailleMax`. Le refus de la garde porte donc son identifiant et
    # sa trace, et sa ligne d'accès aussi ; un appelant sans le secret du relais est renvoyé avant que son
    # corps soit lu. Le gestionnaire des 500 s'exécute encore au-dessus de tous : il lit les identifiants
    # dans l'état de la requête, pas dans les `ContextVar` (voir `errors._inattendue`).
    app.add_middleware(limites.TailleMax)
    app.add_middleware(limites.TypeJson)
    app.add_middleware(limites.Delai, secondes=limites.DELAI_SECONDES)
    app.add_middleware(limites.SansCache)
    app.add_middleware(LimiteParAdresse)
    app.add_middleware(relais.Garde, settings=settings)
    app.add_middleware(journal.Acces)
    app.add_middleware(Trace)
    app.add_middleware(Identifiant)

    app.include_router(health.router)
    app.include_router(internes.router)
    app.include_router(internes_push.router)
    app.include_router(internes_budget.router)
    # Le faux déclencheur des notifications du Budget n'existe que sur l'essai et en local (C14).
    if settings.env is not Env.prod:
        app.include_router(internes_demonstration.router)
    app.include_router(codes.router)
    app.include_router(cles_publiques.router)
    app.include_router(connexion.router)
    app.include_router(invitations_publiques.router)
    app.include_router(budget_banque_retour.router)
    app.include_router(v1.cree_routeur(), prefix=v1.PREFIXE)
    errors.installe(app, session_ouverte)
    erreurs_base.installe(app)
    contrat.installe(app)
    return app


def build_routes(app: FastAPI) -> None:
    """Fait bâtir à FastAPI, avant la première requête, les routes de ses routeurs inclus.

    Il les bâtit au premier passage d'une requête dans chaque routeur : plus d'une seconde de calcul sur un
    poste, quatre fois plus au quota de 280 mvCPU de l'essai, la boucle bloquée pendant ce temps. Un chemin
    qu'aucune route ne prend les parcourt tous. Uvicorn n'ouvre son port qu'une fois le démarrage du cycle
    de vie fini : l'instance paie ce calcul avant de recevoir une requête.
    """
    scope = {"type": "http", "method": "GET", "path": "/\x00", "root_path": "", "headers": []}
    for route in app.router.routes:
        route.matches(scope)
