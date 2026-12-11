"""Construire la banque depuis les réglages : aucune, Enable Banking, le faux local."""

import base64
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from popote_api.config import Settings
from popote_api.infra.banque import AucuneBanque
from popote_api.infra.banque_enable import EnableBanking
from popote_api.infra.banque_fabrique import construit_la_banque


def b64(octets: bytes) -> str:
    return base64.b64encode(octets).decode()


@pytest.fixture(scope="module")
def pem_b64() -> str:
    cle = rsa.generate_private_key(65537, 3072)
    pem = cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return b64(pem)


def reglages(**options: object) -> Settings:
    return Settings.model_validate({"env": "local", "json_logs": False} | options)


def test_sans_banque_rien_n_est_configure_et_le_coffre_reste_optionnel() -> None:
    dispositif = construit_la_banque(reglages())
    assert isinstance(dispositif.banque, AucuneBanque)
    assert (
        dispositif.configure is False
        and dispositif.coffre is None
        and dispositif.cle_de_dedoublonnage is None
    )


def test_enable_banking_se_construit_avec_ses_cles(pem_b64: str) -> None:
    dispositif = construit_la_banque(
        reglages(
            bank_provider="enable_banking", bank_app_id=str(uuid4()), bank_private_key_b64=pem_b64,
            bank_vault_key=b64(b"v" * 32), bank_dedupe_key=b64(b"d" * 32),
        )
    )  # fmt: skip
    assert isinstance(dispositif.banque, EnableBanking) and dispositif.configure
    assert dispositif.coffre is not None and dispositif.cle_de_dedoublonnage == b"d" * 32
    secret = dispositif.coffre.chiffre(b"session", b"contexte")
    assert dispositif.coffre.dechiffre(secret, b"contexte") == b"session"


def test_une_ancienne_cle_du_coffre_sert_a_relire(pem_b64: str) -> None:
    ancien = construit_la_banque(reglages(bank_vault_key=b64(b"a" * 32), bank_vault_key_id=1))
    assert ancien.coffre is not None
    chiffre = ancien.coffre.chiffre(b"x", b"c")
    nouveau = construit_la_banque(
        reglages(
            bank_vault_key=b64(b"b" * 32), bank_vault_key_id=2,
            bank_vault_key_previous=b64(b"a" * 32), bank_vault_key_previous_id=1,
        )
    )  # fmt: skip
    assert nouveau.coffre is not None and nouveau.coffre.dechiffre(chiffre, b"c") == b"x"


def test_le_faux_local_exige_son_adresse(pem_b64: str) -> None:
    options = {
        "bank_provider": "faux", "bank_app_id": str(uuid4()), "bank_private_key_b64": pem_b64,
        "bank_vault_key": b64(b"v" * 32), "bank_dedupe_key": b64(b"d" * 32),
    }  # fmt: skip
    with pytest.raises(ValueError, match="bank_base_url"):
        construit_la_banque(reglages(**options))
    assert construit_la_banque(reglages(**options, bank_base_url="http://127.0.0.1:9000")).configure
