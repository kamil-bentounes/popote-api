"""Une application de test branchée sur un faux Enable Banking : client signé, coffre, origine du front.

Et les gestes communs des tests de la banque : un bouton du faux, un budget commencé, un départ.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _budget_http import SETUP, Acteur, Monde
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
ACCORDS = "/api/v1/budget/bank-authorizations"
BANQUE_D_EXEMPLE = {"name": "Banque d'exemple", "country": "FR"}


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


async def appuie(banque: Banque, bouton: str) -> dict[str, Any]:
    """Un bouton de scénario du faux ; rend ce qu'il dit (l'accord : le `code` et le `state` du retour)."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=banque.faux.app), base_url="http://faux"
    ) as brut:
        jeton = banque.client._signataire.jeton()
        reponse = await brut.post(bouton, headers={"Authorization": f"Bearer {jeton}"})
        assert reponse.is_success, reponse.text
        rendu: dict[str, Any] = reponse.json()
        return rendu


async def avec_un_budget(*acteurs: Acteur) -> None:
    """Le brouillon lu crée le plan et la place : un accord ne se donne que dans un budget."""
    for acteur in acteurs:
        assert (await acteur.lit(SETUP)).status_code == 200


def nouvel_accord(usage: str = "joint", **plus: Any) -> dict[str, Any]:
    return {"id": str(uuid4()), "purpose": "new", "account_use": usage, "aspsp": BANQUE_D_EXEMPLE} | plus


def connexion(monde: Monde, donneur: Acteur, usage: str = "joint", etat: str = "reading") -> UUID:
    admin = monde.fabrique.admin
    ligne = admin.execute(
        "select household_id from public.user_profile where id = %s", (donneur.id,)
    ).fetchone()
    assert ligne is not None
    identifiant = uuid4()
    admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state, valid_until)"
        " values (%s, %s, %s, %s, %s, 'FR', %s, now() + interval '90 days')",
        (identifiant, ligne[0], donneur.id, usage, BANQUE_D_EXEMPLE["name"], etat),
    )
    return identifiant
