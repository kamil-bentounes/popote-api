"""0.4bis S11 : la réauthentification par clé d'accès, de bout en bout, avec l'authentificateur de test.

`POST /api/v1/me/passkey-challenges` (`reauthentication`) puis `POST /api/v1/me/reauthentication` (`passkey`),
sur la base locale, données inventées. Le défi est lié à la personne et à la session ; la clé doit être celle
de la personne de la session ; les créneaux sont ceux de la connexion. Les courses passent par `_course.py` :
jamais un `sleep`.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from _authentificateur import Authentificateur
from _client import cookie
from _connexions import DSN_ADMIN, connecte
from _course import attend_un_verrou
from _fabrique import Fabrique, SessionDeTest
from test_connexion_par_cle import BancDeConnexion
from test_enregistrement_de_cle import Banc as BancDEnregistrement
from webauthn.helpers import base64url_to_bytes

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ORIGINE = "http://localhost:5173"
ECRITURE = {"Origin": ORIGINE, "X-Popote-Client": "web"}
DEFIS = "/api/v1/me/passkey-challenges"
ROUTE = "/api/v1/me/reauthentication"
POIVRE = "p" * 32
UNE_HEURE = timedelta(hours=1)
ESSAIS_DU_COUPLE = (
    "select coalesce(sum(attempts), 0) from public.login_throttle where scope = 'couple' and key = %s"
)
DEFIS_VIVANTS = (
    "select count(*) from public.webauthn_challenge where purpose = 'reauthentication' and person_id = %s"
)
EVENEMENTS_DU_GENRE = "select count(*) from public.security_event where kind = %s and person_id = %s"
REUSSIE = (
    "select session_id, ip_hash from public.security_event"
    " where kind = 'reauthentification_reussie' and person_id = %s"
)
EVENEMENTS_A_RETIRER = (
    "delete from public.security_event"
    " where person_id = any(%s) or ip_hash = any(%s) or account_key = any(%s)"
)
COMPTEUR_DE_LA_CLE = "select sign_count from public.webauthn_credential where person_id = %s"


class BancDeReauth(BancDeConnexion):
    """Une personne qui a une clé, une session, et de quoi demander un défi puis se réauthentifier."""

    async def defi(self, session: SessionDeTest | None = None) -> httpx.Response:
        entetes = cookie(session or self.enregistrement.session) | ECRITURE
        return await self.client().post(DEFIS, json={"purpose": "reauthentication"}, headers=entetes)

    async def options_de_reauth(self, session: SessionDeTest | None = None) -> dict[str, Any]:
        reponse = await self.defi(session)
        assert reponse.status_code == 200, reponse.text
        options: dict[str, Any] = reponse.json()["options"]
        return options

    async def reauthentifie(
        self, credential: dict[str, Any], *, session: SessionDeTest | None = None
    ) -> httpx.Response:
        return await self.client().post(
            ROUTE,
            json={"method": "passkey", "credential": credential},
            headers=cookie(session or self.enregistrement.session) | ECRITURE,
        )

    async def passe_par_la_cle(self, cle: Authentificateur, **reglages: Any) -> httpx.Response:
        """Un défi neuf, la clé le signe (avec `reglages` de `signe`), l'envoi."""
        return await self.reauthentifie(cle.signe(await self.options_de_reauth(), **reglages))

    def vieillit(self, session: SessionDeTest | None = None) -> None:
        self.enregistrement.vieillit_la_preuve(UNE_HEURE, session)

    def reauth_at(self, session: SessionDeTest | None = None) -> datetime:
        (ligne,) = self.lignes(
            "select reauth_at from public.login_session where id = %s",
            (session or self.enregistrement.session).id,
        )
        return ligne[0]  # type: ignore[no-any-return]

    def est_recente(self, session: SessionDeTest | None = None) -> bool:
        return datetime.now(tz=UTC) - self.reauth_at(session) < timedelta(minutes=1)

    def email(self) -> str:
        (ligne,) = self.lignes("select email from auth.users where id = %s", self.moi.id)
        return str(ligne[0])

    def essais(self) -> int:
        cle_couple = self.empreintes.cle_couple_de_connexion_requise(self.email(), self.ip)
        (ligne,) = self.lignes(ESSAIS_DU_COUPLE, cle_couple)
        return int(ligne[0])

    def defis_de_reauth(self) -> int:
        (ligne,) = self.lignes(DEFIS_VIVANTS, self.moi.id)
        return int(ligne[0])

    def compte_les_evenements(self, genre: str) -> int:
        (ligne,) = self.lignes(EVENEMENTS_DU_GENRE, genre, self.moi.id)
        return int(ligne[0])


@pytest.fixture
async def banc(
    base: Base, fabrique: Fabrique, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[BancDeReauth]:
    enregistrement = BancDEnregistrement(
        base, fabrique, monkeypatch, identity_pepper=POIVRE, mail_provider="local"
    )
    banc = BancDeReauth(enregistrement)
    yield banc
    admin = fabrique.admin
    cles = [
        banc.empreintes.cle_ip_requise(banc.ip),
        banc.empreintes.cle_compte_requise(banc.email()),
        banc.empreintes.cle_couple_de_connexion_requise(banc.email(), banc.ip),
    ]
    admin.execute("delete from public.login_throttle where key = any(%s)", (cles,))
    admin.execute(EVENEMENTS_A_RETIRER, (enregistrement.personnes, cles, cles))
    admin.execute("delete from public.webauthn_challenge where purpose = 'authentication'")


class TestDefi:
    async def test_les_options_nomment_les_cles_de_la_personne_et_exigent_la_verification(
        self, banc: BancDeReauth
    ) -> None:
        await banc.cle()
        options = await banc.options_de_reauth()
        assert options["rpId"] == "localhost"
        assert options["userVerification"] == "required"
        assert len(options["allowCredentials"]) == 1
        assert banc.defis_de_reauth() == 1

    async def test_les_cles_d_une_autre_personne_ne_sont_pas_nommees(self, banc: BancDeReauth) -> None:
        autre, _ = banc.enregistrement.autre_personne()
        banc.fabrique.cle(autre.id)
        await banc.cle()
        assert len((await banc.options_de_reauth())["allowCredentials"]) == 1

    async def test_sans_cle_409_aucune_cle_et_aucun_defi(self, banc: BancDeReauth) -> None:
        reponse = await banc.defi()
        assert (reponse.status_code, reponse.json()["code"]) == (409, "aucune_cle")
        assert banc.defis_de_reauth() == 0

    async def test_une_session_garde_cinq_defis_de_reauthentification_au_plus(
        self, banc: BancDeReauth
    ) -> None:
        cle = await banc.cle()
        banc.vieillit()
        premier = cle.signe(await banc.options_de_reauth())
        for _ in range(4):
            await banc.options_de_reauth()
        assert banc.defis_de_reauth() == 5
        dernier = cle.signe(await banc.options_de_reauth())  # le sixième chasse le plus ancien
        assert banc.defis_de_reauth() == 5
        autre_session = banc.fabrique.session(banc.moi.id)
        await banc.options_de_reauth(autre_session)
        assert banc.defis_de_reauth() == 6  # le plafond est par session
        refus = await banc.reauthentifie(premier)
        assert (refus.status_code, refus.json()["code"]) == (403, "preuve_incorrecte")
        assert (await banc.reauthentifie(dernier)).status_code == 204

    async def test_le_defi_ne_demande_pas_de_preuve_recente(self, banc: BancDeReauth) -> None:
        await banc.cle()
        banc.vieillit()
        assert (await banc.defi()).status_code == 200

    async def test_une_origine_non_admise_donne_403_sans_defi(self, banc: BancDeReauth) -> None:
        await banc.cle()
        entetes = cookie(banc.enregistrement.session) | {"Origin": "http://evil.example"}
        reponse = await banc.client().post(DEFIS, json={"purpose": "reauthentication"}, headers=entetes)
        assert reponse.status_code == 403
        assert banc.defis_de_reauth() == 0

    async def test_sans_session_401(self, banc: BancDeReauth) -> None:
        reponse = await banc.client().post(DEFIS, json={"purpose": "reauthentication"}, headers=ECRITURE)
        assert reponse.status_code == 401

    async def test_un_but_inconnu_donne_422(self, banc: BancDeReauth) -> None:
        entetes = cookie(banc.enregistrement.session) | ECRITURE
        reponse = await banc.client().post(DEFIS, json={"purpose": "authentication"}, headers=entetes)
        assert reponse.status_code == 422


class TestReauthentification:
    async def test_une_cle_de_la_personne_donne_204_pose_reauth_at_et_met_la_cle_a_jour(
        self, banc: BancDeReauth
    ) -> None:
        cle = await banc.cle()
        banc.vieillit()
        avant = banc.compteur()
        reponse = await banc.passe_par_la_cle(cle)
        assert reponse.status_code == 204
        assert reponse.content == b""
        assert banc.est_recente()
        assert banc.compteur() == avant + 1
        assert banc.defis_de_reauth() == 0  # le défi est brûlé
        (reussie,) = banc.lignes(REUSSIE, banc.moi.id)
        assert reussie == (banc.enregistrement.session.id, None)

    async def test_une_assertion_ne_sert_qu_une_fois(self, banc: BancDeReauth) -> None:
        cle = await banc.cle()
        credential = cle.signe(await banc.options_de_reauth())
        assert (await banc.reauthentifie(credential)).status_code == 204
        banc.vieillit()
        rejeu = await banc.reauthentifie(credential)
        assert (rejeu.status_code, rejeu.json()["code"]) == (403, "preuve_incorrecte")
        assert not banc.est_recente()

    async def test_la_cle_d_une_autre_personne_est_refusee(self, banc: BancDeReauth) -> None:
        await banc.cle()
        autre, session_de_l_autre = banc.enregistrement.autre_personne()
        cle_de_l_autre, reponse = await banc.enregistrement.cle(session=session_de_l_autre)
        assert reponse.status_code == 201
        banc.vieillit()
        options = await banc.options_de_reauth()
        refus = await banc.reauthentifie(cle_de_l_autre.signe(options))
        assert (refus.status_code, refus.json()["code"]) == (403, "preuve_incorrecte")
        assert not banc.est_recente()
        assert banc.lignes(COMPTEUR_DE_LA_CLE, autre.id) == [(0,)]

    async def test_le_defi_d_une_autre_session_de_la_meme_personne_est_refuse(
        self, banc: BancDeReauth
    ) -> None:
        cle = await banc.cle()
        autre_session = banc.fabrique.session(banc.moi.id)
        credential = cle.signe(await banc.options_de_reauth(autre_session))
        banc.vieillit()
        refus = await banc.reauthentifie(credential, session=banc.enregistrement.session)
        assert refus.status_code == 403
        assert not banc.est_recente()
        # Sa session le présente encore : le défi n'a pas été brûlé par ce refus.
        assert (await banc.reauthentifie(credential, session=autre_session)).status_code == 204

    async def test_le_defi_de_connexion_ne_sert_pas(self, banc: BancDeReauth) -> None:
        cle = await banc.cle()
        banc.vieillit()
        anonyme = await banc.options()  # le défi PUBLIC de la connexion
        assert (await banc.reauthentifie(cle.signe(anonyme))).status_code == 403
        assert not banc.est_recente()

    async def test_le_defi_d_enregistrement_ne_sert_pas(self, banc: BancDeReauth) -> None:
        cle = await banc.cle()
        options_d_enregistrement = await banc.enregistrement.options()
        banc.vieillit()
        refus = await banc.reauthentifie(cle.signe(options_d_enregistrement | {"rpId": "localhost"}))
        assert refus.status_code == 403
        assert not banc.est_recente()

    async def test_une_cle_qui_omet_le_user_handle_passe_et_un_autre_user_handle_est_refuse(
        self, banc: BancDeReauth
    ) -> None:
        cle = await banc.cle()
        banc.vieillit()
        sans_poignee = await banc.passe_par_la_cle(cle, identifiant_utilisateur=None)
        assert sans_poignee.status_code == 204
        banc.vieillit()
        refus = await banc.passe_par_la_cle(cle, identifiant_utilisateur=b"x" * 64)
        assert (refus.status_code, refus.json()["code"]) == (403, "preuve_incorrecte")
        assert not banc.est_recente()

    async def test_une_signature_fausse_est_refusee_et_le_compteur_du_compte_avance(
        self, banc: BancDeReauth
    ) -> None:
        cle = await banc.cle()
        banc.vieillit()
        refus = await banc.passe_par_la_cle(cle, signature_fausse=True)
        assert (refus.status_code, refus.json()["code"]) == (403, "preuve_incorrecte")
        assert banc.essais() == 1
        assert not banc.est_recente()
        assert banc.compte_les_evenements("reauthentification_ratee") == 1

    async def test_un_compteur_qui_recule_est_refuse_et_signale_comme_suspect(
        self, banc: BancDeReauth
    ) -> None:
        cle = await banc.cle()
        assert (await banc.passe_par_la_cle(cle, compteur=5)).status_code == 204
        banc.vieillit()
        refus = await banc.passe_par_la_cle(cle, compteur=3)
        assert refus.status_code == 403
        assert not banc.est_recente()
        assert banc.compte_les_evenements("cle_suspecte") == 1

    async def test_une_cle_retiree_entre_le_defi_et_la_preuve_est_refusee(self, banc: BancDeReauth) -> None:
        cle = await banc.cle()
        credential = cle.signe(await banc.options_de_reauth())
        banc.fabrique.admin.execute(
            "delete from public.webauthn_credential where person_id = %s", (banc.moi.id,)
        )
        banc.vieillit()
        assert (await banc.reauthentifie(credential)).status_code == 403
        assert not banc.est_recente()

    async def test_seule_la_session_presentee_est_marquee(self, banc: BancDeReauth) -> None:
        cle = await banc.cle()
        deuxieme = banc.fabrique.session(banc.moi.id)
        banc.vieillit()
        banc.vieillit(deuxieme)
        assert (await banc.passe_par_la_cle(cle)).status_code == 204
        assert banc.est_recente()
        assert not banc.est_recente(deuxieme)

    async def test_cinq_faux_puis_le_bon_donne_429(self, banc: BancDeReauth) -> None:
        cle = await banc.cle()
        banc.vieillit()
        for _ in range(5):
            assert (await banc.passe_par_la_cle(cle, signature_fausse=True)).status_code == 403
        reponse = await banc.passe_par_la_cle(cle)
        assert reponse.status_code == 429
        assert int(reponse.headers["retry-after"]) > 0
        assert not banc.est_recente()

    async def test_un_corps_sans_reponse_de_cle_donne_422_sans_creneau(self, banc: BancDeReauth) -> None:
        await banc.cle()
        entetes = cookie(banc.enregistrement.session) | ECRITURE
        reponse = await banc.client().post(ROUTE, json={"method": "passkey"}, headers=entetes)
        assert reponse.status_code == 422
        assert banc.essais() == 0

    async def test_une_reponse_qui_n_est_pas_une_assertion_donne_403(self, banc: BancDeReauth) -> None:
        await banc.cle()
        banc.vieillit()
        for credential in ({}, {"id": "x"}, {"response": {"clientDataJSON": "AA"}}):
            refus = await banc.reauthentifie(credential)
            assert (refus.status_code, refus.json()["code"]) == (403, "preuve_incorrecte")
        assert not banc.est_recente()


class TestFonctionsDeLaBase:
    """Les gardes de la base tiennent seules, sans celles de Python (défense en profondeur)."""

    async def test_la_base_refuse_la_cle_d_une_autre_personne(self, banc: BancDeReauth) -> None:
        autre, _ = banc.enregistrement.autre_personne()
        cle_de_l_autre = banc.fabrique.cle(autre.id)
        banc.vieillit()
        (ligne,) = banc.lignes(
            "select private.marque_la_reauth_par_cle(%s, %s, 0, 1, false, true, now(), null)",
            banc.enregistrement.session.empreinte,
            cle_de_l_autre,
        )
        assert ligne == (False,)
        assert not banc.est_recente()
        assert banc.lignes(COMPTEUR_DE_LA_CLE, autre.id) == [(0,)]

    async def test_la_base_refuse_une_session_fermee(self, banc: BancDeReauth) -> None:
        await banc.cle()
        (cle,) = banc.lignes("select id from public.webauthn_credential where person_id = %s", banc.moi.id)
        banc.vieillit()
        banc.fabrique.admin.execute(
            "update public.login_session set revoked_at = now() where id = %s",
            (banc.enregistrement.session.id,),
        )
        (ligne,) = banc.lignes(
            "select private.marque_la_reauth_par_cle(%s, %s, 0, 1, false, true, now(), null)",
            banc.enregistrement.session.empreinte,
            cle[0],
        )
        assert ligne == (False,)
        assert not banc.est_recente()

    async def test_la_base_ne_rend_pas_le_defi_d_une_autre_session(self, banc: BancDeReauth) -> None:
        await banc.cle()
        autre_session = banc.fabrique.session(banc.moi.id)
        options = await banc.options_de_reauth(autre_session)
        defi = base64url_to_bytes(options["challenge"])
        (chez_la_premiere,) = banc.lignes(
            "select public.consomme_un_defi_de_reauth(%s, %s)", banc.enregistrement.session.empreinte, defi
        )
        assert chez_la_premiere == (None,)
        (chez_la_sienne,) = banc.lignes(
            "select public.consomme_un_defi_de_reauth(%s, %s)", autre_session.empreinte, defi
        )
        assert chez_la_sienne == (defi,)


class TestCourse:
    async def test_une_fermeture_de_toutes_les_sessions_derriere_le_verrou_refuse_la_preuve(
        self, banc: BancDeReauth
    ) -> None:
        cle = await banc.cle()
        credential = cle.signe(await banc.options_de_reauth())
        banc.vieillit()
        admin = banc.fabrique.admin
        with connecte(DSN_ADMIN) as a:
            a.execute("select private.verrouille_la_personne(%s)", (banc.moi.id,))
            a.execute(
                "update public.login_session set revoked_at = now() where person_id = %s", (banc.moi.id,)
            )
            tache = asyncio.create_task(banc.reauthentifie(credential))
            try:
                await attend_un_verrou(admin, "cle_pour_connexion", a.info.backend_pid)
            except BaseException:
                tache.cancel()
                a.rollback()
                await asyncio.gather(tache, return_exceptions=True)
                raise
            a.commit()
            reponse = await tache
        assert (reponse.status_code, reponse.json()["code"]) == (403, "preuve_incorrecte")
        assert not banc.est_recente()
        assert banc.defis_de_reauth() == 1  # le défi n'est pas brûlé : la session était déjà fermée
