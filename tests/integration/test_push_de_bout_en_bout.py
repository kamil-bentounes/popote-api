"""L'essai de bout en bout, contre la base locale et un faux service de push : la preuve côté serveur.

Un navigateur simulé s'abonne avec ses vraies clés ; le test garde sa clé privée et lit ce que le service
reçoit. Puis la déconnexion de l'appareil et la suppression du compte effacent tout ce que le push garde.
L'adresse d'abonnement n'apparaît dans aucune réponse ni aucun journal du scénario.
"""

import json
import logging
from collections.abc import AsyncIterator, Callable
from uuid import UUID, uuid4

import httpx
import pytest
from _abonne import Abonne
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne, SessionDeTest
from _vapid import paire_vapid
from fastapi import FastAPI
from test_suppression_route import AuthEnPanne, AuthSansEffet

from popote_api.infra.auth_admin import AuthAdmin
from popote_api.infra.db import Base
from popote_api.push.types import DEFINITIONS, TypeDePush

pytestmark = pytest.mark.integration

ORIGINE = "http://localhost:5173"
ECRITURE = {"Origin": ORIGINE, "X-Popote-Client": "web"}
ABONNEMENTS = "/api/v1/me/push-subscriptions"
PRIVEE, PUBLIQUE = paire_vapid()
CONFIGURE: dict[str, object] = {
    "vapid_private_key": PRIVEE,
    "vapid_public_key": PUBLIQUE,
    "vapid_subject": "mailto:essai@notre-popote.test",
    "public_base_url": ORIGINE,
}
# Tout ce que le push garde d'une personne : ce que la suppression du compte doit vider.
TABLES_DU_PUSH = ("push_subscription", "push_outbox", "push_setting", "push_essai")


class Scenario:
    """L'application, ce que le faux service a reçu, et chaque réponse lue au fil du scénario."""

    def __init__(self, app: FastAPI, recues: list[httpx.Request]) -> None:
        self.app = app
        self.recues = recues
        self.reponses: list[httpx.Response] = []

    async def appelle(
        self, methode: str, chemin: str, session: SessionDeTest, corps: object = None
    ) -> httpx.Response:
        entetes = cookie(session) | ECRITURE
        if methode == "POST":
            entetes |= {"Idempotency-Key": f'"{uuid4()}"'}
        async with client_de(self.app) as client:
            reponse = await client.request(methode, chemin, headers=entetes, json=corps)
        self.reponses.append(reponse)
        return reponse

    async def abonne(self, session: SessionDeTest, navigateur: Abonne) -> tuple[UUID, str]:
        adresse = f"https://fcm.googleapis.com/fcm/send/{uuid4().hex}"
        corps = {"endpoint": adresse, "keys": {"p256dh": navigateur.p256dh, "auth": navigateur.auth}}
        reponse = await self.appelle("POST", ABONNEMENTS, session, corps)
        assert reponse.status_code == 201
        return UUID(reponse.json()["id"]), adresse

    def ne_trahit_pas(self, adresse: str, journal: str) -> None:
        assert all(adresse not in reponse.text for reponse in self.reponses)
        assert all(adresse not in str(dict(reponse.headers)) for reponse in self.reponses)
        assert adresse not in journal


@pytest.fixture
async def scenario(base: Base, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Scenario]:
    recues: list[httpx.Request] = []

    def service(requete: httpx.Request) -> httpx.Response:
        recues.append(requete)
        return httpx.Response(201)

    async with httpx.AsyncClient(transport=httpx.MockTransport(service), trust_env=False) as client_push:
        app = application_de_test(base, monkeypatch, **CONFIGURE)
        app.state.client_push = client_push
        yield Scenario(app, recues)


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def etat_de_l_essai(fabrique: Fabrique, abonnement: UUID) -> list[tuple[object, ...]]:
    return fabrique.admin.execute(
        "select kind, state from public.push_outbox where subscription_id = %s", (abonnement,)
    ).fetchall()


def ce_que_le_push_garde(fabrique: Fabrique, personne: Personne) -> dict[str, int]:
    comptes = {}
    for table in TABLES_DU_PUSH:
        ligne = fabrique.admin.execute(
            f"select count(*) from public.{table} where person_id = %s",  # noqa: S608  # noms constants
            (personne.id,),
        ).fetchone()
        assert ligne is not None
        comptes[table] = int(ligne[0])
    return comptes


async def test_l_essai_arrive_chiffre_pour_cet_appareil_seul_puis_part_avec_la_deconnexion(
    scenario: Scenario, fabrique: Fabrique, sam: Personne, lea: Personne, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    appareil_de_sam, navigateur = fabrique.session(sam.id), Abonne()
    abonnement, adresse = await scenario.abonne(appareil_de_sam, navigateur)
    abonnement_de_lea, adresse_de_lea = await scenario.abonne(fabrique.session(lea.id), Abonne())

    reponse = await scenario.appelle(
        "POST", f"{ABONNEMENTS}/{abonnement}/test-notifications", appareil_de_sam
    )

    assert reponse.status_code == 202
    assert [str(requete.url) for requete in scenario.recues] == [adresse]
    message = json.loads(navigateur.dechiffre(scenario.recues[0].content))
    essai = DEFINITIONS[TypeDePush.ESSAI]
    assert message["web_push"] == 8030
    assert message["notification"]["title"] == "Popote"
    assert message["notification"]["body"] == essai.texte
    assert message["notification"]["navigate"] == f"{ORIGINE}{essai.chemin}"
    assert etat_de_l_essai(fabrique, abonnement) == [("test", "sent")]
    assert etat_de_l_essai(fabrique, abonnement_de_lea) == []

    deconnexion = await scenario.appelle("DELETE", "/api/v1/me/sessions/current", appareil_de_sam)

    assert deconnexion.status_code == 204
    assert ce_que_le_push_garde(fabrique, sam)["push_subscription"] == 0
    assert ce_que_le_push_garde(fabrique, lea)["push_subscription"] == 1
    scenario.ne_trahit_pas(adresse, caplog.text)
    scenario.ne_trahit_pas(adresse_de_lea, caplog.text)


@pytest.mark.parametrize(
    ("auth", "statut"),
    [pytest.param(AuthSansEffet, 204, id="auth-repond"), pytest.param(AuthEnPanne, 503, id="auth-en-panne")],
)
async def test_supprimer_son_compte_efface_tout_ce_que_le_push_garde_meme_si_auth_est_en_panne(
    scenario: Scenario,
    fabrique: Fabrique,
    sam: Personne,
    lea: Personne,
    caplog: pytest.LogCaptureFixture,
    auth: Callable[[], AuthAdmin],
    statut: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    session = fabrique.session(sam.id)
    abonnement, adresse = await scenario.abonne(session, Abonne())
    await scenario.abonne(fabrique.session(lea.id), Abonne())
    assert (
        await scenario.appelle("POST", f"{ABONNEMENTS}/{abonnement}/test-notifications", session)
    ).status_code == 202
    fabrique.admin.execute(
        "insert into public.push_setting (person_id, world, enabled) values (%s, 'budget', false)", (sam.id,)
    )
    assert ce_que_le_push_garde(fabrique, sam) == dict.fromkeys(TABLES_DU_PUSH, 1)
    scenario.app.state.auth_admin = auth()

    reponse = await scenario.appelle("DELETE", "/api/v1/me", session)

    assert reponse.status_code == statut
    if statut == 503:
        assert reponse.json()["code"] == "suppression_incomplete"
    assert ce_que_le_push_garde(fabrique, sam) == dict.fromkeys(TABLES_DU_PUSH, 0)
    assert ce_que_le_push_garde(fabrique, lea)["push_subscription"] == 1
    scenario.ne_trahit_pas(adresse, caplog.text)
