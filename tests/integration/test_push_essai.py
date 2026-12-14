"""`POST /api/v1/me/push-subscriptions/{id}/test-notifications` : un essai, 5 par heure et par personne."""

import logging
import math
import time
from collections.abc import AsyncIterator, Callable
from uuid import UUID, uuid4

import httpx
import pytest
from _abonne import Abonne
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne, SessionDeTest
from _vapid import paire_vapid
from fastapi import FastAPI
from test_push_interne import ServiceDePush

from popote_api.infra.db import Base
from popote_api.infra.push_file import FilePush

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
ABONNEMENTS = "/api/v1/me/push-subscriptions"
PRIVEE, PUBLIQUE = paire_vapid()
CONFIGURE: dict[str, object] = {
    "vapid_private_key": PRIVEE,
    "vapid_public_key": PUBLIQUE,
    "vapid_subject": "mailto:essai@notre-popote.test",
    "public_base_url": "http://localhost:5173",
}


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


def ecriture(session: SessionDeTest, cle: str | None = None) -> dict[str, str]:
    return cookie(session) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'}


async def abonne(app: FastAPI, session: SessionDeTest, navigateur: Abonne) -> tuple[UUID, str]:
    """L'appareil de `session` s'abonne par l'API : l'identifiant de l'abonnement et son adresse."""
    adresse = f"https://fcm.googleapis.com/fcm/send/{uuid4().hex}"
    corps = {"endpoint": adresse, "keys": {"p256dh": navigateur.p256dh, "auth": navigateur.auth}}
    async with client_de(app) as client:
        reponse = await client.post(ABONNEMENTS, json=corps, headers=ecriture(session))
    assert reponse.status_code == 201, reponse.text
    return UUID(reponse.json()["id"]), adresse


async def essaie(
    app: FastAPI, session: SessionDeTest, abonnement: UUID | str, entetes: dict[str, str] | None = None
) -> httpx.Response:
    async with client_de(app) as client:
        return await client.post(
            f"{ABONNEMENTS}/{abonnement}/test-notifications",
            headers=ecriture(session) if entetes is None else entetes,
        )


def essais_en_file(fabrique: Fabrique, abonnement: UUID) -> list[tuple[object, ...]]:
    return fabrique.admin.execute(
        "select kind, state from public.push_outbox where subscription_id = %s", (abonnement,)
    ).fetchall()


def essais_comptes(fabrique: Fabrique, personne: Personne) -> int:
    ligne = fabrique.admin.execute(
        "select count(*) from public.push_essai where person_id = %s", (personne.id,)
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])


def compte_deja(fabrique: Fabrique, personne: Personne, essais: int, il_y_a: str) -> None:
    fabrique.admin.execute(
        "insert into public.push_essai (person_id, essaye_le)"
        " select %s, now() - %s::interval from generate_series(1, %s)",
        (personne.id, il_y_a, essais),
    )


class TestLEssai:
    async def test_il_part_vers_cet_abonne_seulement_et_tout_de_suite(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        ici, ailleurs = fabrique.session(sam.id), fabrique.session(sam.id)
        abonnement, adresse = await abonne(app, ici, Abonne())
        autre_appareil, _ = await abonne(app, ailleurs, Abonne())

        reponse = await essaie(app, ailleurs, abonnement)

        assert reponse.status_code == 202
        assert reponse.json() == {"state": "queued"}
        assert essais_en_file(fabrique, abonnement) == [("test", "sent")]
        assert essais_en_file(fabrique, autre_appareil) == []
        assert service.recues == [adresse]
        assert essais_comptes(fabrique, sam) == 1

    async def test_l_abonnement_d_un_autre_est_introuvable_et_rien_n_est_compte(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        lea = fabrique.personne(fabrique.foyer())
        abonnement, _ = await abonne(app, fabrique.session(lea.id), Abonne())

        reponse = await essaie(app, fabrique.session(sam.id), abonnement)

        assert reponse.status_code == 404
        assert reponse.json()["code"] == "abonnement_push_introuvable"
        assert essais_en_file(fabrique, abonnement) == []
        assert essais_comptes(fabrique, sam) == essais_comptes(fabrique, lea) == 0
        assert service.recues == []

    async def test_un_abonnement_inconnu_est_introuvable(
        self, application: Callable[..., FastAPI], fabrique: Fabrique, sam: Personne
    ) -> None:
        reponse = await essaie(application(), fabrique.session(sam.id), uuid4())
        assert reponse.status_code == 404
        assert reponse.json()["code"] == "abonnement_push_introuvable"

    async def test_un_identifiant_mal_forme_est_un_422(
        self, application: Callable[..., FastAPI], fabrique: Fabrique, sam: Personne
    ) -> None:
        assert (await essaie(application(), fabrique.session(sam.id), "pas-un-uuid")).status_code == 422


class TestLeQuota:
    async def test_le_sixieme_de_l_heure_est_refuse_avec_l_attente_exacte(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        session = fabrique.session(sam.id)
        abonnement, _ = await abonne(app, session, Abonne())
        debut = time.monotonic()
        for _ in range(5):
            assert (await essaie(app, session, abonnement)).status_code == 202

        reponse = await essaie(app, session, abonnement)
        ecoule = time.monotonic() - debut

        assert reponse.status_code == 429
        assert reponse.json()["code"] == "quota_notifications_essai"
        # Le plus ancien des cinq libère sa place une heure après lui, moins le temps écoulé depuis : la borne
        # suit la mesure, car une CI chargée met plus d'une seconde à jouer les six essais.
        assert 3600 - math.ceil(ecoule) <= int(reponse.headers["Retry-After"]) <= 3600
        assert len(essais_en_file(fabrique, abonnement)) == 5
        assert len(service.recues) == 5
        assert essais_comptes(fabrique, sam) == 5

    async def test_l_attente_est_celle_que_rend_la_base(
        self, application: Callable[..., FastAPI], fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        session = fabrique.session(sam.id)
        abonnement, _ = await abonne(app, session, Abonne())
        compte_deja(fabrique, sam, 5, "20 minutes")

        reponse = await essaie(app, session, abonnement)

        assert reponse.status_code == 429
        assert 2399 <= int(reponse.headers["Retry-After"]) <= 2400

    async def test_un_essai_de_plus_d_une_heure_ne_compte_plus(
        self, application: Callable[..., FastAPI], fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        session = fabrique.session(sam.id)
        abonnement, _ = await abonne(app, session, Abonne())
        compte_deja(fabrique, sam, 5, "61 minutes")

        assert (await essaie(app, session, abonnement)).status_code == 202

    async def test_se_desabonner_puis_se_reabonner_ne_remet_pas_le_compteur_a_zero(
        self, application: Callable[..., FastAPI], fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        session = fabrique.session(sam.id)
        ancien, _ = await abonne(app, session, Abonne())
        compte_deja(fabrique, sam, 5, "10 minutes")
        async with client_de(app) as client:
            retrait = await client.delete(f"{ABONNEMENTS}/{ancien}", headers=cookie(session) | ECRITURE)
        assert retrait.status_code == 204
        nouveau, _ = await abonne(app, session, Abonne())

        reponse = await essaie(app, session, nouveau)

        assert reponse.status_code == 429
        assert essais_en_file(fabrique, nouveau) == []


class TestLIdempotence:
    async def test_un_rejeu_rend_le_meme_202_sans_second_essai(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        session = fabrique.session(sam.id)
        abonnement, _ = await abonne(app, session, Abonne())
        entetes = ecriture(session)

        premiere = await essaie(app, session, abonnement, entetes)
        seconde = await essaie(app, session, abonnement, entetes)

        assert (
            (premiere.status_code, premiere.json())
            == (seconde.status_code, seconde.json())
            == (
                202,
                {"state": "queued"},
            )
        )
        assert len(essais_en_file(fabrique, abonnement)) == 1
        assert essais_comptes(fabrique, sam) == 1
        assert len(service.recues) == 1

    async def test_sans_cle_d_idempotence_c_est_un_400(
        self, application: Callable[..., FastAPI], fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        session = fabrique.session(sam.id)
        abonnement, _ = await abonne(app, session, Abonne())

        reponse = await essaie(app, session, abonnement, cookie(session) | ECRITURE)

        assert reponse.status_code == 400
        assert essais_en_file(fabrique, abonnement) == []


class TestSansEnvoiPossible:
    @pytest.mark.parametrize(
        "reglages",
        [
            pytest.param({"vapid_private_key": None, "vapid_public_key": None}, id="sans-cles"),
            pytest.param({"push_actif": False}, id="interrupteur-coupe"),
        ],
    )
    async def test_503_et_rien_n_est_mis_en_file_ni_compte(
        self,
        application: Callable[..., FastAPI],
        service: ServiceDePush,
        fabrique: Fabrique,
        sam: Personne,
        reglages: dict[str, object],
    ) -> None:
        session = fabrique.session(sam.id)
        abonnement, _ = await abonne(application(), session, Abonne())

        reponse = await essaie(application(**reglages), session, abonnement)

        assert reponse.status_code == 503
        assert reponse.json()["code"] == "push_indisponible"
        assert essais_en_file(fabrique, abonnement) == []
        assert essais_comptes(fabrique, sam) == 0
        assert service.recues == []


class TestApresLaReponse:
    async def test_une_panne_de_la_passe_ne_change_pas_la_reponse_et_l_essai_reste_en_file(
        self,
        application: Callable[..., FastAPI],
        service: ServiceDePush,
        fabrique: Fabrique,
        sam: Personne,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        app = application()
        session = fabrique.session(sam.id)
        abonnement, adresse = await abonne(app, session, Abonne())

        async def en_panne(self: FilePush, limite: int) -> None:
            raise RuntimeError(adresse)

        monkeypatch.setattr(FilePush, "prend", en_panne)
        caplog.set_level(logging.DEBUG)

        reponse = await essaie(app, session, abonnement)

        assert reponse.status_code == 202
        assert essais_en_file(fabrique, abonnement) == [("test", "queued")]
        assert service.recues == []
        assert "RuntimeError" in caplog.text
        assert adresse not in caplog.text

    async def test_une_passe_deja_en_cours_fait_le_travail(
        self, application: Callable[..., FastAPI], service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        app = application()
        session = fabrique.session(sam.id)
        abonnement, _ = await abonne(app, session, Abonne())

        async with app.state.passe_push:
            reponse = await essaie(app, session, abonnement)

        assert reponse.status_code == 202
        assert essais_en_file(fabrique, abonnement) == [("test", "queued")]
        assert service.recues == []
