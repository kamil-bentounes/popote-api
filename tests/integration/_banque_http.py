"""Une application de test branchée sur un faux Enable Banking : client signé, coffre, origine du front.

Et les gestes communs des tests de la banque : un bouton du faux, un budget commencé, un départ, l'accord
à la banque, le retour ; un espion entre la route et le faux, qui compte les appels et peut retoucher la
session rendue.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _budget_http import ECRITURE, SETUP, Acteur, Monde
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from faux_enable_banking import FauxEnableBanking
from pydantic import AnyHttpUrl

from popote_api.domain.banque.proposition import identite
from popote_api.infra.banque import DetailDeSession, Session
from popote_api.infra.banque_enable import EnableBanking
from popote_api.infra.banque_fabrique import DispositifBancaire
from popote_api.infra.jwt_banque import SignataireBanque
from popote_api.infra.secrets_banque import Coffre, SecretIllisible

APPLICATION = "application-de-test"
ORIGINE_DU_FRONT = "https://popote.example"
RETOUR = f"{ORIGINE_DU_FRONT}/budget/banque/retour"
CLE_DU_COFFRE = b"c" * 32
CLE_DE_DEDOUBLONNAGE = b"d" * 32
ACCORDS = "/api/v1/budget/bank-authorizations"
RETOURS = "/api/v1/budget/bank-authorizations/returns"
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


@dataclass
class Espion:
    """La banque vue par la route : chaque appel est noté ; la session échangée peut être retouchée."""

    banque: Any
    retouche: Callable[[Session], Session] = lambda session: session
    attente_s: float = 0.0
    appels: list[str] = field(default_factory=list)
    # Joué une fois pendant la lecture d'une session : ce qu'un autre onglet fait pendant l'appel à la banque.
    pendant_la_session: Callable[[], Awaitable[None]] | None = None

    async def banques(self, country: str) -> Any:
        self.appels.append("banques")
        return await self.banque.banques(country)

    async def demarre(self, *args: Any, **kwargs: Any) -> Any:
        self.appels.append("demarre")
        return await self.banque.demarre(*args, **kwargs)

    async def echange(self, code: str) -> Session:
        self.appels.append("echange")
        session: Session = await self.banque.echange(code)
        await asyncio.sleep(self.attente_s)
        return self.retouche(session)

    async def session(self, session_id: str) -> DetailDeSession:
        self.appels.append("session")
        detail: DetailDeSession = await self.banque.session(session_id)
        if self.pendant_la_session is not None:
            pendant, self.pendant_la_session = self.pendant_la_session, None
            await pendant()
        return detail

    async def ferme(self, session_id: str) -> None:
        self.appels.append("ferme")
        await self.banque.ferme(session_id)


@pytest.fixture
def espion(monde: Monde, banque: Banque) -> Espion:
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    espion = Espion(banque.client)
    application.state.banque_configuree = replace(application.state.banque_configuree, banque=espion)
    return espion


@dataclass(frozen=True)
class Depart:
    demande: UUID
    autorisation: str


async def part(monde: Monde, acteur: Acteur, usage: str = "joint", **plus: Any) -> Depart:
    """Le départ vers la banque ; `plus` change l'accord (`purpose`, `supersedes`, `aspsp=None`)."""
    await avec_un_budget(monde.sam, monde.lea)
    corps = nouvel_accord(usage, **plus)
    reponse = await acteur.ecrit("POST", ACCORDS, corps)
    assert reponse.status_code == 201, reponse.text
    return Depart(UUID(corps["id"]), reponse.json()["url"].rsplit("/", 1)[1])


async def accorde(banque: Banque, depart: Depart) -> dict[str, str]:
    """La personne accepte à la banque : le corps que le front enverra, tiré de l'adresse de retour."""
    accord = await appuie(banque, f"/_test/accord/{depart.autorisation}")
    return {"state": accord["state"], "code": accord["code"]}


async def revient(monde: Monde, corps: Any, cookies: dict[str, str] | None = None) -> httpx.Response:
    return await monde.sam.client.post(RETOURS, json=corps, headers=(cookies or {}) | ECRITURE)


def connexions_de(monde: Monde, personne: Acteur) -> list[tuple[Any, ...]]:
    return monde.fabrique.admin.execute(
        "select id, state, account_use, required_psu_headers from public.budget_bank_connection"
        " where granted_by = %s",
        (personne.id,),
    ).fetchall()


def comptes_de(monde: Monde, connexion_id: UUID) -> list[tuple[Any, ...]]:
    return monde.fabrique.admin.execute(
        "select ordinal, last4, kind, encode(identity_hmac, 'hex'), owner_person_id, chosen"
        " from public.budget_bank_account where connection_id = %s order by ordinal",
        (connexion_id,),
    ).fetchall()


def sessions_a_fermer(monde: Monde, banque: Banque) -> set[str]:
    """Les sessions de CE faux mises en file de fermeture (d'autres bancs écrivent dans la même base)."""
    lignes = monde.fabrique.admin.execute(
        "select session_enc, aad from public.budget_bank_closure"
        " where done_at is null and next_attempt_at > now() - interval '10 minutes'"
    ).fetchall()
    sessions = set()
    for chiffre, contexte in lignes:
        try:
            session = banque.coffre.dechiffre(bytes(chiffre), contexte.encode()).decode()
        except SecretIllisible:
            continue
        if session in banque.faux.etat.sessions:
            sessions.add(session)
    return sessions


def branche_deja(monde: Monde, donneur: Acteur, *empreintes: str, usage: str = "joint") -> UUID:
    """Une connexion lue du foyer, dont les comptes des `empreintes` sont choisis."""
    connexion_id = connexion(monde, donneur, usage)
    for rang, empreinte in enumerate(empreintes):
        monde.fabrique.admin.execute(
            "insert into public.budget_bank_account (id, connection_id, account_use, owner_person_id,"
            " ordinal, last4, identity_hmac, kind, chosen)"
            " values (%s, %s, %s, %s, %s, '0000', decode(%s, 'hex'), 'CACC', true)",
            (
                uuid4(),
                connexion_id,
                usage,
                donneur.id if usage == "personal" else None,
                rang,
                identite(CLE_DE_DEDOUBLONNAGE, empreinte),
            ),
        )
    return connexion_id
