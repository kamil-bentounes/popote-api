"""0.4bis S16 : entrer par une invitation, puis vivre sans mot de passe, de bout en bout, par les routes.

Le navigateur est joué par l'authentificateur logiciel (`tests/unit/_authentificateur.py`) ; les mails se
lisent dans la boîte de test et le vrai Auth de la pile locale crée et supprime le compte. Seul l'âge d'une
preuve est avancé en base. Données inventées (Sam et Léa).
"""

# ruff: noqa: F811, F401

import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from _authentificateur import Authentificateur
from _cadre_acceptation import INSPECTION, Cadre, cadre_de
from test_enregistrement_de_cle import authentificateur
from test_parcours_foyer import Parcours

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))
import parcours_sans_mot_de_passe as course_d_essai

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("retire les événements, les mails et les défis nés pendant le parcours"),
]

ORIGINE = "http://localhost:5173"
AUTHENTIFICATION = "mx.test; spf=pass smtp.mailfrom=popote.test; dkim=pass header.d=popote.test; dmarc=pass"


class ParcoursSansMotDePasse(Parcours):
    """Le parcours du foyer, plus les clés d'accès."""

    async def enregistre_une_cle(self, session: str) -> tuple[Authentificateur, UUID]:
        defi = await self.envoie(
            "POST", "/api/v1/me/passkey-challenges", session, json={"purpose": "registration"}
        )
        assert defi.status_code == 200, defi.text
        cle = authentificateur()
        reponse = await self.envoie(
            "POST",
            "/api/v1/me/passkeys",
            session,
            json={"credential": cle.cree(defi.json()["options"])},
            headers={"Idempotency-Key": f'"{uuid4().hex}"'},
        )
        assert reponse.status_code == 201, reponse.text
        return cle, UUID(reponse.json()["id"])

    async def connexion_par_cle(self, cle: Authentificateur, **entetes: str) -> httpx.Response:
        """Un défi sans adresse, signé par la clé (identifiant découvrable) : la réponse de la connexion."""
        defi = await self.envoie("POST", "/api/v1/passkey-challenges")
        assert defi.status_code == 200, defi.text
        corps = {"method": "passkey", "credential": cle.signe(defi.json()["options"])}
        return await self.envoie("POST", "/api/v1/sessions", json=corps, headers=entetes)

    async def se_connecte_par_cle(self, cle: Authentificateur) -> str:
        reponse = await self.connexion_par_cle(cle)
        assert reponse.status_code == 201, reponse.text
        return self.session_posee(reponse)

    async def demande_un_code(self, adresse: str) -> str:
        demande = await self.envoie("POST", "/api/v1/login-codes", json={"email": adresse})
        assert demande.status_code == 202, demande.text
        identifiant: str = demande.json()["code_request_id"]
        return identifiant

    def vieillit_la_preuve(self, personne: UUID) -> None:
        self.banc.fabrique.admin.execute(
            "update public.login_session set reauth_at = now() - interval '1 hour' where person_id = %s",
            (personne,),
        )

    def nettoie(self) -> None:
        super().nettoie()
        # Un défi de connexion n'a ni personne ni session : le parcours est seul à en demander.
        self.banc.fabrique.admin.execute(
            "delete from public.webauthn_challenge where created_at >= %s", (self.debut,)
        )


@pytest.fixture
def parcours(cadre_de: Callable[..., Cadre]) -> Iterator[ParcoursSansMotDePasse]:
    courant = ParcoursSansMotDePasse(
        cadre_de(public_base_url=ORIGINE, identity_pepper="p" * 32, cle_essais_par_ip=10000)
    )
    yield courant
    courant.nettoie()


async def test_entrer_par_invitation_puis_se_connecter_par_cle_et_par_code_jusqu_a_supprimer_son_compte(
    parcours: ParcoursSansMotDePasse,
) -> None:
    session_de_sam = parcours.banc.fabrique.session(parcours.sam.id).jeton
    adresse = parcours.adresse_neuve()

    # Sam invite Léa par mail ; l'ouverture du lien la fait passer à « ouverte » dans la liste de Sam.
    invitation, jeton = await parcours.invite(session_de_sam, adresse)
    inspection = await parcours.envoie("POST", INSPECTION, json={"token": jeton})
    assert (inspection.status_code, inspection.json()["invited_first_name"]) == (200, "Léa")
    invitations = (await parcours.lit("/api/v1/me/invitations", session_de_sam)).json()["items"]
    assert [i["status"] for i in invitations if i["id"] == str(invitation)] == ["opened"]

    # Elle accepte : sa première session, dans le foyer de Sam.
    session_du_lien = await parcours.accepte(jeton)
    moi = (await parcours.lit("/api/v1/me", session_du_lien)).json()
    assert moi["household"]["id"] == str(parcours.cadre.foyer)
    lea = parcours.personne(adresse)

    # Sa preuve est fraîche : elle enregistre une clé, puis se déconnecte ; le cookie fermé ne lit plus rien.
    cle, identifiant_de_la_cle = await parcours.enregistre_une_cle(session_du_lien)
    sortie = await parcours.envoie("DELETE", "/api/v1/me/sessions/current", session_du_lien)
    assert sortie.status_code == 204, sortie.text
    assert (await parcours.lit("/api/v1/me", session_du_lien)).status_code == 401

    # Sans client déclaré ou depuis une autre origine, la clé n'ouvre rien.
    sans_client = await parcours.connexion_par_cle(cle, **{"X-Popote-Client": ""})
    etrangere = await parcours.connexion_par_cle(cle, Origin="https://ailleurs.example")
    assert (sans_client.status_code, etrangere.status_code) == (403, 403)

    # Elle revient avec sa clé sans taper d'adresse, puis, sur un autre appareil, par un code.
    session_de_la_cle = await parcours.se_connecte_par_cle(cle)
    session_du_code = await parcours.se_connecte(adresse)
    appareils = (await parcours.lit("/api/v1/me/sessions", session_du_code)).json()["items"]
    assert sorted((a["opened_with"], a["current"]) for a in appareils) == [("cle", False), ("code", True)]

    # Elle supprime sa clé : la session que la clé a ouverte tombe, l'autre vit.
    retrait = await parcours.envoie("DELETE", f"/api/v1/me/passkeys/{identifiant_de_la_cle}", session_du_code)
    assert retrait.status_code == 204, retrait.text
    assert (await parcours.lit("/api/v1/me", session_de_la_cle)).status_code == 401
    assert (await parcours.lit("/api/v1/me", session_du_code)).status_code == 200
    assert (await parcours.connexion_par_cle(cle)).status_code == 401

    # Une heure plus tard, supprimer son compte demande une preuve : elle la donne par code.
    parcours.vieillit_la_preuve(lea.id)
    refus = await parcours.envoie("DELETE", "/api/v1/me", session_du_code)
    assert (refus.status_code, refus.json()["code"]) == (403, "reauthentification_requise")
    await parcours.prouve(session_du_code, adresse)

    # Avant de partir, une clé neuve et un code demandé sur un autre appareil, jamais saisi.
    cle_neuve, _ = await parcours.enregistre_une_cle(session_du_code)
    demande_en_vol = await parcours.demande_un_code(adresse)
    code_en_vol = parcours.dernier_code(adresse, "connexion").code

    suppression = await parcours.envoie("DELETE", "/api/v1/me", session_du_code)
    assert suppression.status_code == 204, suppression.text

    # Son compte, ses sessions, ses codes et ses clés sont partis : ni la clé ni le code n'ouvrent plus rien.
    for table in (
        "login_session",
        "login_code",
        "webauthn_credential",
        "webauthn_challenge",
        "webauthn_user",
    ):
        assert not parcours.existe(f"select 1 from public.{table} where person_id = %s", lea.id), table  # noqa: S608
    assert not parcours.existe("select 1 from auth.users where id = %s", lea.id)
    assert (await parcours.connexion_par_cle(cle_neuve)).status_code == 401
    corps = {"method": "email_code", "email": adresse, "code_request_id": demande_en_vol, "code": code_en_vol}
    assert (await parcours.envoie("POST", "/api/v1/sessions", json=corps)).status_code in (400, 401)
    foyer = (await parcours.lit("/api/v1/household", session_de_sam)).json()
    assert [m["id"] for m in foyer["members"]] == [str(parcours.sam.id)]


async def test_le_dernier_compte_supprime_emporte_ses_invitations_en_attente(
    parcours: ParcoursSansMotDePasse,
) -> None:
    sam = parcours.sam
    session_de_sam = parcours.banc.fabrique.session(sam.id).jeton
    invitation, jeton = await parcours.invite(session_de_sam, parcours.adresse_neuve())

    await parcours.prouve(session_de_sam, sam.adresse)
    assert (await parcours.envoie("DELETE", "/api/v1/me", session_de_sam)).status_code == 204

    # Seul, Sam emporte le foyer, et le lien avec lui : il n'ouvre plus rien, il n'en reste aucune trace.
    assert (await parcours.envoie("POST", INSPECTION, json={"token": jeton})).status_code == 404
    assert not parcours.existe("select 1 from public.invite_link where id = %s", invitation)


class Kamil:
    """Ce que Kamil colle ou tape pendant la course de l'essai, lu ici dans la boîte de test."""

    def __init__(self, parcours: ParcoursSansMotDePasse) -> None:
        self.parcours = parcours

    def __call__(self, question: str) -> str:
        boite = self.parcours.boite
        if "Authentication-Results" in question:
            return AUTHENTIFICATION
        if "lien" in question:
            return boite.invitations[-1].lien
        return [m for m in boite.codes if m.but == "connexion"][-1].code

    def suit_les_adresses(self) -> None:
        for adresse in {m.destinataire for m in self.parcours.boite.invitations}:
            self.parcours.suit(adresse)


async def course_locale(parcours: ParcoursSansMotDePasse, **options: bool) -> tuple[int, list[str]]:
    """La course de `ops/parcours_sans_mot_de_passe.py`, contre l'API et la base locales."""
    kamil, lignes = Kamil(parcours), []
    sortie = await course_d_essai.course_entiere(
        parcours.banc.client(),
        course_d_essai.Base(parcours.banc.fabrique.admin),
        course_d_essai.Cible(ORIGINE, "localhost"),
        "kamil@example.com",
        kamil,
        lignes.append,
        mesures=3,
        **options,
    )
    kamil.suit_les_adresses()
    return sortie, lignes


async def test_la_course_de_l_essai_prouve_chaque_etape_et_ne_laisse_rien(
    parcours: ParcoursSansMotDePasse,
) -> None:
    base = course_d_essai.Base(parcours.banc.fabrique.admin)
    avant = base.creation_de_foyer()
    # Ouverte, la création de foyer se referme au foyer que la course pose en administrateur : elle la rouvre.
    base.retablit_la_creation_de_foyer({"enabled": True})
    try:
        sortie, lignes = await course_locale(parcours)

        assert sortie == 0, lignes
        assert [ligne.split(".")[0] for ligne in lignes if ligne[:1].isdigit()] == [
            str(n) for n in range(1, 9)
        ]
        assert not any("sans verdict" not in ligne for ligne in lignes if " : p95 " in ligne)
        assert base.restes() == {"comptes": 0, "foyers": 0, "clés": 0, "liens": 0}
        assert base.creation_de_foyer() == {"enabled": True}
    finally:
        base.retablit_la_creation_de_foyer(avant)


async def test_la_course_de_l_essai_qui_echoue_balaie_ce_qu_elle_a_pose(
    parcours: ParcoursSansMotDePasse,
) -> None:
    base = course_d_essai.Base(parcours.banc.fabrique.admin)
    creation = base.creation_de_foyer()

    sortie, lignes = await course_locale(parcours, echec_provoque=True)

    assert sortie == 1
    assert "ÉCART : Échec provoqué après l'acceptation (--echec-provoque)." in lignes
    assert base.restes() == {"comptes": 0, "foyers": 0, "clés": 0, "liens": 0}
    assert base.creation_de_foyer() == creation
