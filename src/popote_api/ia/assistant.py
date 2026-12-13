"""L'assistant d'une instance : les clients des fournisseurs dont la clé existe, et le graphe du fil qu'un
tour assemble autour de la base et de la mémoire de sa requête."""

from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, Protocol, runtime_checkable

from popote_api.ia.adaptateurs.base import ModelClient
from popote_api.ia.adaptateurs.cloudflare import cloudflare_client
from popote_api.ia.adaptateurs.gemini import gemini_clients
from popote_api.ia.adaptateurs.groq import groq_client
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.contexte import read_household_context
from popote_api.ia.graphes.inventer_une_recette import RecipeInventor
from popote_api.ia.graphes.lire_une_recette import RecipeReader
from popote_api.ia.graphes.naviguer import build_navigate_graph
from popote_api.ia.graphes.parent import build_thread_graph, navigation_branch
from popote_api.ia.graphes.repondre import build_answer_branch
from popote_api.ia.llm_config import LlmConfig
from popote_api.ia.memoire import Memory
from popote_api.ia.outils.ecrans import Catalogue
from popote_api.ia.outils.registre import Registry, load_registry
from popote_api.ia.routeur import DatabaseStore, Router
from popote_api.infra.db import Base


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

    def thread_graph(self, base: Base, memory: Memory) -> Any:
        router = Router(self.config, self.clients, DatabaseStore(base))
        return build_thread_graph(
            router=router,
            catalogue=self.catalogue,
            read_context=partial(read_household_context, base),
            branches={
                "repondre": build_answer_branch(router=router, registry=self.registry, base=base),
                "naviguer": navigation_branch(build_navigate_graph(router, self.catalogue)),
            },
            checkpointer=memory.saver,
        )

    def recipe_reader(self, base: Base) -> RecipeReader:
        # Sous les 75 s de `POST /recipe-readings` : la page (10 s au plus) et les écritures tiennent après.
        return RecipeReader(Router(self.config, self.clients, DatabaseStore(base), deadline_seconds=55.0))

    def recipe_inventor(self, base: Base) -> RecipeInventor:
        # Deux appels sous les 75 s de `POST /recipe-inventions` : l'invention, puis une reprise au plus.
        return RecipeInventor(Router(self.config, self.clients, DatabaseStore(base), deadline_seconds=30.0))

    async def aclose(self) -> None:
        for client in self.clients.values():
            if isinstance(client, _Closable):
                await client.aclose()


def build_assistant(settings: AiSettings, config: LlmConfig, catalogue: Catalogue) -> Assistant | None:
    """`None` sans aucune clé d'un fournisseur que l'API sait appeler : aucun tour ne commence."""
    clients: dict[ProviderTier, ModelClient] = dict(gemini_clients(settings))
    if (groq := groq_client(settings)) is not None:
        clients[ProviderTier.GROQ] = groq
    if (cloudflare := cloudflare_client(settings, config)) is not None:
        clients[ProviderTier.CLOUDFLARE] = cloudflare
    if not clients:
        return None
    return Assistant(config, clients, catalogue, load_registry(catalogue))
