"""0.4bis S10b : les avis de sécurité par mail, de bout en bout, contre la base locale.

Données inventées. La boîte de test garde les messages en mémoire : aucun mail ne part. Trois événements
préviennent la personne (connexion par code sur un compte qui a une clé, clé ajoutée, clé retirée) ; l'avis
part après la réponse, donc après la validation de la transaction, et son échec ne change rien.
"""

# ruff: noqa: F811

import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from _client import cookie
from _fabrique import Fabrique
from test_connexion import Banc as BancDeCode
from test_connexion import banc_avec, comptes  # noqa: F401
from test_connexion_par_cle import BancDeConnexion
from test_enregistrement_de_cle import DEFIS, authentificateur
from test_enregistrement_de_cle import Banc as BancDEnregistrement
from test_gestion_des_cles import ECRITURE

from popote_api.api import cles as cles_api
from popote_api.infra import mails_textes as textes
from popote_api.infra.db import Base
from popote_api.infra.mails import BoiteDeTest, GenreDAvis, MessageAvis
from popote_api.security import avis

pytestmark = pytest.mark.integration

POIVRE = "p" * 32
CLES = "/api/v1/me/passkeys"
CHROME_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36 MarqueDeTestUnique"
)
IP_DU_TEST = "203.0.113.77"


def boite(app: Any) -> BoiteDeTest:
    mails = app.state.mails
    assert isinstance(mails, BoiteDeTest)
    return mails


def assert_texte_de_l_avis(message: MessageAvis, debut: str) -> None:
    texte = textes.texte_de_l_avis(message)
    assert texte.startswith(debut)
    assert "Appareil : Chrome sur Windows" in texte


def adresse_de(fabrique: Fabrique, personne: Any) -> str:
    ligne = fabrique.admin.execute("select email from auth.users where id = %s", (personne,)).fetchone()
    assert ligne is not None
    return str(ligne[0])


@pytest.fixture
async def banc(
    base: Base, fabrique: Fabrique, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[BancDeConnexion]:
    enregistrement = BancDEnregistrement(
        base, fabrique, monkeypatch, identity_pepper=POIVRE, mail_provider="local"
    )
    banc = BancDeConnexion(enregistrement)
    yield banc
    admin = fabrique.admin
    admin.execute(
        "delete from public.security_event where person_id = any(%s) or ip_hash = %s",
        (enregistrement.personnes, banc.empreintes.cle_ip_requise(banc.ip)),
    )
    admin.execute(
        "delete from public.login_throttle where key = %s", (banc.empreintes.cle_ip_requise(banc.ip),)
    )


def entetes_avec_agent(banc: BancDeConnexion) -> dict[str, str]:
    return banc.enregistrement.entetes() | {"User-Agent": CHROME_WINDOWS}


async def ajoute_une_cle(banc: BancDeConnexion, **plus: str) -> httpx.Response:
    enregistrement = banc.enregistrement
    options = await enregistrement.options()

    credential = authentificateur().cree(options)
    return await enregistrement.enregistre(credential, entetes=entetes_avec_agent(banc) | plus, nom="Ma clé")


# ── Clé ajoutée ──────────────────────────────────────────────────────────────


async def test_une_cle_ajoutee_envoie_un_avis_pour_la_personne_et_son_appareil(banc: BancDeConnexion) -> None:
    reponse = await ajoute_une_cle(banc)
    assert reponse.status_code == 201, reponse.text
    (message,) = boite(banc.app).avis
    assert message.genre is GenreDAvis.cle_ajoutee
    assert message.destinataire == adresse_de(banc.fabrique, banc.moi.id)
    assert_texte_de_l_avis(message, "Une clé d'accès vient d'être ajoutée")


async def test_une_cle_refusee_n_envoie_aucun_avis(banc: BancDeConnexion) -> None:
    enregistrement = banc.enregistrement
    credential = authentificateur().cree(await enregistrement.options())
    enregistrement.vieillit_la_preuve(timedelta(seconds=600))
    reponse = await enregistrement.enregistre(credential, entetes=entetes_avec_agent(banc))
    assert reponse.status_code == 403
    assert boite(banc.app).avis == []


async def test_une_cle_refusee_parce_que_le_plafond_est_atteint_n_envoie_aucun_avis(
    banc: BancDeConnexion,
) -> None:
    enregistrement = banc.enregistrement
    credential = authentificateur().cree(await enregistrement.options())
    for _ in range(10):  # le plafond est atteint entre le défi et l'écriture
        banc.fabrique.cle(banc.moi.id)
    reponse = await enregistrement.enregistre(credential, entetes=entetes_avec_agent(banc))
    assert reponse.status_code == 409
    assert boite(banc.app).avis == []


async def test_le_rejeu_d_une_cle_deja_enregistree_n_envoie_pas_un_second_avis(banc: BancDeConnexion) -> None:
    enregistrement = banc.enregistrement
    options = await enregistrement.options()

    credential = authentificateur().cree(options)
    cle = str(uuid4())
    premier = await enregistrement.enregistre(credential, cle=cle, nom="Ma clé")
    rejeu = await enregistrement.enregistre(credential, cle=cle, nom="Ma clé")
    assert premier.status_code == rejeu.status_code == 201
    assert len(boite(banc.app).avis) == 1


# ── Clé retirée ──────────────────────────────────────────────────────────────


async def test_une_cle_retiree_envoie_un_avis(banc: BancDeConnexion) -> None:
    cle = banc.fabrique.cle(banc.moi.id)
    reponse = await banc.client().delete(
        f"{CLES}/{cle}",
        headers=cookie(banc.enregistrement.session) | ECRITURE | {"User-Agent": CHROME_WINDOWS},
    )
    assert reponse.status_code == 204
    (message,) = boite(banc.app).avis
    assert message.genre is GenreDAvis.cle_supprimee
    assert message.destinataire == adresse_de(banc.fabrique, banc.moi.id)
    assert (message.appareil.navigateur, message.appareil.systeme) == ("chrome", "windows")
    assert abs(message.quand - datetime.now(UTC)) < timedelta(minutes=1)


async def test_une_cle_inconnue_ou_d_une_autre_personne_n_envoie_aucun_avis(banc: BancDeConnexion) -> None:
    autre, _ = banc.enregistrement.autre_personne()
    cle_d_une_autre = banc.fabrique.cle(autre.id)
    for cible in (cle_d_une_autre, uuid4()):
        reponse = await banc.client().delete(
            f"{CLES}/{cible}", headers=cookie(banc.enregistrement.session) | ECRITURE
        )
        assert reponse.status_code == 404
    assert boite(banc.app).avis == []


async def test_une_suppression_sans_preuve_recente_n_envoie_aucun_avis(banc: BancDeConnexion) -> None:
    cle = banc.fabrique.cle(banc.moi.id)
    banc.enregistrement.vieillit_la_preuve(timedelta(seconds=600))
    reponse = await banc.client().delete(
        f"{CLES}/{cle}", headers=cookie(banc.enregistrement.session) | ECRITURE
    )
    assert reponse.status_code == 403
    assert boite(banc.app).avis == []


async def test_la_cle_qui_a_ouvert_la_session_courante_envoie_l_avis_et_vide_le_cookie(
    banc: BancDeConnexion,
) -> None:
    cle = await banc.cle()
    assert [m.genre for m in boite(banc.app).avis] == [GenreDAvis.cle_ajoutee]
    connexion = await banc.connecte(cle)
    assert connexion.status_code == 201
    avant = len(boite(banc.app).avis)
    assert avant == 1  # la connexion par clé n'avertit pas
    (ligne,) = banc.lignes("select id from public.webauthn_credential where person_id = %s", banc.moi.id)
    jeton = connexion.cookies.get("__Host-popote_session")
    assert jeton is not None
    reponse = await banc.client().delete(
        f"{CLES}/{ligne[0]}", headers={"Cookie": f"__Host-popote_session={jeton}"} | ECRITURE
    )
    assert reponse.status_code == 204
    assert "set-cookie" in reponse.headers
    assert [m.genre for m in boite(banc.app).avis[avant:]] == [GenreDAvis.cle_supprimee]


# ── L'avis part après la validation ──────────────────────────────────────────


async def test_l_avis_d_une_cle_ajoutee_part_quand_la_cle_est_deja_visible_de_tous(
    banc: BancDeConnexion,
) -> None:
    visibles: list[int] = []
    admin = banc.fabrique.admin
    moi = banc.moi.id

    class BoiteQuiRegarde(BoiteDeTest):
        async def envoie_l_avis(self, message: MessageAvis) -> None:
            (ligne,) = admin.execute(
                "select count(*) from public.webauthn_credential where person_id = %s", (moi,)
            ).fetchall()
            visibles.append(int(ligne[0]))
            await super().envoie_l_avis(message)

    banc.app.state.mails = BoiteQuiRegarde()
    assert (await ajoute_une_cle(banc)).status_code == 201
    assert visibles == [1]


async def test_l_avis_d_une_cle_retiree_part_quand_la_cle_est_deja_partie(banc: BancDeConnexion) -> None:
    cle = banc.fabrique.cle(banc.moi.id)
    restantes: list[int] = []
    admin = banc.fabrique.admin
    moi = banc.moi.id

    class BoiteQuiRegarde(BoiteDeTest):
        async def envoie_l_avis(self, message: MessageAvis) -> None:
            (ligne,) = admin.execute(
                "select count(*) from public.webauthn_credential where person_id = %s", (moi,)
            ).fetchall()
            restantes.append(int(ligne[0]))
            await super().envoie_l_avis(message)

    banc.app.state.mails = BoiteQuiRegarde()
    reponse = await banc.client().delete(
        f"{CLES}/{cle}", headers=cookie(banc.enregistrement.session) | ECRITURE
    )
    assert reponse.status_code == 204
    assert restantes == [0]


# ── L'échec d'envoi ne change rien ───────────────────────────────────────────


async def test_une_boite_en_panne_ne_change_ni_le_statut_ni_la_cle_et_le_journal_ne_dit_que_le_type(
    banc: BancDeConnexion, caplog: pytest.LogCaptureFixture
) -> None:
    boite(banc.app).en_panne = True
    with caplog.at_level(logging.DEBUG):
        reponse = await ajoute_une_cle(banc)
    assert reponse.status_code == 201
    assert len(banc.enregistrement.cles()) == 1
    assert boite(banc.app).avis == []
    journal = "\n".join(enregistrement.getMessage() for enregistrement in caplog.records)
    assert "Mail (avis) non envoyé : MailIndisponible" in journal
    assert adresse_de(banc.fabrique, banc.moi.id) not in journal
    assert "MarqueDeTestUnique" not in journal


async def test_une_lecture_du_compte_impossible_ne_change_pas_la_reponse(
    banc: BancDeConnexion, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:

    async def en_echec(*_: object, **__: object) -> str:
        raise RuntimeError("adresse secrète claire@example.org")

    monkeypatch.setattr(avis, "_adresse_a_prevenir", en_echec)
    with caplog.at_level(logging.DEBUG):
        reponse = await ajoute_une_cle(banc)
    assert reponse.status_code == 201
    journal = "\n".join(enregistrement.getMessage() for enregistrement in caplog.records)
    assert "lecture du compte impossible (RuntimeError)" in journal
    assert "claire@example.org" not in journal


# ── Rien de ce qui identifie ne sort ─────────────────────────────────────────


async def test_une_cle_ajoutee_ne_laisse_sortir_ni_ip_ni_agent_ni_jeton_ni_identifiant_de_cle(
    banc: BancDeConnexion, caplog: pytest.LogCaptureFixture
) -> None:
    client = banc.client(IP_DU_TEST)
    session = banc.enregistrement.session
    reponse = await client.post(DEFIS, json={"purpose": "registration"}, headers=cookie(session) | ECRITURE)
    credential = authentificateur().cree(reponse.json()["options"])
    with caplog.at_level(logging.DEBUG):
        reponse = await client.post(
            CLES, json={"credential": credential, "name": "Ma clé"}, headers=entetes_avec_agent(banc)
        )
    assert reponse.status_code == 201
    (message,) = boite(banc.app).avis
    enveloppe = textes.enveloppe_de_l_avis(message)
    sortis = [enveloppe.objet, enveloppe.texte, repr(message), repr(enveloppe)]
    sortis += [enregistrement.getMessage() for enregistrement in caplog.records]
    (ligne,) = banc.lignes(
        "select credential_id from public.webauthn_credential where person_id = %s", banc.moi.id
    )
    secrets = [
        IP_DU_TEST,
        "MarqueDeTestUnique",
        "Mozilla",
        session.jeton,
        credential["id"],
        bytes(ligne[0]).hex(),
    ]
    for secret in secrets:
        assert not any(secret in texte for texte in sortis), secret


async def test_une_cle_dont_la_transaction_est_annulee_n_envoie_aucun_avis(
    banc: BancDeConnexion, monkeypatch: pytest.MonkeyPatch
) -> None:
    class SortieQuiEchoue:
        def __init__(self, **_: object) -> None:
            raise RuntimeError("la réponse ne se construit pas")

    monkeypatch.setattr(cles_api, "CleAjouteeSortie", SortieQuiEchoue)
    enregistrement = banc.enregistrement
    credential = authentificateur().cree(await enregistrement.options())
    with pytest.raises(RuntimeError, match="ne se construit pas"):
        await enregistrement.enregistre(credential, entetes=entetes_avec_agent(banc))
    assert enregistrement.cles() == []  # la transaction est annulée avec l'erreur
    assert boite(banc.app).avis == []


# ── La connexion par code ────────────────────────────────────────────────────


@pytest.fixture
def banc_de_code(banc_avec: Callable[..., BancDeCode]) -> BancDeCode:
    banc = banc_avec(mail_provider="local")
    return banc


def boite_de(banc: BancDeCode) -> BoiteDeTest:
    return boite(banc.app)


async def test_une_connexion_par_code_sur_un_compte_sans_cle_n_envoie_aucun_avis(
    banc_de_code: BancDeCode,
) -> None:
    personne, email = banc_de_code.personne()
    reponse = await banc_de_code.connecte_par_code(email, personne)
    assert reponse.status_code == 201
    assert boite_de(banc_de_code).avis == []


async def test_une_connexion_par_code_sur_un_compte_avec_une_cle_envoie_un_avis(
    banc_de_code: BancDeCode,
) -> None:

    personne, email = banc_de_code.personne()
    banc_de_code.fabrique.cle(personne)
    reponse = await banc_de_code.connecte_par_code(email, personne, headers={"User-Agent": CHROME_WINDOWS})
    assert reponse.status_code == 201
    (message,) = boite_de(banc_de_code).avis
    assert message.genre is GenreDAvis.connexion_par_code
    assert message.destinataire == email
    assert textes.enveloppe_de_l_avis(message).objet == "Nouvelle connexion à ton compte Popote"
    assert_texte_de_l_avis(message, "Une connexion vient d'avoir lieu")


async def test_un_code_faux_n_envoie_aucun_avis(banc_de_code: BancDeCode) -> None:
    personne, email = banc_de_code.personne()
    banc_de_code.fabrique.cle(personne)
    reponse = await banc_de_code.connecte_par_code(email, personne, faux=True)
    assert reponse.status_code == 401
    assert boite_de(banc_de_code).avis == []


async def test_une_boite_en_panne_ne_change_ni_le_statut_ni_le_cookie_de_la_connexion_par_code(
    banc_de_code: BancDeCode,
) -> None:
    personne, email = banc_de_code.personne()
    banc_de_code.fabrique.cle(personne)
    boite_de(banc_de_code).en_panne = True
    reponse = await banc_de_code.connecte_par_code(email, personne)
    assert reponse.status_code == 201
    assert "__Host-popote_session=" in reponse.headers["set-cookie"]
    assert boite_de(banc_de_code).avis == []


async def test_la_connexion_par_cle_n_envoie_aucun_avis(banc: BancDeConnexion) -> None:
    cle = await banc.cle()
    avant = len(boite(banc.app).avis)
    reponse = await banc.connecte(cle)
    assert reponse.status_code == 201
    assert len(boite(banc.app).avis) == avant


async def test_un_code_deja_servi_n_envoie_pas_un_second_avis(banc_de_code: BancDeCode) -> None:
    personne, email = banc_de_code.personne()
    banc_de_code.fabrique.cle(personne)
    identifiant, code = banc_de_code.pose_un_code(email, personne)
    premiere = await banc_de_code.poste(email, identifiant, code)
    rejeu = await banc_de_code.poste(email, identifiant, code)
    assert (premiere.status_code, rejeu.status_code) == (201, 401)
    assert len(boite_de(banc_de_code).avis) == 1


async def test_une_connexion_par_code_ne_laisse_sortir_ni_ip_ni_code_ni_jeton(
    banc_de_code: BancDeCode, caplog: pytest.LogCaptureFixture
) -> None:
    personne, email = banc_de_code.personne()
    banc_de_code.fabrique.cle(personne)
    identifiant, code = banc_de_code.pose_un_code(email, personne)
    with caplog.at_level(logging.DEBUG):
        reponse = await banc_de_code.poste(email, identifiant, code, headers={"User-Agent": CHROME_WINDOWS})
    assert reponse.status_code == 201
    (message,) = boite_de(banc_de_code).avis
    enveloppe = textes.enveloppe_de_l_avis(message)
    jeton = reponse.headers["set-cookie"].partition("=")[2].partition(";")[0]
    sortis = [enveloppe.objet, enveloppe.texte, repr(message), repr(enveloppe)]
    sortis += [enregistrement.getMessage() for enregistrement in caplog.records]
    for secret in (banc_de_code.ip, code, jeton, "MarqueDeTestUnique", "Mozilla"):
        assert not any(secret in texte for texte in sortis), secret
