"""Construit la banque, le coffre des secrets et la clé de dédoublonnage depuis les réglages.

Un seul endroit : `main.py` appelle `construit_la_banque` au démarrage et range le résultat dans l'état
de l'application. Sans banque (`aucun`), les routes répondent `503 banque_non_configuree` et rien ne se
chiffre.
"""

from dataclasses import dataclass, field

from popote_api.config import BankProvider, Settings
from popote_api.infra.banque import AucuneBanque, Banque
from popote_api.infra.banque_enable import EnableBanking
from popote_api.infra.jwt_banque import SignataireBanque
from popote_api.infra.secrets_banque import Coffre


@dataclass(frozen=True, slots=True)
class DispositifBancaire:
    banque: Banque
    coffre: Coffre | None
    cle_de_dedoublonnage: bytes | None = field(repr=False)

    @property
    def configure(self) -> bool:
        return not isinstance(self.banque, AucuneBanque)


def construit_la_banque(settings: Settings) -> DispositifBancaire:
    reglages = settings.banque
    coffre = None
    if reglages.vault_key is not None:
        anciennes = (
            {reglages.vault_key_previous_id: reglages.vault_key_previous}
            if reglages.vault_key_previous is not None and reglages.vault_key_previous_id is not None
            else None
        )
        coffre = Coffre(reglages.vault_key, reglages.vault_key_id, anciennes)
    if reglages.provider is BankProvider.aucun:
        return DispositifBancaire(AucuneBanque(), coffre, reglages.dedupe_key)
    if reglages.app_id is None or reglages.private_key is None:
        raise ValueError("bank_app_id et bank_private_key_b64 : obligatoires avec un prestataire de banque.")
    signataire = SignataireBanque(reglages.private_key, str(reglages.app_id))
    if reglages.provider is BankProvider.faux:
        if reglages.base_url is None:
            raise ValueError("bank_base_url : obligatoire avec bank_provider=faux.")
        banque: Banque = EnableBanking(signataire, base_url=reglages.base_url)
    else:
        banque = EnableBanking(signataire)
    return DispositifBancaire(banque, coffre, reglages.dedupe_key)
