"""L'écran Notifications (R4, 0296) : les sujets, cet appareil, les heures calmes, les derniers envois."""

import hashlib
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne, SessionDeTest

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
REGLAGES = "/api/v1/me/notification-settings"
HEURES_CALMES = {"from": "22:00", "to": "08:00", "tz": "Europe/Paris", "fixed": True}
# L'ordre de l'écran (spec Foyer et réglages § 6).
TOUT_ALLUME = [
    {"subject": "fridge", "enabled": True},
    {"subject": "week", "enabled": True},
    {"subject": "budget", "enabled": True},
    {"subject": "household", "enabled": True},
]


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def abonne(fabrique: Fabrique, personne: UUID, session: SessionDeTest) -> UUID:
    adresse = f"https://push.example.test/send/{uuid4().hex}"
    ligne = fabrique.admin.execute(
        "insert into public.push_subscription"
        " (person_id, session_id, endpoint, endpoint_sha256, p256dh, auth)"
        " values (%s, %s, %s, %s, %s, %s) returning id",
        (personne, session.id, adresse, hashlib.sha256(adresse.encode()).digest(), "B" * 87, "C" * 22),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def envoi(
    fabrique: Fabrique,
    personne: UUID,
    abonnement: UUID,
    *,
    il_y_a: timedelta,
    kind: str = "test",
    etat: str = "sent",
) -> datetime:
    """Une ligne terminale de la file, finie `il_y_a` ; rend son `sent_at` (nul si elle n'est pas partie)."""
    ligne = fabrique.admin.execute(
        """
        insert into public.push_outbox
          (subscription_id, person_id, kind, state, send_at, deadline_at, sent_at, ended_at)
        values (%s, %s, %s, %s, now() - %s, now() - %s + interval '1 hour',
                case when %s = 'sent' then now() - %s end, now() - %s)
        returning sent_at
        """,
        (abonnement, personne, kind, etat, il_y_a, il_y_a, etat, il_y_a, il_y_a),
    ).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[return-value]


async def lis(client: httpx.AsyncClient, session: SessionDeTest) -> httpx.Response:
    return await client.get(REGLAGES, headers=cookie(session))


async def envois(client: httpx.AsyncClient, session: SessionDeTest, abonnement: UUID) -> httpx.Response:
    return await client.get(f"/api/v1/me/push-subscriptions/{abonnement}/deliveries", headers=cookie(session))


async def regle(
    client: httpx.AsyncClient, session: SessionDeTest, monde: str, enabled: bool
) -> httpx.Response:
    return await client.put(
        f"/api/v1/me/push-settings/{monde}", json={"enabled": enabled}, headers=cookie(session) | ECRITURE
    )


class TestLesReglages:
    async def test_sans_rien_regle_les_quatre_sujets_sont_allumes_et_la_lecture_est_conditionnelle(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        reponse = await lis(client, session)
        assert reponse.status_code == 200
        assert reponse.json() == {
            "subjects": TOUT_ALLUME,
            "devices": {"activated": 0, "this_device": {"subscribed": False, "subscription_id": None}},
            "quiet_hours": HEURES_CALMES,
            "kitchen_always": True,
        }
        etag = reponse.headers["etag"]
        assert (
            await client.get(REGLAGES, headers=cookie(session) | {"If-None-Match": etag})
        ).status_code == 304

    async def test_couper_un_sujet_change_le_sien_et_jamais_celui_de_l_autre(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        lea = fabrique.personne(sam.foyer_id)
        chez_sam, chez_lea = fabrique.session(sam.id), fabrique.session(lea.id)
        avant = (await lis(client, chez_sam)).headers["etag"]
        assert (await regle(client, chez_sam, "budget", False)).status_code == 200
        apres = await lis(client, chez_sam)
        assert apres.json()["subjects"][2] == {"subject": "budget", "enabled": False}
        assert apres.headers["etag"] != avant
        assert (await lis(client, chez_lea)).json()["subjects"] == TOUT_ALLUME

    async def test_cet_appareil_est_celui_de_la_session_et_les_autres_comptent(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        telephone, ordinateur, tablette = (fabrique.session(sam.id) for _ in range(3))
        abonnement = abonne(fabrique, sam.id, telephone)
        abonne(fabrique, sam.id, ordinateur)
        lea = fabrique.personne(sam.foyer_id)
        abonne(fabrique, lea.id, fabrique.session(lea.id))

        assert (await lis(client, telephone)).json()["devices"] == {
            "activated": 2,
            "this_device": {"subscribed": True, "subscription_id": str(abonnement)},
        }
        assert (await lis(client, tablette)).json()["devices"] == {
            "activated": 2,
            "this_device": {"subscribed": False, "subscription_id": None},
        }

    async def test_l_abonnement_d_une_session_echue_ne_compte_plus(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        # Une session échue n'a pas de `revoked_at` : son abonnement reste jusqu'à la purge, sans rien
        # recevoir.
        abonne(fabrique, sam.id, fabrique.session(sam.id, echeance_dans=timedelta(seconds=-1)))
        reponse = await lis(client, fabrique.session(sam.id))
        assert reponse.json()["devices"]["activated"] == 0

    async def test_une_personne_partie_du_foyer_lit_ses_notifications(
        self, client: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        partie = fabrique.compte()
        reponse = await lis(client, fabrique.session(partie))
        assert reponse.status_code == 200
        assert reponse.json()["subjects"] == TOUT_ALLUME

    async def test_sans_session_rien(self, client: httpx.AsyncClient) -> None:
        assert (await client.get(REGLAGES)).status_code == 401


class TestRegler:
    @pytest.mark.parametrize("monde", ["budget", "fridge", "week", "household"])
    async def test_les_quatre_sujets_se_reglent_meme_sans_notification_livree(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, monde: str
    ) -> None:
        session = fabrique.session(sam.id)
        reponse = await regle(client, session, monde, False)
        assert reponse.status_code == 200
        corps = reponse.json()
        assert (corps["world"], corps["enabled"]) == (monde, False)
        # Aucune carte de « Réglages » ne montre un sujet : le morceau est vide.
        assert corps["patch"]["cards"] == {}
        assert datetime.fromisoformat(corps["patch"]["server_now"]).tzinfo is not None
        sujets = (await lis(client, session)).json()["subjects"]
        assert {"subject": monde, "enabled": False} in sujets


class TestLesDerniersEnvois:
    async def test_l_essai_apparait_avec_son_sujet_et_sans_texte(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        abonnement = abonne(fabrique, sam.id, session)
        parti = envoi(fabrique, sam.id, abonnement, il_y_a=timedelta(hours=1))
        reponse = await envois(client, session, abonnement)
        assert reponse.status_code == 200
        [item] = reponse.json()["items"]
        assert item.keys() == {"sent_at", "subject"}
        assert (datetime.fromisoformat(item["sent_at"]), item["subject"]) == (parti, "test")
        etag = reponse.headers["etag"]
        deja_vue = await client.get(
            f"/api/v1/me/push-subscriptions/{abonnement}/deliveries",
            headers=cookie(session) | {"If-None-Match": etag},
        )
        assert deja_vue.status_code == 304

    async def test_seuls_les_envois_reussis_des_trois_derniers_jours_de_cet_appareil_le_plus_recent_d_abord(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        abonnement = abonne(fabrique, sam.id, session)
        autre_appareil = abonne(fabrique, sam.id, fabrique.session(sam.id))
        ancien = envoi(fabrique, sam.id, abonnement, il_y_a=timedelta(days=2, hours=23))
        recent = envoi(fabrique, sam.id, abonnement, il_y_a=timedelta(minutes=5))
        envoi(fabrique, sam.id, abonnement, il_y_a=timedelta(days=3, minutes=1))
        envoi(fabrique, sam.id, abonnement, il_y_a=timedelta(hours=2), etat="abandoned")
        envoi(fabrique, sam.id, abonnement, il_y_a=timedelta(hours=3), etat="dropped")
        envoi(fabrique, sam.id, autre_appareil, il_y_a=timedelta(hours=1))
        items = (await envois(client, session, abonnement)).json()["items"]
        assert [datetime.fromisoformat(item["sent_at"]) for item in items] == [recent, ancien]

    async def test_un_type_que_le_registre_ne_connait_plus_n_est_pas_rendu(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        abonnement = abonne(fabrique, sam.id, session)
        envoi(fabrique, sam.id, abonnement, il_y_a=timedelta(hours=1), kind="type_retire")
        assert (await envois(client, session, abonnement)).json() == {"items": []}

    async def test_au_plus_cinquante_envois(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        abonnement = abonne(fabrique, sam.id, session)
        for minutes in range(51):
            envoi(fabrique, sam.id, abonnement, il_y_a=timedelta(minutes=minutes))
        assert len((await envois(client, session, abonnement)).json()["items"]) == 50

    async def test_l_appareil_d_une_autre_personne_ou_inconnu_est_introuvable(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        lea = fabrique.personne(sam.foyer_id)
        chez_lea = abonne(fabrique, lea.id, fabrique.session(lea.id))
        envoi(fabrique, lea.id, chez_lea, il_y_a=timedelta(hours=1))
        session = fabrique.session(sam.id)
        for abonnement in (chez_lea, uuid4()):
            reponse = await envois(client, session, abonnement)
            assert reponse.status_code == 404
            assert reponse.json()["code"] == "abonnement_push_introuvable"
            assert str(abonnement) not in reponse.text

    async def test_une_personne_partie_du_foyer_lit_les_siens(
        self, client: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        partie = fabrique.compte()
        session = fabrique.session(partie)
        abonnement = abonne(fabrique, partie, session)
        envoi(fabrique, partie, abonnement, il_y_a=timedelta(hours=1))
        reponse = await envois(client, session, abonnement)
        assert reponse.status_code == 200
        assert [item["subject"] for item in reponse.json()["items"]] == ["test"]
