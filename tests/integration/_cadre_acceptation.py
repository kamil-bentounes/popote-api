"""Un foyer, son hôte, des liens d'invitation et un banc HTTP, pour les tests de l'acceptation.

Les liens s'écrivent en direct dans `invite_link` avec leur adresse ; les comptes des invités sont retirés
à la fin avec leurs compteurs, leurs codes et leurs événements. La boîte de test garde les mails.
"""

import hashlib
import secrets
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _fabrique import Fabrique
from test_connexion import ECRITURE, Banc
from test_verifie_mot_de_passe import Comptes

from popote_api.infra.db import Base
from popote_api.infra.mails import BoiteDeTest

INSPECTION = "/api/v1/invitations/inspections"
CODES = "/api/v1/invitations/codes"
ACCEPTATION = "/api/v1/invitations/acceptances"
COUPE_CIRCUIT = "delete from public.login_throttle where scope = 'mail_global'"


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
        self.adresses: list[str] = []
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
            f"insert into public.invite_link ({', '.join(liees | evaluees)})"  # noqa: S608
            f" values ({', '.join(['%s'] * len(liees))}{''.join(', ' + v for v in evaluees.values())})"
            " returning id",
            *liees.values(),
        )
        self.liens.append(ligne[0])
        self.banc.cles.append(self.banc.empreintes.cle_lien_requise(empreinte))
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
        admin.execute("delete from public.reprise_en_cours")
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
