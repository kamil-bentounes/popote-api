"""Les réglages de la banque : tout ou rien, refus nommant la variable sans sa valeur."""

import base64
from typing import Any

import pytest
from _commun import reglages
from pydantic import ValidationError

from popote_api.config import BankProvider

APPLICATION = "00000000-0000-4000-8000-000000000001"
PEM = base64.b64encode(b"-----BEGIN PRIVATE KEY-----\nSECRET-DE-TEST\n-----END PRIVATE KEY-----\n").decode()
CLE_32 = base64.b64encode(bytes(range(32))).decode()
AUTRE_CLE_32 = base64.b64encode(bytes(range(32, 64))).decode()
TROISIEME_CLE_32 = base64.b64encode(bytes(range(64, 96))).decode()
COMPLET: dict[str, Any] = {
    "bank_provider": "enable_banking",
    "bank_app_id": APPLICATION,
    "bank_private_key_b64": PEM,
    "bank_vault_key": CLE_32,
    "bank_dedupe_key": AUTRE_CLE_32,
}


def test_sans_reglage_la_banque_est_absente() -> None:
    banque = reglages("local").banque
    assert banque.provider is BankProvider.aucun
    assert banque.private_key is None


def test_enable_banking_complet_est_decode() -> None:
    banque = reglages("essai", **COMPLET).banque
    assert banque.provider is BankProvider.enable_banking
    assert banque.vault_key == bytes(range(32))
    assert banque.private_key is not None
    assert banque.private_key.startswith(b"-----BEGIN")
    assert banque.vault_key_id == 1


@pytest.mark.parametrize(
    "manquant", ["bank_app_id", "bank_private_key_b64", "bank_vault_key", "bank_dedupe_key"]
)
def test_enable_banking_exige_chaque_reglage(manquant: str) -> None:
    with pytest.raises(ValidationError, match=manquant):
        reglages("essai", **{**COMPLET, manquant: None})


def test_un_reglage_vide_vaut_absent() -> None:
    with pytest.raises(ValidationError, match="bank_vault_key"):
        reglages("essai", **{**COMPLET, "bank_vault_key": ""})


def test_le_faux_prestataire_est_refuse_hors_local() -> None:
    with pytest.raises(ValidationError, match="faux"):
        reglages("essai", bank_provider="faux")
    assert reglages("local", bank_provider="faux", bank_base_url="http://127.0.0.1:9").banque.base_url


def test_l_adresse_de_base_est_reservee_au_faux() -> None:
    with pytest.raises(ValidationError, match="bank_base_url"):
        reglages("local", bank_base_url="http://127.0.0.1:9")


@pytest.mark.parametrize(
    ("champ", "valeur"),
    [
        ("bank_vault_key", base64.b64encode(b"trop court").decode()),
        ("bank_vault_key", "pas du base64 !"),
        ("bank_dedupe_key", CLE_32 + "AAAA"),
        ("bank_private_key_b64", base64.b64encode(b"pas un pem").decode()),
        ("bank_vault_key", "@Microsoft.KeyVault(SecretUri=https://x/)"),
    ],
)
def test_une_valeur_fausse_refuse_le_demarrage_en_nommant_la_variable_sans_la_valeur(
    champ: str, valeur: str
) -> None:
    with pytest.raises(ValidationError, match=champ) as erreur:
        reglages("essai", **{**COMPLET, champ: valeur})
    assert valeur not in str(erreur.value)
    assert PEM not in str(erreur.value)


def test_la_cle_precedente_et_son_identifiant_se_posent_ensemble() -> None:
    with pytest.raises(ValidationError, match="ensemble"):
        reglages("essai", **COMPLET, bank_vault_key_previous=TROISIEME_CLE_32)
    with pytest.raises(ValidationError, match="différer"):
        reglages("essai", **COMPLET, bank_vault_key_previous=TROISIEME_CLE_32, bank_vault_key_previous_id=1)
    banque = reglages(
        "essai", **COMPLET, bank_vault_key_previous=TROISIEME_CLE_32, bank_vault_key_previous_id=2
    ).banque
    assert banque.vault_key_previous_id == 2


def test_aucun_secret_dans_repr_ni_dans_la_serialisation() -> None:
    configuration = reglages("essai", **COMPLET)
    tout = repr(configuration) + repr(configuration.banque) + str(configuration.model_dump())
    for secret in (PEM, CLE_32, AUTRE_CLE_32, "SECRET-DE-TEST"):
        assert secret not in tout


def test_les_trois_cles_sont_distinctes() -> None:
    with pytest.raises(ValidationError, match="distinctes"):
        reglages("essai", **{**COMPLET, "bank_dedupe_key": CLE_32})
    with pytest.raises(ValidationError, match="distinctes"):
        reglages("essai", **COMPLET, bank_vault_key_previous=CLE_32, bank_vault_key_previous_id=2)
