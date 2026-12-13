"""Les clés des fournisseurs de modèles : une par fournisseur-palier, toutes facultatives.

Une clé absente écarte son palier (ses maillons sont « absents ») ; sans aucune clé, l'assistant est
indisponible et le reste de l'API démarre. Le jeton de déploiement Cloudflare n'est jamais lu : seul le jeton
réservé à Workers AI l'est (moindre privilège).
"""

from enum import StrEnum
from typing import Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderTier(StrEnum):
    GEMINI_FREE = "gemini_gratuit"
    GEMINI_PAID = "gemini_payant"
    GROQ = "groq"
    CLOUDFLARE = "cloudflare"
    ANTHROPIC = "anthropic"


class AiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POPOTE_", extra="ignore", hide_input_in_errors=True)

    # Deux projets Google, deux clés : le gratuit (l'ancienne appli, quotas partagés) et le payant (prépayé).
    gemini_api_key: SecretStr | None = None
    gemini_api_key_payant: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    # L'identifiant entre dans les adresses appelées : sa forme est vérifiée, pour qu'un jeton collé à sa
    # place n'y finisse pas.
    cloudflare_account_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    cloudflare_ai_token: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _empty_means_absent(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def _check_the_pairs(self) -> Self:
        if (self.cloudflare_account_id is None) != (self.cloudflare_ai_token is None):
            raise ValueError("cloudflare_account_id et cloudflare_ai_token : l'un ne va pas sans l'autre.")
        if (
            self.gemini_api_key is not None
            and self.gemini_api_key_payant is not None
            and self.gemini_api_key.get_secret_value() == self.gemini_api_key_payant.get_secret_value()
        ):
            raise ValueError("gemini_api_key_payant : doit être la clé d'un autre projet que gemini_api_key.")
        return self

    @property
    def absent_tiers(self) -> tuple[ProviderTier, ...]:
        keys = {
            ProviderTier.GEMINI_FREE: self.gemini_api_key,
            ProviderTier.GEMINI_PAID: self.gemini_api_key_payant,
            ProviderTier.GROQ: self.groq_api_key,
            ProviderTier.CLOUDFLARE: self.cloudflare_ai_token,
            ProviderTier.ANTHROPIC: self.anthropic_api_key,
        }
        return tuple(tier for tier, key in keys.items() if key is None)

    @property
    def assistant_available(self) -> bool:
        return len(self.absent_tiers) < len(ProviderTier)
