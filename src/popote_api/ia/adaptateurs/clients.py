"""Les clients des fournisseurs dont la clé existe, un par palier : une instance les crée au démarrage et les
ferme à l'arrêt."""

from popote_api.ia.adaptateurs.cloudflare import CloudflareClient, cloudflare_client
from popote_api.ia.adaptateurs.gemini import GeminiClient, gemini_clients
from popote_api.ia.adaptateurs.groq import GroqClient, groq_client
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.llm_config import LlmConfig

type ProviderClient = GeminiClient | GroqClient | CloudflareClient


def provider_clients(settings: AiSettings, config: LlmConfig) -> dict[ProviderTier, ProviderClient]:
    """Vide sans aucune clé d'un fournisseur que l'API sait appeler : le routeur n'a alors aucun maillon."""
    clients: dict[ProviderTier, ProviderClient] = dict(gemini_clients(settings))
    if (groq := groq_client(settings)) is not None:
        clients[ProviderTier.GROQ] = groq
    if (cloudflare := cloudflare_client(settings, config)) is not None:
        clients[ProviderTier.CLOUDFLARE] = cloudflare
    return clients
