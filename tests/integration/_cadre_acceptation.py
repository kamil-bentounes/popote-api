"""Un foyer, son hôte, des liens d'invitation et un banc HTTP, pour les tests de l'acceptation.

Les liens s'écrivent en direct dans `invite_link` avec leur adresse ; les comptes des invités sont retirés
à la fin avec leurs compteurs, leurs codes et leurs événements. La boîte de test garde les mails.
"""

# ruff: noqa: S608

import hashlib
import secrets
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import NOM_DU_COOKIE
from _fabrique import Fabrique, SessionDeTest
from pydantic import SecretStr
from test_auth_admin_local import ENV_LOCAL
from test_connexion import ECRITURE, Banc
from test_verifie_mot_de_passe import Comptes

from popote_api.infra.auth_admin import AuthAdmin, AuthIndisponible, CompteDejaExistant
from popote_api.infra.db import Base
from popote_api.infra.mails import BoiteDeTest

INSPECTION = "/api/v1/invitations/inspections"
CODES = "/api/v1/invitations/codes"
ACCEPTATION = "/api/v1/invitations/acceptances"
COUPE_CIRCUIT = "delete from public.login_throttle where scope = 'mail_global'"


class EspionAuth(AuthAdmin):
    """Le vrai client d'Auth local, qui se souvient de ses appels et qu'un test peut faire échouer."""

    def __init__(self) -> None:
        url, cle = ENV_LOCAL.get("POPOTE_SUPABASE_URL"), ENV_LOCAL.get("POPOTE_SUPABASE_SECRET_KEY")
        if not url or not cle:
            pytest.fail("Pas de .env local : lancer `bash ops/env-local.sh` (pile Supabase locale démarrée).")
        super().__init__(url, SecretStr(cle))
        self.creations: list[str] = []
        self.neutralisations: list[UUID] = []
        self.suppressions: list[UUID] = []
        self.panne_creation = False
        self.panne_apres_creation = False
        self.panne_neutralisation = False
        self.course_adresse: Callable[[str], None] | None = None

    async def cree_compte(self, email: str, mot_de_passe: str | None = None) -> UUID:
        self.creations.append(email)
        if self.panne_creation:
            raise AuthIndisponible("panne simulée")
        if self.course_adresse is not None:  # un autre acceptant passe avant : le compte existe déjà
            self.course_adresse(email)
            raise CompteDejaExistant("course simulée")
        identifiant = await super().cree_compte(email, mot_de_passe)
        if self.panne_apres_creation:  # le compte existe, la réponse s'est perdue
            raise AuthIndisponible("réponse perdue")
        return identifiant

    async def neutralise_le_mot_de_passe(self, identifiant: UUID) -> None:
        self.neutralisations.append(identifiant)
        if self.panne_neutralisation:
            raise AuthIndisponible("panne simulée")
        await super().neutralise_le_mot_de_passe(identifiant)

    async def supprime_compte(self, identifiant: UUID) -> None:
        self.suppressions.append(identifiant)
        await super().supprime_compte(identifiant)

    @property
    def appels(self) -> int:
        return len(self.creations) + len(self.neutralisations)


@dataclass(frozen=True, slots=True)
class LienDeTest:
    jeton: str
    id: UUID
    adresse: str
    empreinte: bytes


class Cadre:
    def __init__(self, banc: Banc, fabrique: Fabrique) -> None:
        self.banc, self.fabrique = banc, fabrique
        self.foyer = fabrique.foyer()
        self.hote = fabrique.personne(self.foyer)
        self.liens: list[UUID] = []
        self.reprises: list[bytes] = []
        self.adresses: list[str] = []
        self.auth = EspionAuth()
        banc.app.state.auth_admin = self.auth
        banc.cles.append(banc.empreintes.cle_ip_requise(banc.ip))

    def lien(self, *, adresse: str | None = None, **colonnes: Any) -> LienDeTest:
        jeton = secrets.token_urlsafe(32)
        empreinte = hashlib.sha256(jeton.encode("ascii")).digest()
        texte = adresse or self.adresse()
        valeurs: dict[str, Any] = {
            "household_id": self.foyer,
            "created_by": self.hote.id,
            "token_hash": empreinte,
            "invited_email": texte,
            "invited_first_name": "Léa",
            "created_at": "now() - interval '1 day'",
        } | colonnes
        evaluees = {n: v for n, v in valeurs.items() if isinstance(v, str) and v.startswith("now()")}
        liees = {n: v for n, v in valeurs.items() if n not in evaluees}
        (ligne,) = self.banc.lignes(
            f"insert into public.invite_link ({', '.join(liees | evaluees)})"
            f" values ({', '.join(['%s'] * len(liees))}{''.join(', ' + v for v in evaluees.values())})"
            " returning id",
            *liees.values(),
        )
        self.liens.append(ligne[0])
        self.reprises.append(self.banc.empreintes.cle_compte_requise(texte))
        self.banc.cles.append(self.banc.empreintes.cle_lien_requise(ligne[0]))
        self.banc.cles.append(self.banc.empreintes.cle_de_code_d_invitation_requise(ligne[0]))
        return LienDeTest(jeton, ligne[0], texte, empreinte)

    def adresse(self) -> str:
        adresse = f"invite-{uuid4().hex[:10]}@test.local"
        self.adresses.append(adresse)
        return adresse

    @property
    def boite(self) -> BoiteDeTest:
        mails = self.banc.app.state.mails
        assert isinstance(mails, BoiteDeTest)
        return mails

    async def post(self, chemin: str, corps: dict[str, Any], **entetes: str) -> httpx.Response:
        return await self.banc.client().post(chemin, json=corps, headers=ECRITURE | entetes)

    async def demande_le_code(self, jeton: str) -> httpx.Response:
        return await self.post(CODES, {"token": jeton})

    def compte(
        self,
        *,
        hachage: bool = False,
        profil: bool = False,
        foyer: UUID | None = None,
        adresse: str | None = None,
        **colonnes: Any,
    ) -> tuple[UUID, str]:
        """Un compte déjà là : par défaut un orphelin sans profil ni hachage."""
        texte, identifiant = adresse or self.adresse(), uuid4()
        valeurs = {
            "email": texte,
            "encrypted_password": "$2a$10$TomZERTB2nLik39KZPllf.Hj5WyG1pEvK9axxrIM7a3IdbHay1/Q2"
            if hachage
            else "",
        } | colonnes
        self.fabrique.admin.execute(
            "insert into auth.users (instance_id, id, aud, role, email_confirmed_at, created_at, updated_at,"
            " confirmation_token, recovery_token, email_change_token_new, email_change,"
            " email_change_token_current, phone_change, phone_change_token, reauthentication_token, "
            + ", ".join(valeurs)
            + ") values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated', now(),"
            " now(), now(), '', '', '', '', '', '', '', '', " + ", ".join(["%s"] * len(valeurs)) + ")",
            (identifiant, *valeurs.values()),
        )
        if profil:
            self.fabrique.admin.execute(
                "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'x')",
                (identifiant, foyer or self.foyer),
            )
        return identifiant, texte

    def comptes_de(self, adresse: str) -> list[UUID]:
        return [
            r[0]
            for r in self.banc.lignes("select id from auth.users where lower(email) = %s", adresse.lower())
        ]

    def membres(self) -> int:
        ligne = self.banc.lignes(
            "select count(*) from public.user_profile where household_id = %s", self.foyer
        )
        return int(ligne[0][0])

    def etat_du_lien(self, lien: UUID) -> tuple[Any, ...]:
        (ligne,) = self.banc.lignes(
            "select accepted_at is not null, accepted_by, invited_email, revoked_at is not null"
            " from public.invite_link where id = %s",
            lien,
        )
        return ligne

    async def accepte(self, jeton: str, **plus: Any) -> httpx.Response:
        return await self.post(ACCEPTATION, {"token": jeton} | plus)

    async def accepte_avec_la_session(
        self, jeton: str, session: SessionDeTest, **plus: Any
    ) -> httpx.Response:
        return await self.post(
            ACCEPTATION, {"token": jeton} | plus, Cookie=f"{NOM_DU_COOKIE}={session.jeton}"
        )

    async def inspecte(self, jeton: str) -> httpx.Response:
        return await self.post(INSPECTION, {"token": jeton})

    async def avec_le_code(self, lien: LienDeTest) -> dict[str, Any]:
        """Demande le code du lien ; rend `code_request_id` et `code` (lu dans la boîte)."""
        reponse = await self.demande_le_code(lien.jeton)
        assert reponse.status_code == 202, reponse.text
        return {"code_request_id": reponse.json()["code_request_id"], "code": self.boite.codes[-1].code}

    def codes_du_lien(self, lien: UUID) -> list[tuple[Any, ...]]:
        return self.banc.lignes(
            "select id, code_hash, attempts, used_at, revoked_at from public.login_code"
            " where invitation_id = %s order by created_at, id",
            lien,
        )

    def nettoie(self) -> None:
        admin = self.fabrique.admin
        ids = [
            r[0]
            for r in admin.execute(
                "select id from auth.users where lower(email) = any(%s)",
                ([a.lower() for a in self.adresses],),
            ).fetchall()
        ]
        admin.execute(
            "delete from public.security_event where person_id = any(%s) or invitation_id = any(%s)",
            (ids, self.liens),
        )
        admin.execute("delete from public.reprise_en_cours where key = any(%s)", (self.reprises,))
        admin.execute("delete from public.user_profile where id = any(%s)", (ids,))
        admin.execute("delete from public.login_throttle where key = any(%s)", (self.banc.cles,))
        admin.execute("delete from auth.users where id = any(%s)", (ids,))


@pytest.fixture
async def cadre_de(base: Base, fabrique: Fabrique) -> AsyncIterator[Callable[..., Cadre]]:
    cadres: list[Cadre] = []
    fabrique.admin.execute(COUPE_CIRCUIT)

    def cree(**reglages: Any) -> Cadre:
        banc = Banc(
            base,
            fabrique,
            Comptes(fabrique),
            **({"invitation_essais_par_ip": 10000, "mail_provider": "local"} | reglages),
        )
        cadres.append(Cadre(banc, fabrique))
        return cadres[-1]

    yield cree
    for cadre in cadres:
        cadre.nettoie()
        cadre.banc.nettoie()
    fabrique.admin.execute(COUPE_CIRCUIT)


@pytest.fixture
def cadre(cadre_de: Callable[..., Cadre]) -> Cadre:
    return cadre_de()
