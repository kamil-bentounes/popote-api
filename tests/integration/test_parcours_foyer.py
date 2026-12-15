"""0.4ter F11 : la vie d'un foyer de deux personnes, de bout en bout, par les seules routes de l'API.

Chaque geste passe par HTTP comme le front le ferait : le mail de l'invitation, les codes de preuve et de
connexion se lisent dans la boîte de test, la tâche quotidienne s'appelle signée, et le vrai Auth de la pile
locale crée et supprime les comptes. Seule l'horloge d'un départ est avancée en base. Données inventées (Sam
et Léa).
"""

# ruff: noqa: F811, F401

import re
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _cadre_acceptation import ACCEPTATION, CODES, Cadre, cadre_de
from _client import NOM_DU_COOKIE
from test_departs_http import base_sans_depart
from test_suppression_route import TOUS_LES_JETONS_VIDES

from popote_api.infra.mails import MessageCode, MessageInvitation
from popote_api.security import signature

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))
import parcours_foyer as course_d_essai
from parcours_sans_mot_de_passe import Cible

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("lance la tâche des départs, qui prend tous les mails dus"),
]

SECRET_INTERNE = "i" * 32
PASSE_QUOTIDIENNE = "/internal/departures/processing"
COOKIE = re.compile(rf"{re.escape(NOM_DU_COOKIE)}=([^;]+)")
LIEN = re.compile(r"http://localhost:5173/invitation#([A-Za-z0-9_-]{43})")


@dataclass(frozen=True, slots=True)
class Personne:
    id: UUID
    adresse: str
    prenom: str


class Parcours:
    """Le banc de l'acceptation, plus les gestes d'une personne connectée : prouver, inviter, se connecter."""

    def __init__(self, cadre: Cadre) -> None:
        self.cadre, self.banc, self.boite = cadre, cadre.banc, cadre.boite
        self.debut = self._instant_de_la_base()
        admin = self.banc.fabrique.admin
        # GoTrue ne lit pas une ligne de la fabrique dont les jetons sont NULL : Sam supprimera son compte.
        admin.execute(TOUS_LES_JETONS_VIDES, (cadre.hote.id,))
        (ligne,) = self.banc.lignes(
            "select u.email, p.display_name from auth.users u join public.user_profile p on p.id = u.id"
            " where u.id = %s",
            cadre.hote.id,
        )
        self.sam = Personne(cadre.hote.id, str(ligne[0]), str(ligne[1]))
        self.suit(self.sam.adresse)

    def _instant_de_la_base(self) -> datetime:
        (ligne,) = self.banc.lignes("select clock_timestamp()")
        instant: datetime = ligne[0]
        return instant

    def suit(self, adresse: str) -> None:
        """Les compteurs de cette adresse seront retirés à la fin."""
        empreintes = self.banc.empreintes
        self.banc.cles += [empreintes.cle_compte_requise(adresse), self.banc.suit(adresse)]

    def adresse_neuve(self) -> str:
        adresse = self.cadre.adresse()
        self.suit(adresse)
        return adresse

    def personne(self, adresse: str) -> Personne:
        (ligne,) = self.banc.lignes(
            "select u.id, p.display_name from auth.users u left join public.user_profile p on p.id = u.id"
            " where lower(u.email) = %s",
            adresse.lower(),
        )
        return Personne(ligne[0], adresse, str(ligne[1]))

    async def envoie(
        self, methode: str, chemin: str, session: str | None = None, **plus: Any
    ) -> httpx.Response:
        entetes = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"} | plus.pop("headers", {})
        if session is not None:
            entetes["Cookie"] = f"{NOM_DU_COOKIE}={session}"
        return await self.banc.client().request(methode, chemin, headers=entetes, **plus)

    def dernier_code(self, adresse: str, but: str) -> MessageCode:
        return [m for m in self.boite.codes if m.destinataire == adresse and m.but == but][-1]

    def derniere_invitation(self, adresse: str) -> MessageInvitation:
        return [m for m in self.boite.invitations if m.destinataire == adresse][-1]

    async def prouve(self, session: str, adresse: str) -> None:
        """La preuve par code d'un geste sensible : le code arrive dans la boîte et se recopie."""
        demande = await self.envoie("POST", "/api/v1/me/reauthentication-codes", session)
        assert demande.status_code == 202, demande.text
        corps = {
            "method": "email_code",
            "code_request_id": demande.json()["code_request_id"],
            "code": self.dernier_code(adresse, "reauth").code,
        }
        reponse = await self.envoie("POST", "/api/v1/me/reauthentication", session, json=corps)
        assert reponse.status_code == 204, reponse.text

    async def invite(self, session: str, adresse: str) -> tuple[UUID, str]:
        """L'hôte invite par mail : rend l'invitation et le jeton lu dans le lien du mail."""
        reponse = await self.envoie(
            "POST",
            "/api/v1/me/invitations",
            session,
            json={"first_name": "Léa", "email": adresse},
            headers={"Idempotency-Key": f'"{uuid4().hex}"'},
        )
        assert reponse.status_code == 201, reponse.text
        return UUID(reponse.json()["id"]), self.jeton_du_mail(adresse)

    def jeton_du_mail(self, adresse: str) -> str:
        trouve = LIEN.fullmatch(self.derniere_invitation(adresse).lien)
        assert trouve is not None
        return trouve.group(1)

    async def accepte(self, jeton: str, session: str | None = None) -> str:
        """Accepte depuis le lien du mail ; rend la session neuve que pose le cookie."""
        reponse = await self.envoie("POST", ACCEPTATION, session, json={"token": jeton, "first_name": "Léa"})
        assert reponse.status_code == 201, reponse.text
        return self.session_posee(reponse)

    async def se_connecte(self, adresse: str) -> str:
        """Le code de connexion demandé par mail, puis recopié."""
        demande = await self.envoie("POST", "/api/v1/login-codes", json={"email": adresse})
        assert demande.status_code == 202, demande.text
        corps = {
            "method": "email_code",
            "email": adresse,
            "code_request_id": demande.json()["code_request_id"],
            "code": self.dernier_code(adresse, "connexion").code,
        }
        reponse = await self.envoie("POST", "/api/v1/sessions", json=corps)
        assert reponse.status_code == 201, reponse.text
        return self.session_posee(reponse)

    @staticmethod
    def session_posee(reponse: httpx.Response) -> str:
        trouve = COOKIE.search(reponse.headers["set-cookie"])
        assert trouve is not None
        return trouve.group(1)

    async def lit(self, chemin: str, session: str) -> httpx.Response:
        return await self.envoie("GET", chemin, session)

    async def passe_quotidienne(self) -> dict[str, Any]:
        """La tâche quotidienne, appelée comme `pg_net` l'appelle : le corps `{}`, signé."""
        corps = b"{}"
        valeur = signature.signe(
            SECRET_INTERNE.encode(), "POST", PASSE_QUOTIDIENNE.encode(), corps, int(time.time())
        )
        reponse = await self.banc.client().post(
            PASSE_QUOTIDIENNE,
            content=corps,
            headers={signature.EN_TETE: valeur, "Content-Type": "application/json"},
        )
        assert reponse.status_code == 200, reponse.text
        bilan: dict[str, Any] = reponse.json()
        return bilan

    def avance_le_depart(self, personne: UUID, jours: int) -> None:
        self.banc.fabrique.admin.execute(
            "update public.account_departure set left_at = left_at - make_interval(days => %(j)s),"
            " scheduled_deletion_at = scheduled_deletion_at - make_interval(days => %(j)s)"
            " where person_id = %(p)s",
            {"j": jours, "p": personne},
        )

    def depart(self, personne: UUID) -> tuple[Any, ...] | None:
        lignes = self.banc.lignes(
            "select left_reason, removed_by from public.account_departure where person_id = %s", personne
        )
        return lignes[0] if lignes else None

    def existe(self, requete: str, *args: object) -> bool:
        (ligne,) = self.banc.lignes(f"select exists({requete})", *args)
        return bool(ligne[0])

    def nettoie(self) -> None:
        """Les événements et les mails nés pendant le parcours : la course est `serie`, seule à écrire."""
        admin = self.banc.fabrique.admin
        admin.execute("delete from public.security_event where occurred_at >= %s", (self.debut,))
        admin.execute("delete from public.mail_outbox where created_at >= %s", (self.debut,))


@pytest.fixture
def parcours(cadre_de: Callable[..., Cadre], base_sans_depart: None) -> Iterator[Parcours]:
    courant = Parcours(cadre_de(internal_secret=SECRET_INTERNE, public_base_url="http://localhost:5173"))
    yield courant
    courant.nettoie()


async def test_inviter_partir_revenir_etre_retiree_puis_le_dernier_compte_emporte_le_foyer(
    parcours: Parcours,
) -> None:
    sam = parcours.sam
    session_de_sam = parcours.banc.fabrique.session(sam.id).jeton
    adresse_de_lea = parcours.adresse_neuve()

    # Sam invite Léa par mail ; elle accepte depuis le lien et entre dans le foyer.
    _, jeton = await parcours.invite(session_de_sam, adresse_de_lea)
    session_de_lea = await parcours.accepte(jeton)
    lea = parcours.personne(adresse_de_lea)
    foyer = await parcours.lit("/api/v1/household", session_de_lea)
    assert foyer.status_code == 200, foyer.text
    assert {m["id"] for m in foyer.json()["members"]} == {str(sam.id), str(lea.id)}

    # Léa part, preuve à l'appui : Sam est prévenu, elle garde sa session et voit sa sortie.
    await parcours.prouve(session_de_lea, adresse_de_lea)
    depart = await parcours.envoie("POST", "/api/v1/me/household-departure", session_de_lea)
    assert depart.status_code == 200, depart.text
    assert [(m.destinataire, m.prenom_parti) for m in parcours.boite.departs] == [(sam.adresse, "Léa")]
    moi = (await parcours.lit("/api/v1/me", session_de_lea)).json()
    vue = (moi["household"], moi["left_reason"], moi["other_member_first_name"])
    assert vue == (None, "left", sam.prenom)
    assert moi["scheduled_deletion_at"] == depart.json()["scheduled_deletion_at"]
    assert (await parcours.lit("/api/v1/household", session_de_lea)).json()["code"] == "aucun_foyer"

    # Sans foyer, elle télécharge la copie faite à son départ.
    sortie = await parcours.lit("/api/v1/me/export/sortie", session_de_lea)
    assert sortie.status_code == 200, sortie.text
    [element] = sortie.json()["items"]
    assert (element["left_reason"], element["other_member_id"]) == ("left", str(sam.id))

    # Sept jours avant l'effacement, la tâche quotidienne lui écrit une fois.
    parcours.avance_le_depart(lea.id, 24)
    bilan = await parcours.passe_quotidienne()
    assert (bilan["reminders_sent"], bilan["accounts_erased"]) == (1, 0)
    assert [m.destinataire for m in parcours.boite.rappels] == [adresse_de_lea]

    # Sam la réinvite ; elle accepte avec sa session : son effacement est annulé.
    _, jeton = await parcours.invite(session_de_sam, adresse_de_lea)
    session_de_lea = await parcours.accepte(jeton, session_de_lea)
    assert parcours.depart(lea.id) is None
    assert (await parcours.lit("/api/v1/household", session_de_lea)).status_code == 200

    # Sam la retire, preuve à l'appui : ses sessions tombent et elle reçoit le mail du retrait.
    await parcours.prouve(session_de_sam, sam.adresse)
    retrait = await parcours.envoie("DELETE", f"/api/v1/household/members/{lea.id}", session_de_sam)
    assert retrait.status_code == 204, retrait.text
    assert parcours.depart(lea.id) == ("removed", sam.id)
    assert [m.destinataire for m in parcours.boite.retraits] == [adresse_de_lea]
    assert (await parcours.lit("/api/v1/me", session_de_lea)).status_code == 401
    assert not parcours.existe(
        "select 1 from public.login_session where person_id = %s and revoked_at is null", lea.id
    )

    # Elle se reconnecte par code : son compte vit encore, le foyer ne se lit plus.
    session_de_lea = await parcours.se_connecte(adresse_de_lea)
    moi = (await parcours.lit("/api/v1/me", session_de_lea)).json()
    assert (moi["household"], moi["left_reason"]) == (None, "removed")
    for chemin in ("/api/v1/household", "/api/v1/shopping-list"):
        lecture = await parcours.lit(chemin, session_de_lea)
        assert (lecture.status_code, lecture.json()["code"]) == (403, "aucun_foyer"), chemin
    assert (await parcours.lit("/api/v1/me/invitations", session_de_lea)).json()["items"] == []

    # Seul dans son foyer, Sam supprime son compte : le foyer part avec lui, Léa n'y perd rien.
    await parcours.prouve(session_de_sam, sam.adresse)
    suppression = await parcours.envoie("DELETE", "/api/v1/me", session_de_sam)
    assert suppression.status_code == 204, suppression.text
    assert not parcours.existe("select 1 from auth.users where id = %s", sam.id)
    assert not parcours.existe("select 1 from public.household where id = %s", parcours.cadre.foyer)
    assert parcours.existe("select 1 from auth.users where id = %s", lea.id)
    assert len(parcours.boite.departs) == 1  # seul, Sam n'a personne à prévenir


async def test_sam_supprime_son_compte_et_lea_devient_responsable_et_le_sait(parcours: Parcours) -> None:
    sam = parcours.sam
    session_de_sam = parcours.banc.fabrique.session(sam.id).jeton
    adresse_de_lea = parcours.adresse_neuve()
    _, jeton = await parcours.invite(session_de_sam, adresse_de_lea)
    session_de_lea = await parcours.accepte(jeton)
    lea = parcours.personne(adresse_de_lea)
    assert (await parcours.lit("/api/v1/me", session_de_lea)).json()["role"] == "member"

    await parcours.prouve(session_de_sam, sam.adresse)
    assert (await parcours.envoie("DELETE", "/api/v1/me", session_de_sam)).status_code == 204

    avis = [(m.destinataire, m.prenom_parti) for m in parcours.boite.departs]
    assert avis == [(adresse_de_lea, sam.prenom)]
    moi = (await parcours.lit("/api/v1/me", session_de_lea)).json()
    assert (moi["role"], moi["household"]["id"]) == ("owner", str(parcours.cadre.foyer))
    foyer = (await parcours.lit("/api/v1/household", session_de_lea)).json()
    assert [m["id"] for m in foyer["members"]] == [str(lea.id)]
    assert (await parcours.lit("/api/v1/me", session_de_sam)).status_code == 401


async def test_le_lien_expire_l_invitee_en_redemande_un_sam_renvoie_et_elle_accepte(
    parcours: Parcours,
) -> None:
    sam = parcours.sam
    session_de_sam = parcours.banc.fabrique.session(sam.id).jeton
    adresse_de_lea = parcours.adresse_neuve()
    invitation, perime = await parcours.invite(session_de_sam, adresse_de_lea)
    parcours.banc.cles.append(parcours.banc.empreintes.cle_de_renouvellement_requise(perime))
    parcours.banc.fabrique.admin.execute(
        "update public.invite_link set created_at = now() - interval '9 days',"
        " last_sent_at = now() - interval '9 days', expires_at = now() - interval '2 days' where id = %s",
        (invitation,),
    )
    refus = await parcours.envoie("POST", CODES, json={"token": perime})
    assert (refus.status_code, refus.json()["code"]) == (410, "invitation_expiree")

    # L'invitée redemande un lien : Sam reçoit le mail et le voit dans sa liste.
    demande = await parcours.envoie("POST", "/api/v1/invitations/renewal-requests", json={"token": perime})
    assert demande.status_code == 202, demande.text
    assert [(m.destinataire, m.prenom_demandeur) for m in parcours.boite.demandes_de_lien] == [
        (sam.adresse, "Léa")
    ]
    liste = (await parcours.lit("/api/v1/me/invitations", session_de_sam)).json()["items"]
    [ligne] = [i for i in liste if i["id"] == str(invitation)]
    assert ligne["status"] == "expired" and ligne["renewal_requested_at"] is not None

    # Sam renvoie : un nouveau lien part, l'ancien reste mort, le nouveau fait entrer Léa.
    renvoi = await parcours.envoie(
        "POST",
        f"/api/v1/me/invitations/{invitation}/deliveries",
        session_de_sam,
        headers={"Idempotency-Key": f'"{uuid4().hex}"'},
    )
    assert renvoi.status_code == 201, renvoi.text
    nouveau = parcours.jeton_du_mail(adresse_de_lea)
    assert nouveau != perime
    assert (await parcours.envoie("POST", CODES, json={"token": perime})).status_code in (404, 410)
    session_de_lea = await parcours.accepte(nouveau)
    foyer = (await parcours.lit("/api/v1/household", session_de_lea)).json()
    assert {m["id"] for m in foyer["members"]} == {str(sam.id), str(parcours.personne(adresse_de_lea).id)}


async def course_locale(parcours: Parcours, **options: bool) -> tuple[int, list[str]]:
    """La course de `ops/parcours_foyer.py`, contre l'API et la base locales ; la passe quotidienne y est
    appelée signée, comme `pg_net` l'appelle (la planification ne joint pas l'API du banc)."""
    boite, lignes = parcours.boite, list[str]()

    async def passe_signee() -> course_d_essai.DeparturesPass:
        debut = time.perf_counter()
        nombres = await parcours.passe_quotidienne()
        return course_d_essai.DeparturesPass(nombres, time.perf_counter() - debut)

    sortie = await course_d_essai.full_run(
        parcours.banc.client(),
        course_d_essai.Database(parcours.banc.fabrique.admin),
        Cible("http://localhost:5173", "localhost"),
        "kamil@example.com",
        lambda _question: boite.invitations[-1].lien,
        lignes.append,
        passe_signee,
        measures=3,
        **options,
    )
    for adresse in {m.destinataire for m in boite.invitations}:
        parcours.suit(adresse)
    return sortie, lignes


async def test_la_course_de_l_essai_prouve_chaque_etape_et_ne_laisse_rien(parcours: Parcours) -> None:
    base = course_d_essai.Database(parcours.banc.fabrique.admin)
    avant = base.household_creation()
    # Ouverte, la création de foyer se referme au foyer que la course pose en administrateur : elle la rouvre.
    base.restore_household_creation({"enabled": True})
    try:
        sortie, lignes = await course_locale(parcours)

        assert sortie == 0, lignes
        assert [ligne.split(".")[0] for ligne in lignes if ligne[:1].isdigit()] == [
            str(n) for n in range(1, 11)
        ]
        boite = parcours.boite
        recus = (boite.invitations, boite.departs, boite.rappels, boite.retraits)
        assert [len(mails) for mails in recus] == [2, 1, 1, 1]
        assert not any(base.leftovers([]).values())
        assert base.household_creation() == {"enabled": True}
    finally:
        base.restore_household_creation(avant)


async def test_la_course_de_l_essai_qui_echoue_balaie_ce_qu_elle_a_pose(parcours: Parcours) -> None:
    base = course_d_essai.Database(parcours.banc.fabrique.admin)
    creation = base.household_creation()

    sortie, lignes = await course_locale(parcours, provoked_failure=True)

    assert sortie == 1
    assert "ÉCART : Échec provoqué après l'acceptation (--echec-provoque)." in lignes
    assert not any(base.leftovers([]).values())
    assert base.household_creation() == creation


async def test_la_course_s_arrete_avant_une_passe_qui_toucherait_un_autre_depart(parcours: Parcours) -> None:
    admin, autre = parcours.banc.fabrique.admin, uuid4()
    admin.execute(
        "insert into auth.users (instance_id, id, aud, role, email, created_at, updated_at) values"
        " ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated', %s, now(), now())",
        (autre, f"partie-{autre.hex}@example.com"),
    )
    try:
        admin.execute(
            "insert into public.account_departure (person_id, left_reason, left_at, scheduled_deletion_at)"
            " values (%s, 'left', now() - interval '600 hours', now() + interval '120 hours')",
            (autre,),
        )
        base = course_d_essai.Database(admin)

        sortie, lignes = await course_locale(parcours)

        assert sortie == 1
        assert "ÉCART : La passe traiterait aussi 1 autre(s) départ(s) de l'essai : course arrêtée." in lignes
        assert not parcours.boite.rappels
        assert not any(base.leftovers([]).values())
    finally:
        admin.execute("delete from auth.users where id = %s", (autre,))
