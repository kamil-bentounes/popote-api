"""Chiffrer, signer et envoyer : contre un faux service local, jamais le réseau."""

import asyncio
import base64
import json
import logging
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import http_ece
import httpx
import pytest
from _vapid import paire_vapid
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from faux_service_push import FauxService
from py_vapid import Vapid02

from popote_api.push import envoi
from popote_api.push.charge import charge_utile
from popote_api.push.envoi import Issue, Resultat, classe, delai_de_reprise, en_tetes, envoie, nouveau_client
from popote_api.push.types import DEFINITIONS, TypeDePush

ESSAI = DEFINITIONS[TypeDePush.ESSAI]
SUJET = "mailto:essai@notre-popote.test"
ORIGINE = "https://notre-popote.fr"
PRIVEE, PUBLIQUE = paire_vapid()


def b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).decode().rstrip("=")


def decode(texte: str) -> bytes:
    return base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))


class Abonne:
    """Un navigateur de test : sa clé, son secret d'authentification, ce qu'il remet au serveur."""

    def __init__(self) -> None:
        self.cle = ec.generate_private_key(ec.SECP256R1())
        point = self.cle.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self.p256dh = b64(point)
        self.secret = os.urandom(16)
        self.auth = b64(self.secret)

    def dechiffre(self, corps: bytes) -> bytes:
        clair: bytes = http_ece.decrypt(
            corps, private_key=self.cle, auth_secret=self.secret, version="aes128gcm"
        )
        return clair


@pytest.fixture
def abonne() -> Abonne:
    return Abonne()


@pytest.fixture
def vapid() -> Vapid02:
    return Vapid02.from_raw(PRIVEE.encode())


@pytest.fixture
def service() -> Iterator[FauxService]:
    with FauxService() as faux:
        yield faux


async def envoie_a(
    service: FauxService, abonne: Abonne, vapid: Vapid02, *, ttl_s: int = 300, adresse: str | None = None
) -> Resultat:
    async with nouveau_client() as client:
        return await envoie(
            client,
            adresse=adresse or service.adresse(),
            p256dh=abonne.p256dh,
            auth=abonne.auth,
            ttl_s=ttl_s,
            charge=charge_utile(ESSAI, ORIGINE),
            definition=ESSAI,
            vapid=vapid,
            sujet=SUJET,
            hotes_de_test={service.hote()},
        )


def jeton_verifie(autorisation: str) -> dict[str, Any]:
    """Vérifie la signature ES256 du jeton VAPID avec la clé publique ; rend ses revendications."""
    assert autorisation.startswith("vapid t=")
    jeton = autorisation.removeprefix("vapid t=").split(",")[0]
    entete, revendications, signature = jeton.split(".")
    brut = decode(signature)
    assert len(brut) == 64
    publique = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode(PUBLIQUE))
    publique.verify(
        encode_dss_signature(int.from_bytes(brut[:32], "big"), int.from_bytes(brut[32:], "big")),
        f"{entete}.{revendications}".encode(),
        ec.ECDSA(hashes.SHA256()),
    )
    assert json.loads(decode(entete)) == {"typ": "JWT", "alg": "ES256"}
    claims: dict[str, Any] = json.loads(decode(revendications))
    return claims


class TestChiffrement:
    def test_aller_retour(self, abonne: Abonne) -> None:
        charge = charge_utile(ESSAI, ORIGINE)
        assert abonne.dechiffre(envoi.chiffre(charge, abonne.p256dh, abonne.auth)) == charge

    def test_deux_chiffrements_du_meme_message_different(self, abonne: Abonne) -> None:
        charge = charge_utile(ESSAI, ORIGINE)
        assert envoi.chiffre(charge, abonne.p256dh, abonne.auth) != envoi.chiffre(
            charge, abonne.p256dh, abonne.auth
        )


class TestEnvoi:
    async def test_un_201_est_envoye_avec_les_bons_en_tetes_et_un_jeton_qui_se_verifie(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02
    ) -> None:
        resultat = await envoie_a(service, abonne, vapid, ttl_s=123)
        assert resultat == Resultat(Issue.ENVOYE, 201)
        (requete,) = service.requetes
        assert requete.en_tetes["ttl"] == "123"
        assert requete.en_tetes["urgency"] == "normal"
        assert requete.en_tetes["content-encoding"] == "aes128gcm"
        assert requete.en_tetes["content-type"] == "application/octet-stream"
        revendications = jeton_verifie(requete.en_tetes["authorization"])
        assert revendications["aud"] == f"http://{service.hote()}"
        assert revendications["sub"] == SUJET
        assert time.time() < revendications["exp"] <= time.time() + 24 * 3600
        assert json.loads(abonne.dechiffre(requete.corps)) == json.loads(charge_utile(ESSAI, ORIGINE))

    @pytest.mark.parametrize("statut", [200, 202, 204])
    async def test_seul_201_est_envoye(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, statut: int
    ) -> None:
        service.statut = statut
        assert await envoie_a(service, abonne, vapid) == Resultat(Issue.REFUSE, statut)

    @pytest.mark.parametrize("statut", [404, 410])
    async def test_un_abonnement_disparu_est_expire(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, statut: int
    ) -> None:
        service.statut = statut
        assert (await envoie_a(service, abonne, vapid)).issue is Issue.EXPIRE

    @pytest.mark.parametrize("statut", [400, 401, 403, 413, 422])
    async def test_un_refus_du_service_est_definitif(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, statut: int
    ) -> None:
        service.statut = statut
        assert await envoie_a(service, abonne, vapid) == Resultat(Issue.REFUSE, statut)

    @pytest.mark.parametrize("statut", [429, 500, 502, 503])
    async def test_une_panne_du_service_est_a_reessayer(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, statut: int
    ) -> None:
        service.statut = statut
        assert (await envoie_a(service, abonne, vapid)).issue is Issue.A_REESSAYER

    async def test_retry_after_en_secondes(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02
    ) -> None:
        service.statut, service.en_tetes_de_reponse = 429, {"Retry-After": "120"}
        assert await envoie_a(service, abonne, vapid) == Resultat(Issue.A_REESSAYER, 429, 120)

    async def test_le_ttl_est_celui_qu_on_passe_et_non_la_duree_du_type(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02
    ) -> None:
        await envoie_a(service, abonne, vapid, ttl_s=17)
        await envoie_a(service, abonne, vapid, ttl_s=0)
        assert [r.en_tetes["ttl"] for r in service.requetes] == ["17", "1"]
        assert ESSAI.ttl_s not in (17, 1)

    async def test_une_redirection_n_est_pas_suivie(self, abonne: Abonne, vapid: Vapid02) -> None:
        with FauxService() as ailleurs, FauxService(redirige_vers=ailleurs) as service:
            resultat = await envoie_a(service, abonne, vapid)
            assert resultat == Resultat(Issue.REFUSE, 302)
            assert len(service.requetes) == 1
            assert ailleurs.requetes == []

    async def test_un_proxy_de_l_environnement_est_ignore(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with FauxService() as espion:
            for nom in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
                monkeypatch.setenv(nom, f"http://{espion.hote()}")
            monkeypatch.delenv("NO_PROXY", raising=False)
            monkeypatch.delenv("no_proxy", raising=False)
            assert (await envoie_a(service, abonne, vapid)).issue is Issue.ENVOYE
            assert espion.requetes == []
            assert len(service.requetes) == 1


class TestClient:
    def test_le_client_ne_suit_aucune_redirection_et_ignore_l_environnement(self) -> None:
        client = nouveau_client()
        assert client.follow_redirects is False
        assert client.trust_env is False


class TestDelais:
    async def test_une_annulation_n_est_pas_avalee(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02
    ) -> None:
        service.dort_s = 3.0
        tache = asyncio.create_task(envoie_a(service, abonne, vapid))
        await asyncio.sleep(0.3)
        tache.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tache

    async def test_un_service_qui_dort_est_a_reessayer_sans_attendre_sa_reponse(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(envoi, "DELAI_MURAL_S", 0.4)
        service.dort_s = 3.0
        debut = time.monotonic()
        assert await envoie_a(service, abonne, vapid) == Resultat(Issue.A_REESSAYER, None)
        assert time.monotonic() - debut < 2.0

    async def test_un_service_qui_distille_sa_reponse_est_coupe_au_delai_total(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(envoi, "DELAI_MURAL_S", 0.5)
        service.goutte_a_goutte_s = 0.1  # chaque phase est bien sous les 5 s d'`httpx`, le total dépasse 4 s
        debut = time.monotonic()
        assert await envoie_a(service, abonne, vapid) == Resultat(Issue.A_REESSAYER, None)
        assert time.monotonic() - debut < 2.0

    async def test_les_delais_reels_sont_ceux_du_plan(self) -> None:
        assert envoi.DELAI_MURAL_S == 8.0
        assert envoi.DELAI.read == 5.0 and envoi.DELAI.connect == 3.0

    async def test_le_corps_de_la_reponse_n_est_jamais_lu(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def interdit(*_: object, **__: object) -> None:
            pytest.fail("le corps de la réponse a été lu")

        for nom in ("aread", "aiter_bytes", "aiter_raw", "aiter_text", "aiter_lines"):
            monkeypatch.setattr(httpx.Response, nom, interdit)
        service.corps_enorme = True
        debut = time.monotonic()
        assert (await envoie_a(service, abonne, vapid)).issue is Issue.ENVOYE
        assert time.monotonic() - debut < 2.0


@pytest.fixture
def journal_isole() -> Iterator[None]:
    """`journal.configure()` touche la racine et quelques loggers : tout est rendu comme on l'a trouvé."""
    racine = logging.getLogger()
    noms = ("httpx", "httpcore", "uvicorn", "uvicorn.error", "uvicorn.access")
    avant = (racine.level, list(racine.handlers), {n: logging.getLogger(n).level for n in noms})
    desactive = logging.getLogger("uvicorn.access").disabled
    yield
    racine.setLevel(avant[0])
    racine.handlers[:] = avant[1]
    for nom, niveau in avant[2].items():
        logging.getLogger(nom).setLevel(niveau)
    logging.getLogger("uvicorn.access").disabled = desactive


class TestAucuneFuite:
    async def test_une_panne_reseau_est_un_resultat_et_ne_cite_rien(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        adresse = service.adresse("/push/secret-abcdefghijklmnop")
        port_ferme = FauxService()
        with port_ferme:
            pass
        resultat = await envoie_a(
            port_ferme, abonne, vapid, adresse=port_ferme.adresse("/push/secret-abcdefghijklm")
        )
        assert resultat == Resultat(Issue.A_REESSAYER, None)
        assert "secret-abcdefghijklm" not in str(resultat) + repr(resultat)
        texte = "\n".join(r.getMessage() + (r.exc_text or "") for r in caplog.records)
        assert "secret-abcdefghijklm" not in texte and abonne.p256dh not in texte and abonne.auth not in texte
        assert adresse not in texte

    async def test_l_adresse_et_les_cles_ne_sont_dans_aucun_journal_apres_un_envoi(
        self,
        service: FauxService,
        abonne: Abonne,
        vapid: Vapid02,
        caplog: pytest.LogCaptureFixture,
        journal_isole: None,
    ) -> None:
        from popote_api import journal

        journal.configure()
        caplog.set_level(logging.DEBUG)
        await envoie_a(service, abonne, vapid)
        service.statut = 500
        await envoie_a(service, abonne, vapid)
        texte = "\n".join(r.getMessage() + (r.exc_text or "") for r in caplog.records)
        for secret in (service.adresse(), abonne.p256dh, abonne.auth, "/push/abcdefghijklmnop"):
            assert secret not in texte
        assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
        assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING


class TestAdresseEtCles:
    async def test_une_adresse_hors_liste_blanche_est_refusee_sans_requete(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02
    ) -> None:
        for adresse in ("https://evil.test/push/abcdefghijklmnop", "http://127.0.0.1:1/x/abcdefghijklmnop"):
            resultat = await envoie_a(service, abonne, vapid, adresse=adresse)
            assert resultat == Resultat(Issue.REFUSE, None)
        assert service.requetes == []

    async def test_un_hote_de_test_non_declare_est_refuse(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02
    ) -> None:
        async with nouveau_client() as client:
            resultat = await envoie(
                client,
                adresse=service.adresse(),
                p256dh=abonne.p256dh,
                auth=abonne.auth,
                ttl_s=300,
                charge=b"{}",
                definition=ESSAI,
                vapid=vapid,
                sujet=SUJET,
            )
        assert resultat == Resultat(Issue.REFUSE, None)
        assert service.requetes == []

    @pytest.mark.parametrize(
        ("p256dh", "auth"),
        [
            ("A" * 87, None),  # hors courbe
            ("pas-une-cle", None),
            ("", None),
            (None, "A" * 21),
            (None, "A" * 23),
            (None, "!" * 22),
        ],
    )
    async def test_des_cles_inexploitables_sont_invalides_sans_requete_ni_exception(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, p256dh: str | None, auth: str | None
    ) -> None:
        async with nouveau_client() as client:
            resultat = await envoie(
                client,
                adresse=service.adresse(),
                p256dh=p256dh if p256dh is not None else abonne.p256dh,
                auth=auth if auth is not None else abonne.auth,
                ttl_s=300,
                charge=b"{}",
                definition=ESSAI,
                vapid=vapid,
                sujet=SUJET,
                hotes_de_test={service.hote()},
            )
        assert resultat == Resultat(Issue.INVALIDE, None)
        assert service.requetes == []

    async def test_une_signature_qui_echoue_est_une_panne_interne_et_non_une_cle_invalide(
        self, service: FauxService, abonne: Abonne, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def casse(*_: object, **__: object) -> dict[str, str]:
            msg = "signature impossible"
            raise RuntimeError(msg)

        monkeypatch.setattr(vapid, "sign", casse)
        assert await envoie_a(service, abonne, vapid) == Resultat(Issue.PANNE_INTERNE, None)
        assert service.requetes == []


class TestEnTetes:
    @pytest.mark.parametrize(
        ("adresse", "attendu"),
        [
            ("https://FCM.googleapis.com:443/x/abcdefghij", "https://fcm.googleapis.com"),
            (
                "https://updates.push.services.mozilla.com/wpush/v2/abc",
                "https://updates.push.services.mozilla.com",
            ),
            ("http://127.0.0.1:9911/x/abcdefghij", "http://127.0.0.1:9911"),
        ],
    )
    def test_l_audience_est_l_origine_normalisee(self, vapid: Vapid02, adresse: str, attendu: str) -> None:
        autorisation = en_tetes(adresse, 60, ESSAI, vapid, SUJET)["Authorization"]
        assert jeton_verifie(autorisation)["aud"] == attendu


class TestReprise:
    MAINTENANT = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)

    @pytest.mark.parametrize(
        ("valeur", "attendu"),
        [
            ("120", 120),
            ("0", 0),
            ("999999", 86400),
            ("9" * 5000, 86400),  # `int` refuserait plus de 4300 chiffres
            ("0" * 5000, 86400),
            (None, None),
            ("", None),
            ("bientôt", None),
            ("-5", None),
            ("1.5", None),
            ("١٢٣", None),  # chiffres arabes : pas un entier ASCII
            (format_datetime(MAINTENANT + timedelta(seconds=90), usegmt=True), 90),
            (format_datetime(MAINTENANT - timedelta(hours=1), usegmt=True), 0),
            (format_datetime(MAINTENANT + timedelta(days=30), usegmt=True), 86400),
        ],
    )
    def test_retry_after(self, valeur: str | None, attendu: int | None) -> None:
        assert delai_de_reprise(valeur, self.MAINTENANT) == attendu

    @pytest.mark.parametrize(
        ("statut", "issue"),
        [
            (201, Issue.ENVOYE),
            (404, Issue.EXPIRE),
            (410, Issue.EXPIRE),
            (429, Issue.A_REESSAYER),
            (500, Issue.A_REESSAYER),
            (599, Issue.A_REESSAYER),
            (301, Issue.REFUSE),
            (400, Issue.REFUSE),
            (600, Issue.REFUSE),
        ],
    )
    def test_classement_des_statuts(self, statut: int, issue: Issue) -> None:
        assert classe(statut, None, self.MAINTENANT).issue is issue
