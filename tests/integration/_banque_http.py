"""Une application de test branchée sur un faux Enable Banking : client signé, coffre, origine du front."""

from dataclasses import dataclass

import httpx
import pytest
from _budget_http import Monde
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from faux_enable_banking import FauxEnableBanking
from pydantic import AnyHttpUrl

from popote_api.infra.banque_enable import EnableBanking
from popote_api.infra.banque_fabrique import DispositifBancaire
from popote_api.infra.jwt_banque import SignataireBanque
from popote_api.infra.secrets_banque import Coffre

APPLICATION = "application-de-test"
ORIGINE_DU_FRONT = "https://popote.example"
RETOUR = f"{ORIGINE_DU_FRONT}/budget/banque/retour"
CLE_DU_COFFRE = b"c" * 32
CLE_DE_DEDOUBLONNAGE = b"d" * 32


@pytest.fixture(scope="module")
def cle() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(65537, 3072)


@dataclass
class Banque:
    faux: FauxEnableBanking
    client: EnableBanking
    coffre: Coffre


@pytest.fixture
def banque(cle: rsa.RSAPrivateKey, monde: Monde) -> Banque:
    faux = FauxEnableBanking(cle.public_key(), APPLICATION)
    pem = cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    client = EnableBanking(SignataireBanque(pem, APPLICATION), transport=httpx.ASGITransport(app=faux.app))
    coffre = Coffre(CLE_DU_COFFRE, 1)
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    application.state.banque_configuree = DispositifBancaire(client, coffre, CLE_DE_DEDOUBLONNAGE)
    application.state.settings = application.state.settings.model_copy(
        update={"public_base_url": AnyHttpUrl(ORIGINE_DU_FRONT)}
    )
    return Banque(faux, client, coffre)
