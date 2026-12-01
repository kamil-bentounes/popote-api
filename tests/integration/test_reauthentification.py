"""0.4bis S11 : la réauthentification par code (`POST /me/reauthentication-codes` et
`/me/reauthentication`) et la
garde `exige_reauth`, en base locale (spec § 4 ; B6, B21). La réauthentification par clé est dans
`test_reauthentification_par_cle.py`.

Données inventées. Chaque test prend sa propre adresse IP et retire ses compteurs et ses événements. Les
codes de
réauthentification se posent en direct avec leur vraie empreinte (HMAC) ; la demande par l'API se teste à
part.
"""

import secrets
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, SessionDeTest
from fastapi import APIRouter
from test_connexion import ECRITURE, Banc
from test_verifie_mot_de_passe import Comptes

from popote_api.infra.db import Base
from popote_api.infra.mails import BoiteDeTest, MessageCode
from popote_api.security.reauth import EXIGE_UNE_REAUTHENTIFICATION

pytestmark = pytest.mark.integration

ROUTE = "/api/v1/me/reauthentication"
DEMANDE = "/api/v1/me/reauthentication-codes"
UNE_HEURE = timedelta(hours=1)


class Personne:
    """Une personne avec profil et foyer et une session posée, sur un banc."""

    def __init__(self, banc: Banc) -> None:
        self.banc = banc
        self.id, self.email = banc.personne()
        self.session = banc.fabrique.session(self.id)
        self.cle = banc.empreintes.cle_compte_requise(self.email)
        self.cle_couple = banc.suit(self.email)
        banc.cles += [self.cle, banc.empreintes.cle_ip_requise(banc.ip)]

    def pose_un_code(
        self, session: SessionDeTest | None = None, *, code: str | None = None, purpose: str = "reauth"
    ) -> tuple[UUID, str]:
        """Un code vivant du but donné, lié à `session` s'il est de réauthentification.

        Le code précédent du même but est révoqué."""
        bon = code or f"{secrets.randbelow(10**6):06d}"
        identifiant = uuid4()
        admin = self.banc.fabrique.admin
        admin.execute(
            "update public.login_code set revoked_at = now() where account_key = %s and purpose = %s"
            " and used_at is null and revoked_at is null",
            (self.cle, purpose),
        )
        admin.execute(
            "insert into public.login_code (id, account_key, person_id, code_hash, purpose, session_id)"
            " values (%s, %s, %s, %s, %s, %s)",
            (
                identifiant,
                self.cle,
                self.id,
                self.banc.empreintes.empreinte_du_code(identifiant, self.cle, bon),
                purpose,
                (session or self.session).id if purpose == "reauth" else None,
            ),
        )
        return identifiant, bon

    async def poste(
        self,
        identifiant: UUID,
        code: str,
        *,
        session: SessionDeTest | None = None,
        ip: str | None = None,
        corps: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if ip is not None:
            self.banc.suit(self.email, ip)
        envoi = (
            corps
            if corps is not None
            else {
                "method": "email_code",
                "code_request_id": str(identifiant),
                "code": code,
            }
        )
        return await self.banc.client(ip).post(
            ROUTE, json=envoi, headers=cookie(session or self.session) | ECRITURE
        )

    async def reauthentifie(
        self, *, faux: bool = False, session: SessionDeTest | None = None, ip: str | None = None
    ) -> httpx.Response:
        """Pose un code lié à la session puis le soumet : le bon, ou un faux (`faux=True`)."""
        identifiant, bon = self.pose_un_code(session)
        envoye = f"{(int(bon) + 1) % 10**6:06d}" if faux else bon
        return await self.poste(identifiant, envoye, session=session, ip=ip)

    async def demande(self, session: SessionDeTest | None = None) -> httpx.Response:
        return await self.banc.client().post(DEMANDE, headers=cookie(session or self.session) | ECRITURE)

    def boite(self) -> BoiteDeTest:
        mails = self.banc.app.state.mails
        assert isinstance(mails, BoiteDeTest)
        return mails

    def reauth_at(self, session: UUID | None = None) -> datetime:
        (ligne,) = self.banc.lignes(
            "select reauth_at from public.login_session where id = %s", session or self.session.id
        )
        return ligne[0]  # type: ignore[no-any-return]

    def vieillit(self, session: UUID | None = None, *, de: timedelta = UNE_HEURE) -> None:
        self.banc.fabrique.admin.execute(
            "update public.login_session set reauth_at = now() - %s where id = %s",
            (de, session or self.session.id),
        )

    def est_recente(self, session: UUID | None = None) -> bool:
        return datetime.now(tz=UTC) - self.reauth_at(session) < timedelta(minutes=1)

    def essais(self) -> int:
        (ligne,) = self.banc.lignes(
            "select coalesce(sum(attempts), 0) from public.login_throttle "
            "where scope = 'couple' and key = %s",
            self.cle_couple,
        )
        return int(ligne[0])

    def codes(self, purpose: str = "reauth") -> list[tuple[Any, ...]]:
        return self.banc.lignes(
            "select id, session_id, attempts, used_at, revoked_at from public.login_code"
            " where account_key = %s and purpose = %s order by created_at, id",
            self.cle,
            purpose,
        )

    def evenements(self, genre: str) -> list[tuple[Any, ...]]:
        return self.banc.lignes(
            "select session_id, account_key, ip_hash from public.security_event "
            "where kind = %s and person_id = %s",
            genre,
            self.id,
        )


@pytest.fixture
async def fabrique_de_banc(base: Base, fabrique: Fabrique) -> AsyncIterator[Callable[..., Personne]]:
    """Une personne sur un banc neuf ; compteurs et événements retirés à la fin, même si le test échoue."""
    faites: list[Personne] = []

    def cree(**reglages: Any) -> Personne:
        # Par défaut l'IP ne bloque pas : seul le compte compte.
        banc = Banc(base, fabrique, Comptes(fabrique), **({"connexion_essais_par_ip": 10000} | reglages))
        faites.append(Personne(banc))
        return faites[-1]

    yield cree
    for personne in faites:
        personne.banc.nettoie()
        admin = personne.banc.fabrique.admin
        admin.execute("delete from public.security_event where person_id = %s", (personne.id,))
        admin.execute("delete from public.login_throttle where key = %s", (personne.cle,))


@pytest.fixture
def sans_coupe_circuit(fabrique: Fabrique) -> Iterator[None]:
    """La ligne du coupe-circuit global des mails est partagée : vidée avant et après chaque test."""
    supprime = "delete from public.login_throttle where scope = 'mail_global'"
    fabrique.admin.execute(supprime)
    yield
    fabrique.admin.execute(supprime)


@pytest.fixture
def moi(fabrique_de_banc: Callable[..., Personne], sans_coupe_circuit: None) -> Personne:
    return fabrique_de_banc(mail_provider="local")


class TestReauthentificationParCode:
    async def test_le_bon_code_donne_204_et_pose_reauth_at(self, moi: Personne) -> None:
        moi.vieillit()
        avant = moi.reauth_at()
        reponse = await moi.reauthentifie()
        assert reponse.status_code == 204
        assert reponse.content == b""
        assert reponse.headers["cache-control"] == "no-store"
        assert moi.reauth_at() - avant > timedelta(minutes=59)

    async def test_un_faux_code_donne_403_et_le_compteur_du_compte_avance(self, moi: Personne) -> None:
        moi.vieillit()
        avant = moi.reauth_at()
        reponse = await moi.reauthentifie(faux=True)
        assert reponse.status_code == 403
        assert reponse.json()["code"] == "preuve_incorrecte"
        assert moi.essais() == 1
        assert moi.reauth_at() == avant  # rien n'est posé
        (code,) = moi.codes()
        assert code[2] == 1  # un essai de plus sur le code lui-même

    async def test_un_code_ne_sert_qu_une_fois(self, moi: Personne) -> None:
        identifiant, bon = moi.pose_un_code()
        assert (await moi.poste(identifiant, bon)).status_code == 204
        moi.vieillit()
        assert (await moi.poste(identifiant, bon)).status_code == 403
        assert not moi.est_recente()

    async def test_le_code_de_la_session_a_ne_sert_pas_a_la_session_b_de_la_meme_personne(
        self, moi: Personne
    ) -> None:
        autre_session = moi.banc.fabrique.session(moi.id)
        identifiant, bon = moi.pose_un_code(moi.session)
        moi.vieillit(autre_session.id)
        refus = await moi.poste(identifiant, bon, session=autre_session)
        assert refus.status_code == 403
        assert refus.json()["code"] == "preuve_incorrecte"
        assert not moi.est_recente(autre_session.id)
        # Le code n'est ni consommé ni usé par ce refus : sa session le présente encore.
        assert (await moi.poste(identifiant, bon, session=moi.session)).status_code == 204

    async def test_un_code_de_connexion_ne_reauthentifie_pas(self, moi: Personne) -> None:
        identifiant, bon = moi.pose_un_code(purpose="login")
        moi.vieillit()
        assert (await moi.poste(identifiant, bon)).status_code == 403
        assert not moi.est_recente()

    async def test_un_code_de_reauthentification_ne_connecte_pas(self, moi: Personne) -> None:
        identifiant, bon = moi.pose_un_code()
        connexion = await moi.banc.poste(moi.email, identifiant, bon)
        assert connexion.status_code == 401
        assert "set-cookie" not in connexion.headers
        assert moi.codes()[0][3] is None  # le code n'est pas usé

    async def test_un_code_echu_ou_revoque_donne_403(self, moi: Personne) -> None:
        identifiant, bon = moi.pose_un_code()
        moi.banc.fabrique.admin.execute(
            "update public.login_code set created_at = now() - interval '11 minutes',"
            " expires_at = now() - interval '1 minute' where id = %s",
            (identifiant,),
        )
        assert (await moi.poste(identifiant, bon)).status_code == 403
        revoque, bon_revoque = moi.pose_un_code()
        moi.pose_un_code()  # le suivant révoque celui-ci
        assert (await moi.poste(revoque, bon_revoque)).status_code == 403

    async def test_cinq_faux_puis_le_bon_donne_429_et_bloque_aussi_la_connexion(self, moi: Personne) -> None:
        moi.vieillit()
        for _ in range(5):
            assert (await moi.reauthentifie(faux=True)).status_code == 403
        identifiant, bon = moi.pose_un_code()
        reponse = await moi.poste(identifiant, bon)  # le bon, pendant le blocage
        assert reponse.status_code == 429
        assert not moi.est_recente()
        code = moi.codes()[-1]  # les cinq précédents ont été révoqués par la pose du suivant
        assert code[0] == identifiant and code[2] == 0 and code[3] is None  # ni vérifié ni usé
        assert int(reponse.headers["retry-after"]) > 0
        assert reponse.json()["code"] == "trop_de_requetes"
        connexion = await moi.banc.connecte_par_code(moi.email, moi.id)  # même compteur : bloquée aussi
        assert connexion.status_code == 429

    async def test_cinq_faux_a_la_connexion_bloquent_aussi_la_reauthentification(self, moi: Personne) -> None:
        for _ in range(5):
            assert (await moi.banc.connecte_par_code(moi.email, moi.id, faux=True)).status_code == 401
        assert (await moi.reauthentifie()).status_code == 429

    async def test_le_blocage_de_24_heures_d_un_couple_vaut_aussi_pour_la_reauthentification(
        self, moi: Personne
    ) -> None:
        moi.banc.fabrique.admin.execute(
            "insert into public.login_throttle (scope, key, window_start, attempts, strikes, last_block_at,"
            " blocked_until) values ('couple', %s, now(), 5, 7, now() - interval '25 hours',"
            " now() - interval '1 second')",
            (moi.cle_couple,),
        )
        reponse = await moi.reauthentifie(faux=True)
        assert reponse.status_code == 429
        assert int(reponse.headers["retry-after"]) == 86400

    async def test_l_ip_d_un_tiers_ne_bloque_pas_la_reauthentification_de_la_personne(
        self, moi: Personne
    ) -> None:
        for _ in range(5):
            assert (await moi.reauthentifie(faux=True, ip="198.51.100.77")).status_code == 403
        assert (await moi.reauthentifie(faux=True, ip="198.51.100.77")).status_code == 429
        assert (await moi.reauthentifie()).status_code == 204  # chez elle, avec le bon code

    async def test_le_succes_remet_le_compteur_a_zero(self, moi: Personne) -> None:
        for _ in range(3):
            await moi.reauthentifie(faux=True)
        assert moi.essais() == 3
        assert (await moi.reauthentifie()).status_code == 204
        assert moi.essais() == 0

    async def test_une_ip_bloquee_ne_consomme_pas_les_creneaux_du_compte(
        self, fabrique_de_banc: Callable[..., Personne]
    ) -> None:
        moi = fabrique_de_banc(connexion_essais_par_ip=2)
        for _ in range(2):
            await moi.reauthentifie(faux=True)
        compte = moi.essais()
        for _ in range(10):
            assert (await moi.reauthentifie(faux=True)).status_code == 429
        assert moi.essais() == compte  # B6 : une IP bloquée n'épuise pas le compte

    async def test_seule_la_session_presentee_est_marquee(
        self, fabrique_de_banc: Callable[..., Personne]
    ) -> None:
        moi, autre = fabrique_de_banc(), fabrique_de_banc()
        deuxieme = moi.banc.fabrique.session(moi.id)  # une autre session de la MÊME personne
        for personne, session in ((moi, moi.session.id), (moi, deuxieme.id), (autre, autre.session.id)):
            personne.vieillit(session)
        avant = [moi.reauth_at(moi.session.id), moi.reauth_at(deuxieme.id), autre.reauth_at()]
        assert (await moi.reauthentifie()).status_code == 204
        assert moi.reauth_at(moi.session.id) > avant[0]
        assert moi.reauth_at(deuxieme.id) == avant[1]
        assert autre.reauth_at() == avant[2]

    async def test_le_code_d_une_autre_personne_ne_passe_pas(
        self, fabrique_de_banc: Callable[..., Personne]
    ) -> None:
        moi, autre = fabrique_de_banc(), fabrique_de_banc()
        identifiant, bon = autre.pose_un_code()
        moi.vieillit()
        assert (await moi.poste(identifiant, bon)).status_code == 403
        assert autre.codes()[0][3] is None  # le code de l'autre n'est pas touché

    @pytest.mark.parametrize(
        "corps",
        [
            {},
            {"password": "un-mot-de-passe-assez-long"},
            {"method": "email_code", "code_request_id": str(uuid4())},
            {"method": "email_code", "code_request_id": str(uuid4()), "code": "12345"},
            {"method": "email_code", "code_request_id": str(uuid4()), "code": "١٢٣٤٥٦"},
            {"method": "email_code", "code_request_id": str(uuid4()), "code": "123456", "email": "a@b.fr"},
            {"method": "password", "password": "x"},
            {"method": "passkey"},
        ],
        ids=[
            "vide",
            "mot_de_passe_retire",
            "sans_code",
            "cinq_chiffres",
            "chiffres_arabes",
            "champ_en_trop",
            "methode_inconnue",
            "cle_sans_reponse",
        ],
    )
    async def test_un_corps_invalide_donne_422_sans_creneau(
        self, moi: Personne, corps: dict[str, Any]
    ) -> None:
        reponse = await moi.poste(uuid4(), "000000", corps=corps)
        assert reponse.status_code == 422
        assert moi.essais() == 0

    async def test_les_evenements(self, moi: Personne) -> None:
        await moi.reauthentifie(faux=True)
        await moi.reauthentifie(faux=True)
        await moi.reauthentifie()
        (reussie,) = moi.evenements("reauthentification_reussie")
        ratees = moi.evenements("reauthentification_ratee")
        assert len(ratees) == 2
        assert reussie[0] == moi.session.id and all(r[0] == moi.session.id for r in ratees)
        assert reussie[2] is None and all(r[2] is None for r in ratees)  # jamais l'IP
        assert all(r[1] == moi.cle for r in ratees)  # la clé de compte, qui fait avancer le compteur

    async def test_sans_session_401_et_aucun_creneau_pris(self, moi: Personne) -> None:
        corps = {"method": "email_code", "code_request_id": str(uuid4()), "code": "123456"}
        reponse = await moi.banc.client().post(ROUTE, json=corps, headers=ECRITURE)
        assert reponse.status_code == 401
        assert reponse.json()["code"] == "pas_de_session"
        assert moi.essais() == 0

    async def test_sans_origine_la_garde_d_origine_refuse_et_rien_ne_compte(self, moi: Personne) -> None:
        identifiant, bon = moi.pose_un_code()
        corps = {"method": "email_code", "code_request_id": str(identifiant), "code": bon}
        reponse = await moi.banc.client().post(ROUTE, json=corps, headers=cookie(moi.session))
        assert reponse.status_code == 403
        assert moi.essais() == 0
        assert moi.evenements("reauthentification_reussie") == []

    async def test_l_effet_est_idempotent_sans_idempotency_key(self, moi: Personne) -> None:
        premiere, seconde = await moi.reauthentifie(), await moi.reauthentifie()
        assert premiere.status_code == seconde.status_code == 204
        assert "idempotency-key" not in {k.lower() for k in seconde.request.headers}


class TestDemandeDeCode:
    async def test_la_demande_envoie_un_code_a_l_adresse_de_la_session_apres_la_reponse(
        self, moi: Personne
    ) -> None:
        reponse = await moi.demande()
        assert reponse.status_code == 202
        corps = reponse.json()
        assert set(corps) == {"code_request_id", "expires_in_s", "resend_after_s", "message"}
        assert corps["expires_in_s"] == 600 and corps["resend_after_s"] == 60
        (message,) = moi.boite().codes
        assert isinstance(message, MessageCode)
        assert message.destinataire == moi.email
        assert message.but == "reauth"  # un mail distinct de celui de la connexion
        (code,) = moi.codes()
        assert str(code[0]) == corps["code_request_id"] and code[1] == moi.session.id

    async def test_le_code_demande_par_l_api_reauthentifie_la_session(self, moi: Personne) -> None:
        moi.vieillit()
        corps = (await moi.demande()).json()
        (message,) = moi.boite().codes
        reponse = await moi.poste(UUID(corps["code_request_id"]), message.code)
        assert reponse.status_code == 204
        assert moi.est_recente()

    async def test_la_demande_ne_touche_pas_au_code_de_connexion_du_proprietaire(self, moi: Personne) -> None:
        identifiant, bon = moi.pose_un_code(purpose="login")
        assert (await moi.demande()).status_code == 202
        connexion = await moi.banc.poste(moi.email, identifiant, bon)
        assert connexion.status_code == 201  # le code de connexion est toujours bon

    async def test_une_demande_de_code_de_connexion_ne_revoque_pas_le_code_de_reauthentification(
        self, moi: Personne
    ) -> None:
        identifiant, bon = moi.pose_un_code()
        demande = await moi.banc.client().post(
            "/api/v1/login-codes", json={"email": moi.email}, headers=ECRITURE
        )
        assert demande.status_code == 202
        assert moi.codes()[0][4] is None  # le code de réauthentification est toujours vivant
        assert (await moi.poste(identifiant, bon)).status_code == 204

    async def test_deux_demandes_de_la_meme_session_en_moins_de_60_s_ne_changent_pas_le_code(
        self, moi: Personne
    ) -> None:
        premiere = (await moi.demande()).json()
        seconde = (await moi.demande()).json()
        assert premiere["code_request_id"] == seconde["code_request_id"]
        assert len(moi.boite().codes) == 1  # aucun second mail
        assert len(moi.codes()) == 1

    async def test_la_demande_d_une_autre_session_remplace_le_code_et_revoque_l_ancien(
        self, moi: Personne
    ) -> None:
        autre_session = moi.banc.fabrique.session(moi.id)
        premiere = (await moi.demande()).json()
        seconde = (await moi.demande(autre_session)).json()
        assert premiere["code_request_id"] != seconde["code_request_id"]
        assert len(moi.boite().codes) == 2
        revoque, vivant = moi.codes()
        assert revoque[4] is not None and vivant[4] is None
        assert vivant[1] == autre_session.id  # lié à la session qui l'a demandé

    async def test_quatre_demandes_en_quinze_minutes_donnent_429(self, moi: Personne) -> None:
        sessions = [moi.session] + [moi.banc.fabrique.session(moi.id) for _ in range(3)]
        for session in sessions[:3]:
            assert (await moi.demande(session)).status_code == 202
        refus = await moi.demande(sessions[3])
        assert refus.status_code == 429
        assert int(refus.headers["retry-after"]) > 0
        assert refus.json()["code"] == "trop_de_requetes"
        assert len(moi.boite().codes) == 3

    async def test_des_renvois_de_moins_de_60_s_n_usent_qu_un_creneau(self, moi: Personne) -> None:
        for _ in range(3):
            assert (await moi.demande()).status_code == 202  # le même code : un seul créneau pris
        sessions = [moi.banc.fabrique.session(moi.id) for _ in range(3)]
        assert (await moi.demande(sessions[0])).status_code == 202
        assert (await moi.demande(sessions[1])).status_code == 202
        assert (await moi.demande(sessions[2])).status_code == 429
        assert len(moi.boite().codes) == 3

    async def test_la_demande_n_use_pas_les_essais_de_connexion(self, moi: Personne) -> None:
        assert (await moi.demande()).status_code == 202
        assert moi.essais() == 0

    async def test_une_boite_en_panne_ne_change_pas_la_reponse(self, moi: Personne) -> None:
        moi.boite().en_panne = True
        assert (await moi.demande()).status_code == 202
        assert moi.boite().codes == []

    async def test_sans_session_401_et_sans_origine_403(self, moi: Personne) -> None:
        assert (await moi.banc.client().post(DEMANDE, headers=ECRITURE)).status_code == 401
        sans_origine = await moi.banc.client().post(DEMANDE, headers=cookie(moi.session))
        assert sans_origine.status_code == 403
        assert moi.codes() == []

    async def test_une_session_fermee_donne_401(self, moi: Personne) -> None:
        moi.banc.fabrique.admin.execute(
            "update public.login_session set revoked_at = now() where id = %s", (moi.session.id,)
        )
        assert (await moi.demande()).status_code == 401
        assert moi.codes() == []


class TestRoutesRetirees:
    async def test_le_changement_de_mot_de_passe_n_est_plus_dans_le_contrat(self, moi: Personne) -> None:
        chemins = moi.banc.app.openapi()["paths"]
        assert "/api/v1/me/password" not in chemins
        assert not any("password" in chemin for chemin in chemins)
        assert "ChangementDeMotDePasse" not in moi.banc.app.openapi()["components"]["schemas"]
        reponse = await moi.banc.client().put(
            "/api/v1/me/password",
            json={"new_password": "un-autre-mot-de-passe-long"},
            headers=cookie(moi.session) | ECRITURE,
        )
        assert reponse.status_code in (401, 404, 405)


class TestGarde:
    """`exige_reauth` sur une route de test : `reauth_at` + 299 s passe, + 301 s refuse (horloge injectée)."""

    @pytest.fixture
    def client(self, base: Base, monkeypatch: pytest.MonkeyPatch) -> tuple[httpx.AsyncClient, Any]:
        sensible = APIRouter()

        @sensible.get("/essai/sensible", dependencies=[EXIGE_UNE_REAUTHENTIFICATION])
        async def sensible_get() -> dict[str, bool]:
            return {"ok": True}

        app = application_de_test(base, monkeypatch, sensible)
        return client_de(app), app

    async def _appel(self, client: Any, moi: Personne) -> httpx.Response:
        return await client[0].get("/api/v1/essai/sensible", headers=cookie(moi.session))

    @pytest.mark.parametrize(
        ("secondes", "statut"), [(0, 200), (299, 200), (300, 200), (301, 403), (3000, 403)]
    )
    async def test_la_fenetre_est_de_300_secondes(
        self, client: Any, moi: Personne, secondes: int, statut: int
    ) -> None:
        pose = moi.reauth_at()
        client[1].state.horloge = lambda: pose + timedelta(seconds=secondes)
        reponse = await self._appel(client, moi)
        assert reponse.status_code == statut
        if statut == 403:
            assert reponse.json()["code"] == "reauthentification_requise"
            assert "www-authenticate" not in reponse.headers  # 403, pas 401 : la session reste valide

    async def test_juste_apres_la_connexion_la_garde_passe(self, client: Any, moi: Personne) -> None:
        connexion = await moi.banc.connecte_par_code(moi.email, moi.id)  # la vraie connexion pose `reauth_at`
        assert connexion.status_code == 201
        jeton = connexion.cookies["__Host-popote_session"]
        reponse = await client[0].get(
            "/api/v1/essai/sensible", headers={"Cookie": f"__Host-popote_session={jeton}"}
        )
        assert reponse.status_code == 200

    async def test_une_session_vieille_est_refusee_puis_reauthentifiee_passe(
        self,
        moi: Personne,
        client: Any,  # `moi` d'abord : son application monte la vraie route
    ) -> None:
        moi.vieillit()
        assert (await self._appel(client, moi)).status_code == 403
        assert (await moi.reauthentifie()).status_code == 204
        assert (await self._appel(client, moi)).status_code == 200

    async def test_sans_session_401(self, client: Any) -> None:
        reponse = await client[0].get("/api/v1/essai/sensible")
        assert reponse.status_code == 401
