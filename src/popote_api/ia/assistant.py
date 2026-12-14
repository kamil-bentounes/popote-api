"""L'assistant d'une instance : les clients des fournisseurs dont la clé existe, et le graphe du fil qu'un
tour assemble autour de la base et de la mémoire de sa requête."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, Final, Protocol, runtime_checkable

from popote_api.ia import mode_reduit
from popote_api.ia.adaptateurs.base import ModelClient
from popote_api.ia.adaptateurs.cloudflare import cloudflare_client
from popote_api.ia.adaptateurs.gemini import gemini_clients
from popote_api.ia.adaptateurs.groq import groq_client
from popote_api.ia.blocs import DatabaseBlocks
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.contexte import read_household_context
from popote_api.ia.graphes.aider import build_help_branch
from popote_api.ia.graphes.corriger_une_recette import RecipeFixer
from popote_api.ia.graphes.declarer_charges import DatabaseDrafts, build_charges_branch
from popote_api.ia.graphes.inventer_une_recette import RecipeInventor
from popote_api.ia.graphes.lire_une_recette import RecipeReader
from popote_api.ia.graphes.naviguer import build_navigate_graph
from popote_api.ia.graphes.noter_repas import build_meal_graph, meal_branch
from popote_api.ia.graphes.parent import build_thread_graph, navigation_branch
from popote_api.ia.graphes.repondre import build_answer_branch
from popote_api.ia.llm_config import LlmConfig
from popote_api.ia.manuel import Manual, load_manual
from popote_api.ia.memoire import Memory
from popote_api.ia.outils.ecrans import Catalogue
from popote_api.ia.outils.registre import Registry, load_registry
from popote_api.ia.rapprochement import DatabaseFoodFinder
from popote_api.ia.routeur import DatabaseStore, Router
from popote_api.infra.db import Base

# La dictée attend le modèle dans la transaction de la personne, que la base coupe après 15 s d'inactivité :
# deux essais de 6 s (`transcrire.timeout_seconds`) tiennent dessous.
DICTATION_DEADLINE_SECONDS: Final = 12.0
# Une lecture de photo attend le modèle hors de toute transaction, et ses photos déjà préparées : un essai
# de 15 s (`lire_etiquette.timeout_seconds`) tient dessous, et l'échéance sous le délai de 25 s de la requête.
PHOTO_DEADLINE_SECONDS: Final = 18.0
# Un ticket est une longue lecture (`limites.LONG_READING_SECONDS`, 75 s) : deux essais de 20 s
# (`lire_ticket.timeout_seconds`) tiennent dessous, avec la marge des écritures du quota et du brouillon.
RECEIPT_DEADLINE_SECONDS: Final = 45.0


@runtime_checkable
class _Closable(Protocol):
    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class Assistant:
    config: LlmConfig
    # Un palier sans client n'a pas de clé : le routeur passe ses maillons.
    clients: Mapping[ProviderTier, ModelClient]
    catalogue: Catalogue
    registry: Registry
    manual: Manual

    def thread_graph(self, base: Base, memory: Memory) -> Any:
        router = Router(self.config, self.clients, DatabaseStore(base))
        blocks = DatabaseBlocks(base)
        read_reduced = partial(mode_reduit.read, base, self.config)
        return build_thread_graph(
            router=router,
            catalogue=self.catalogue,
            read_context=partial(read_household_context, base),
            read_effect=blocks.result,
            branches={
                "repondre": build_answer_branch(
                    router=router,
                    registry=self.registry,
                    base=base,
                    blocks=blocks,
                    read_reduced=read_reduced,
                ),
                "naviguer": navigation_branch(build_navigate_graph(router, self.catalogue)),
                "noter_repas": meal_branch(
                    build_meal_graph(router, DatabaseFoodFinder(base), blocks), read_reduced
                ),
                "aider": build_help_branch(router, self.catalogue, self.manual),
                "declarer_charges": build_charges_branch(
                    router, DatabaseDrafts(base), blocks, self.catalogue
                ),
            },
            checkpointer=memory.saver,
        )

    def recipe_reader(self, base: Base) -> RecipeReader:
        # Sous les 75 s de `POST /recipe-readings` : la page (10 s au plus) et les écritures tiennent après.
        return RecipeReader(Router(self.config, self.clients, DatabaseStore(base), deadline_seconds=55.0))

    def recipe_inventor(self, base: Base) -> RecipeInventor:
        # Deux appels sous les 75 s de `POST /recipe-inventions` : l'invention, puis une reprise au plus.
        return RecipeInventor(Router(self.config, self.clients, DatabaseStore(base), deadline_seconds=30.0))

    def recipe_fixer(self, base: Base) -> RecipeFixer:
        # Un appel sous les 75 s de `POST /recipe-drafts/{id}/adjustments` : la relecture et l'écriture après.
        return RecipeFixer(Router(self.config, self.clients, DatabaseStore(base), deadline_seconds=55.0))

    def dictation_router(self, base: Base) -> Router:
        return Router(
            self.config, self.clients, DatabaseStore(base), deadline_seconds=DICTATION_DEADLINE_SECONDS
        )

    def photo_router(self, base: Base) -> Router:
        return Router(self.config, self.clients, DatabaseStore(base), deadline_seconds=PHOTO_DEADLINE_SECONDS)

    def receipt_router(self, base: Base) -> Router:
        return Router(
            self.config, self.clients, DatabaseStore(base), deadline_seconds=RECEIPT_DEADLINE_SECONDS
        )

    def voice_router(self, base: Base) -> Router:
        """Le délai de chaque phrase est celui que la voix lui laisse (`voix.popote_voice`)."""
        return Router(self.config, self.clients, DatabaseStore(base))

    async def aclose(self) -> None:
        await close_clients(self.clients.values())


def build_clients(settings: AiSettings, config: LlmConfig) -> dict[ProviderTier, ModelClient]:
    """Un client par palier dont la clé existe, parmi ceux que l'API sait appeler."""
    clients: dict[ProviderTier, ModelClient] = dict(gemini_clients(settings))
    if (groq := groq_client(settings)) is not None:
        clients[ProviderTier.GROQ] = groq
    if (cloudflare := cloudflare_client(settings, config)) is not None:
        clients[ProviderTier.CLOUDFLARE] = cloudflare
    return clients


async def close_clients(clients: Iterable[ModelClient]) -> None:
    for client in clients:
        if isinstance(client, _Closable):
            await client.aclose()


def build_assistant(settings: AiSettings, config: LlmConfig, catalogue: Catalogue) -> Assistant | None:
    """`None` sans aucune clé d'un fournisseur que l'API sait appeler : aucun tour ne commence."""
    clients = build_clients(settings, config)
    if not clients:
        return None
    return Assistant(config, clients, catalogue, load_registry(catalogue), load_manual(catalogue))
