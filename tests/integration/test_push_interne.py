"""`POST /internal/push/dispatch` contre la base locale : signée ou `404`, des nombres seulement."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager

import httpx
import psycopg
import pytest
from _abonne import Abonne
from _client import application_de_test, client_de
from _connexions import DSN_ADMIN
from _fabrique import Fabrique, Personne
from _vapid import paire_vapid
from fastapi import FastAPI
from test_push_passe_en_base import abonne, ligne_de_la_file, met_en_file

from popote_api.infra import push_file
from popote_api.infra.db import Base, Curseur
from popote_api.push import passe
from popote_api.security import signature

pytestmark = [pytest.mark.integration, pytest.mark.serie("vide les passes du réveil des pushs")]

ROUTE = "/internal/push/dispatch"
SECRET = "i" * 32
PRIVEE, PUBLIQUE = paire_vapid()
CONFIGURE: dict[str, object] = {
    "internal_secret": SECRET,
    "vapid_private_key": PRIVEE,
    "vapid_public_key": PUBLIQUE,
    "vapid_subject": "mailto:essai@notre-popote.test",
    "public_base_url": "http://localhost:5173",
}
RIEN = {
    "sent": 0,
    "retrying": 0,
    "expired": 0,
    "refused": 0,
    "dropped": 0,
    "deferred": 0,
    "abandoned": 0,
    "overdue": 0,
    "remaining": 0,
}
EN_FILE = {"state": "queued", "attempts": 0, "provider_status": None}


class ServiceDePush:
    """Le service de push simulé : `201` sauf pour les adresses de `statuts`, et le compte des requêtes.

    Une requête attend que `ouvert` soit posé (il l'est d'emblée) : un test le baisse pour tenir les envois.
    `tous_occupes` est posé dès qu'autant de requêtes que de travailleurs de la passe sont en cours.
    """

    def __init__(self) -> None:
        self.statuts: dict[str, int] = {}
        self.ouvert = asyncio.Event()
        self.ouvert.set()
        self.tous_occupes = asyncio.Event()
        self.recues: list[str] = []
        self.en_cours = 0
        self.simultanees_max = 0

    async def __call__(self, requete: httpx.Request) -> httpx.Response:
        adresse = str(requete.url)
        self.recues.append(adresse)
        self.en_cours += 1
        self.simultanees_max = max(self.simultanees_max, self.en_cours)
        if self.en_cours >= passe.TRAVAILLEURS:
            self.tous_occupes.set()
        try:
            await self.ouvert.wait()
        finally:
            self.en_cours -= 1
        return httpx.Response(self.statuts.get(adresse, 201))


@pytest.fixture
def service() -> ServiceDePush:
    return ServiceDePush()


@pytest.fixture
async def application(
    base: Base, monkeypatch: pytest.MonkeyPatch, service: ServiceDePush
) -> AsyncIterator[Callable[..., FastAPI]]:
    """Fabrique l'application configurée pour le push, son client de push branché sur `service`."""
    async with httpx.AsyncClient(transport=httpx.MockTransport(service), trust_env=False) as client:

        def cree(**reglages: object) -> FastAPI:
            app = application_de_test(base, monkeypatch, **(CONFIGURE | reglages))
            app.state.client_push = client
            return app

        yield cree


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def signee(chemin: str = ROUTE, corps: bytes = b"", decalage_s: int = 0) -> dict[str, str]:
    instant = int(time.time()) + decalage_s
    return {signature.EN_TETE: signature.signe(SECRET.encode(), "POST", chemin.encode(), corps, instant)}


async def appel(app: FastAPI, en_tetes: dict[str, str], corps: bytes = b"") -> httpx.Response:
    async with client_de(app) as client:
        return await client.post(ROUTE, headers=en_tetes, content=corps)


def nombres(reponse: httpx.Response) -> dict[str, int]:
    """La réponse sans `cron_alive`, que `TestLeReveil` éprouve à part."""
    corps: dict[str, int] = reponse.json()
    del corps["cron_alive"]
    return corps


class TestLaSignature:
    @pytest.mark.parametrize(
        "en_tetes",
        [
            pytest.param(lambda: {}, id="sans-signature"),
            pytest.param(lambda: signee(decalage_s=-signature.FENETRE_S - 5), id="perimee"),
            pytest.param(lambda: signee("/internal/accounts/deletions"), id="autre-chemin"),
        ],
    )
    async def test_sans_signature_valide_404_et_rien_ne_part(
        self,
        application: Callable[..., FastAPI],
        service: ServiceDePush,
        fabrique: Fabrique,
        sam: Personne,
        en_tetes: Callable[[], dict[str, str]],
    ) -> None:
        abonne(fabrique, sam, Abonne())
        identifiant = met_en_file(fabrique, sam)

        reponse = await appel(application(), en_tetes())

        assert reponse.status_code == 404
        assert service.recues == []
        assert ligne_de_la_file(fabrique, identifiant) == EN_FILE

    async def test_le_corps_que_pg_net_envoie_passe_signe(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam, Abonne())
        met_en_file(fabrique, sam)
        en_tetes = signee(corps=b"{}") | {"Content-Type": "application/json"}

        reponse = await appel(application(), en_tetes, b"{}")

        assert nombres(reponse) == RIEN | {"sent": 1}
        assert len(service.recues) == 1


class TestLaPasse:
    async def test_elle_envoie_et_ne_rend_que_des_nombres_et_l_etat_du_reveil(
        self,
        application: Callable[..., FastAPI],
        service: ServiceDePush,
        fabrique: Fabrique,
        sam: Personne,
        lea: Personne,
    ) -> None:
        abonnement_de_sam, adresse_de_sam = abonne(fabrique, sam, Abonne())
        abonnement_de_lea, adresse_de_lea = abonne(fabrique, lea, Abonne())
        pour_sam, pour_lea = met_en_file(fabrique, sam), met_en_file(fabrique, lea)
        service.statuts[adresse_de_lea] = 410

        reponse = await appel(application(), signee())

        assert reponse.status_code == 200
        assert type(reponse.json()["cron_alive"]) is bool
        assert nombres(reponse) == RIEN | {"sent": 1, "expired": 1}
        identifiants = (abonnement_de_sam, abonnement_de_lea, pour_sam, pour_lea, sam.id, lea.id)
        assert not [secret for secret in (*map(str, identifiants), adresse_de_sam) if secret in reponse.text]

    async def test_un_rejeu_ne_renvoie_rien(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam, Abonne())
        identifiant = met_en_file(fabrique, sam)
        app, en_tetes = application(), signee()

        premiere = await appel(app, en_tetes)
        rejeu = await appel(app, en_tetes)

        assert nombres(premiere) == RIEN | {"sent": 1}
        assert rejeu.status_code == 200
        assert nombres(rejeu) == RIEN
        assert len(service.recues) == 1
        assert ligne_de_la_file(fabrique, identifiant) == {
            "state": "sent",
            "attempts": 1,
            "provider_status": 201,
        }

    async def test_remaining_compte_ce_que_la_passe_laisse(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam, Abonne())
        for _ in range(passe.LIGNES_MAX + 10):
            met_en_file(fabrique, sam)
        app = application()

        premiere = await appel(app, signee())
        seconde = await appel(app, signee())

        assert nombres(premiere) == RIEN | {"sent": passe.LIGNES_MAX, "remaining": 10}
        assert nombres(seconde) == RIEN | {"sent": 10}
        assert len(service.recues) == passe.LIGNES_MAX + 10

    async def test_overdue_est_lu_avant_la_passe_qui_vide_la_file(
        self, application: Callable[..., FastAPI], fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam, Abonne())
        identifiant = met_en_file(fabrique, sam)
        fabrique.admin.execute(
            "update public.push_outbox set next_attempt_at = now() - interval '6 minutes' where id = %s",
            (identifiant,),
        )

        reponse = await appel(application(), signee())

        assert nombres(reponse) == RIEN | {"sent": 1, "overdue": 1}

    async def test_abandoned_compte_aussi_les_abandons_de_la_passe(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam, Abonne())
        identifiant = met_en_file(fabrique, sam)
        # Son échéance est passée : la prise l'abandonne sans l'envoyer.
        fabrique.admin.execute(
            "update public.push_outbox set send_at = now() - interval '2 minutes', "
            "next_attempt_at = now() - interval '2 minutes', deadline_at = now() - interval '1 minute' "
            "where id = %s",
            (identifiant,),
        )

        reponse = await appel(application(), signee())

        assert nombres(reponse) == RIEN | {"abandoned": 1}
        assert service.recues == []

    async def test_un_appel_pendant_une_passe_releve_la_file_sans_attendre(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam, Abonne())
        for _ in range(20):
            met_en_file(fabrique, sam)
        service.ouvert.clear()
        app = application()

        premiere = asyncio.create_task(appel(app, signee()))
        async with asyncio.timeout(5):
            await service.tous_occupes.wait()
            seconde = await appel(app, signee())
        service.ouvert.set()

        assert nombres(seconde) == RIEN | {"remaining": 20 - passe.TRAVAILLEURS}
        assert nombres(await premiere) == RIEN | {"sent": 20}
        assert service.simultanees_max == passe.TRAVAILLEURS
        assert len(service.recues) == 20

    async def test_ni_adresse_ni_cle_dans_le_journal(
        self,
        application: Callable[..., FastAPI],
        service: ServiceDePush,
        fabrique: Fabrique,
        sam: Personne,
        lea: Personne,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        navigateurs = Abonne(), Abonne()
        _, adresse_de_sam = abonne(fabrique, sam, navigateurs[0])
        _, adresse_de_lea = abonne(fabrique, lea, navigateurs[1])
        met_en_file(fabrique, sam)
        met_en_file(fabrique, lea)
        service.statuts |= {adresse_de_sam: 500, adresse_de_lea: 410}

        await appel(application(), signee())

        journal = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
        secrets = [adresse_de_sam, adresse_de_lea, PRIVEE]
        secrets += [cle for navigateur in navigateurs for cle in (navigateur.p256dh, navigateur.auth)]
        assert caplog.records
        assert not [secret for secret in secrets if secret in journal]


class TestLaConfiguration:
    @pytest.mark.parametrize(
        "reglages",
        [
            pytest.param(
                {"vapid_private_key": None, "vapid_public_key": None, "vapid_subject": None}, id="sans-cles"
            ),
            pytest.param({"public_base_url": None}, id="sans-origine"),
            pytest.param({"push_actif": False}, id="interrupteur-coupe"),
        ],
    )
    async def test_sans_configuration_503_et_rien_ne_part(
        self,
        application: Callable[..., FastAPI],
        service: ServiceDePush,
        fabrique: Fabrique,
        sam: Personne,
        caplog: pytest.LogCaptureFixture,
        reglages: dict[str, object],
    ) -> None:
        abonne(fabrique, sam, Abonne())
        identifiant = met_en_file(fabrique, sam)

        reponse = await appel(application(**reglages), signee())

        assert reponse.status_code == 503
        assert reponse.json()["code"] == "push_indisponible"
        assert service.recues == []
        assert ligne_de_la_file(fabrique, identifiant) == EN_FILE
        assert "push_non_configure" in caplog.text

    async def test_une_base_figee_rend_503_bien_avant_le_delai_de_la_route(
        self, application: Callable[..., FastAPI], base: Base, service: ServiceDePush
    ) -> None:
        class BaseFigee:
            """Chaque transaction de la file attend bien plus longtemps que le délai de la route."""

            @asynccontextmanager
            async def connexion(self) -> AsyncIterator[Curseur]:
                await asyncio.sleep(60)
                async with base.connexion() as curseur:
                    yield curseur

        app = application()
        app.state.base = BaseFigee()
        debut = time.monotonic()

        reponse = await appel(app, signee())

        assert reponse.status_code == 503
        assert reponse.json()["code"] == "base_indisponible"
        assert time.monotonic() - debut < push_file.RELEVE_S + 1
        assert service.recues == []


class TestLeReveil:
    """`cron_alive` : l'état du réveil par `pg_cron` (0192), relevé avant la passe."""

    @pytest.fixture(autouse=True)
    def sans_passes_du_reveil(self) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
        """Les passes du réveil de la pile locale, retirées avant et après : chaque test pose les siennes."""
        with psycopg.connect(DSN_ADMIN, autocommit=True) as admin:
            admin.execute("delete from private.push_passe")
            try:
                yield admin
            finally:
                admin.execute("delete from net._http_response where id < 0")
                admin.execute("delete from private.push_passe")

    async def test_rien_d_echu_le_reveil_est_sain(self, application: Callable[..., FastAPI]) -> None:
        reponse = await appel(application(), signee())

        assert reponse.json()["cron_alive"] is True

    async def test_une_panne_du_reveil_survit_a_la_passe_qui_vide_la_file(
        self,
        application: Callable[..., FastAPI],
        fabrique: Fabrique,
        sam: Personne,
        sans_passes_du_reveil: psycopg.Connection[tuple[object, ...]],
    ) -> None:
        abonne(fabrique, sam, Abonne())
        identifiant = met_en_file(fabrique, sam)
        fabrique.admin.execute(
            "update public.push_outbox set next_attempt_at = now() - interval '4 minutes' where id = %s",
            (identifiant,),
        )
        sans_passes_du_reveil.execute("insert into private.push_passe (statut) values ('sans_secret')")
        app = application()

        premiere = await appel(app, signee())
        seconde = await appel(app, signee())

        assert nombres(premiere) == RIEN | {"sent": 1}
        assert premiere.json()["cron_alive"] is False
        assert seconde.json()["cron_alive"] is True

    async def test_un_reveil_dont_l_appel_a_abouti_est_sain(
        self,
        application: Callable[..., FastAPI],
        fabrique: Fabrique,
        sam: Personne,
        sans_passes_du_reveil: psycopg.Connection[tuple[object, ...]],
    ) -> None:
        abonne(fabrique, sam, Abonne())
        met_en_file(fabrique, sam)
        sans_passes_du_reveil.execute("insert into net._http_response (id, status_code) values (-1, 200)")
        sans_passes_du_reveil.execute(
            "insert into private.push_passe (statut, requete_id) values ('appelee', -1)"
        )

        reponse = await appel(application(), signee())

        assert nombres(reponse) == RIEN | {"sent": 1}
        assert reponse.json()["cron_alive"] is True
