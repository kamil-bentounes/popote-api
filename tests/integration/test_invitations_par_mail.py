"""0.4bis S12a : l'invitation par mail, côté hôte (création, envoi) et côté invité (lecture du lien).

Contre la base locale, boîte de test en mémoire : aucun mail ne part. Le mail s'envoie APRÈS la réponse et
la validation de la transaction ; son sort se note ensuite. Données inventées.
"""

import asyncio
import hashlib
import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne
from fastapi import FastAPI

from popote_api.infra.db import Base
from popote_api.infra.mails import BoiteDeTest, MessageInvitation

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
CHEMIN = "/api/v1/me/invitations"
INSPECTION = "/api/v1/invitations/inspections"
POIVRE = "p" * 32
CHAMPS_CREATION = {"id", "first_name", "email", "status", "mail", "expires_at"}
CREE_A = "select * from private.cree_invitation_par_mail(%s, %s, %s, %s, %s)"
LIGNE = (
    "select invited_first_name, invited_email, mail_state, mail_sent_at, last_sent_at, resend_count,"
    " opened_at, delivered_by_host, expires_at, revoked_at from public.invite_link where id = %s"
)


@pytest.fixture(autouse=True)
def compteurs_propres(fabrique: Fabrique) -> Iterator[None]:
    supprime = "delete from public.login_throttle where scope = 'mail_global'"
    fabrique.admin.execute(supprime)
    yield
    fabrique.admin.execute(supprime)


@pytest.fixture
def app(base: Base, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    return application_de_test(
        base,
        monkeypatch,
        identity_pepper=POIVRE,
        public_base_url="http://localhost:5173",
        mail_provider="local",
        # Le client de test a l'adresse de tous les autres : son créneau d'inspection est commun à la base.
        invitation_essais_par_ip=10000,
    )


@pytest.fixture
def client(app: FastAPI) -> httpx.AsyncClient:
    return client_de(app)


@pytest.fixture
def moi(fabrique: Fabrique) -> Iterator[Personne]:
    personne = fabrique.personne(fabrique.foyer())
    fabrique.admin.execute(
        "update public.user_profile set display_name = 'Camille' where id = %s", (personne.id,)
    )
    yield personne
    fabrique.admin.execute("delete from public.security_event where person_id = %s", (personne.id,))


def boite(app: FastAPI) -> BoiteDeTest:
    mails = app.state.mails
    assert isinstance(mails, BoiteDeTest)
    return mails


def adresse() -> str:
    return f"invite-{uuid4().hex[:10]}@invites.test"


def empreinte() -> bytes:
    return hashlib.sha256(uuid4().bytes).digest()


async def invite(
    client: httpx.AsyncClient,
    fabrique: Fabrique,
    personne: UUID,
    *,
    cle: str | None = None,
    corps: dict[str, Any] | None = None,
) -> httpx.Response:
    en_tetes = cookie(fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": cle or f'"{uuid4().hex}"'}
    return await client.post(
        CHEMIN, headers=en_tetes, json=corps or {"first_name": "Léa", "email": adresse()}
    )


def lignes(fabrique: Fabrique, foyer: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select id, token_hash, created_by, created_at, expires_at from public.invite_link"
        " where household_id = %s order by created_at",
        (foyer,),
    ).fetchall()


def ligne(fabrique: Fabrique, id_: object) -> tuple[Any, ...]:
    trouvee = fabrique.admin.execute(LIGNE, (id_,)).fetchone()
    assert trouvee is not None
    return trouvee


def jeton_du_lien(message: MessageInvitation) -> str:
    trouve = re.fullmatch(r"http://localhost:5173/invitation#([A-Za-z0-9_-]{43})", message.lien)
    assert trouve is not None
    return trouve.group(1)


class TestValidation:
    @pytest.mark.parametrize(
        "prenom",
        ["", "   ", "Léa2", "Lé@", "https://x.fr", "a" * 31, "Léa<b>", "Léa/Zoé", "Léa:", "Léa\\", "Léa\x07"],
    )
    async def test_un_prenom_refuse_est_422(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, prenom: str
    ) -> None:
        reponse = await invite(client, fabrique, moi.id, corps={"first_name": prenom, "email": adresse()})
        assert reponse.status_code == 422
        assert lignes(fabrique, moi.foyer_id) == []

    @pytest.mark.parametrize(
        "texte", ["", "pas-une-adresse", "a@@b.fr", "marie@gmail", "a b@c.fr", "a@" + "b" * 250 + ".fr"]
    )
    async def test_une_adresse_refusee_est_422(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, texte: str
    ) -> None:
        reponse = await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": texte})
        assert reponse.status_code == 422
        assert lignes(fabrique, moi.foyer_id) == []

    @pytest.mark.parametrize(
        "prenom", ["Zoé", "Anne-Sophie", "Jean Marc", "D\u2019Artagnan", "d'Arc", "Élodie", "Ñuño"]
    )
    async def test_un_prenom_present_able_passe(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, prenom: str
    ) -> None:
        reponse = await invite(client, fabrique, moi.id, corps={"first_name": prenom, "email": adresse()})
        assert reponse.status_code == 201

    async def test_le_prenom_decompose_est_range_en_nfc_et_l_adresse_est_normalisee(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await invite(
            client, fabrique, moi.id, corps={"first_name": "Léa", "email": "  Lea.TEST@Invites.TEST "}
        )
        corps = reponse.json()
        assert reponse.status_code == 201
        assert corps["first_name"] == "Léa"
        stocke = ligne(fabrique, corps["id"])
        assert stocke[0] == "Léa"
        assert stocke[1] == "lea.test@invites.test"

    async def test_une_adresse_en_pleine_largeur_est_normalisee(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await invite(
            client, fabrique, moi.id, corps={"first_name": "Léa", "email": "\uff4c\uff45\uff41@invites.test"}
        )
        assert reponse.status_code == 201
        assert ligne(fabrique, reponse.json()["id"])[1] == "lea@invites.test"

    async def test_un_champ_inconnu_est_422(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await invite(
            client,
            fabrique,
            moi.id,
            corps={"first_name": "Léa", "email": adresse(), "household_id": str(uuid4())},
        )
        assert reponse.status_code == 422


class TestCreationEtEnvoi:
    async def test_cree_une_ligne_et_envoie_un_mail_apres_la_reponse(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        destinataire = adresse()
        reponse = await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": destinataire})
        assert reponse.status_code == 201
        corps = reponse.json()
        assert set(corps) == CHAMPS_CREATION
        assert corps["status"] == "sent"
        assert corps["mail"] == {"state": "queued"}
        assert corps["first_name"] == "Léa"
        assert corps["email"] == destinataire
        assert "token" not in corps
        assert reponse.headers["location"] == f"{CHEMIN}/{corps['id']}"
        assert reponse.headers["cache-control"] == "no-store"
        [(id_, empreinte_du_jeton, cree_par, cree_le, echeance)] = lignes(fabrique, moi.foyer_id)
        assert (str(id_), cree_par) == (corps["id"], moi.id)
        assert abs((echeance - cree_le) - timedelta(days=7)) < timedelta(seconds=5)
        [message] = boite(app).invitations
        assert (message.destinataire, message.prenom_invite, message.prenom_hote) == (
            destinataire,
            "Léa",
            "Camille",
        )
        assert bytes(empreinte_du_jeton) == hashlib.sha256(jeton_du_lien(message).encode("ascii")).digest()

    async def test_le_fournisseur_a_pris_le_mail_la_ligne_le_dit(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        corps = (await invite(client, fabrique, moi.id)).json()
        stocke = ligne(fabrique, corps["id"])
        assert stocke[2] == "accepted_by_provider"
        assert stocke[3] is not None
        assert stocke[5] == 0
        assert stocke[7] is False
        assert [
            e[0]
            for e in fabrique.admin.execute(
                "select kind from public.security_event where person_id = %s order by id", (moi.id,)
            ).fetchall()
        ] == ["invitation_creee", "invitation_envoyee"]

    async def test_le_jeton_n_est_dans_aucune_colonne_ni_journal_ni_idempotence(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await invite(client, fabrique, moi.id)
        jeton = jeton_du_lien(boite(app).invitations[0])
        assert jeton not in reponse.text
        for table in ("public.invite_link", "public.idempotency_key", "public.security_event"):
            texte = repr(fabrique.admin.execute(f"select t::text from {table} t").fetchall())  # noqa: S608
            assert jeton not in texte

    async def test_l_adresse_et_le_prenom_ne_sont_ni_dans_l_idempotence_ni_dans_le_journal(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        destinataire = adresse()
        await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": destinataire})
        corps = fabrique.admin.execute(
            "select convert_from(body, 'UTF8') from public.idempotency_key where person_id = %s", (moi.id,)
        ).fetchone()
        assert corps is not None
        assert destinataire not in corps[0]
        assert "Léa" not in corps[0]
        assert '"email":null' in corps[0]
        assert '"first_name":null' in corps[0]
        evenements = repr(fabrique.admin.execute("select e::text from public.security_event e").fetchall())
        assert destinataire not in evenements

    async def test_un_rejeu_rend_la_meme_reponse_sans_prenom_ni_adresse_et_n_envoie_rien(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        corps = {"first_name": "Léa", "email": adresse()}
        premiere = await invite(client, fabrique, moi.id, cle='"rejeu"', corps=corps)
        rejeu = await invite(client, fabrique, moi.id, cle='"rejeu"', corps=corps)
        assert rejeu.status_code == premiere.status_code == 201
        assert rejeu.json() == premiere.json() | {"email": None, "first_name": None}
        assert len(lignes(fabrique, moi.foyer_id)) == 1
        assert len(boite(app).invitations) == 1

    async def test_sans_cle_c_est_400_et_meme_cle_autre_corps_422(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        sans = await client.post(
            CHEMIN,
            headers=cookie(fabrique.session(moi.id)) | ECRITURE,
            json={"first_name": "Léa", "email": adresse()},
        )
        assert sans.status_code == 400
        await invite(client, fabrique, moi.id, cle='"k"')
        autre = await invite(client, fabrique, moi.id, cle='"k"')
        assert autre.status_code == 422
        assert autre.json()["code"] == "cle_idempotence_reutilisee"

    async def test_l_envoi_a_lieu_apres_la_validation_de_la_transaction(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        vu: list[list[tuple[Any, ...]]] = []

        async def espion(self: BoiteDeTest, message: MessageInvitation) -> None:
            vu.append(
                fabrique.admin.execute(
                    "select mail_state from public.invite_link where household_id = %s", (moi.foyer_id,)
                ).fetchall()
            )

        monkeypatch.setattr(BoiteDeTest, "envoie_l_invitation", espion)
        assert (await invite(client, fabrique, moi.id)).status_code == 201
        assert vu == [[("queued",)]]

    async def test_un_envoi_qui_echoue_laisse_failed_et_la_reponse_intacte(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        boite(app).en_panne = True
        reponse = await invite(client, fabrique, moi.id)
        assert reponse.status_code == 201
        assert reponse.json()["mail"] == {"state": "queued"}
        stocke = ligne(fabrique, reponse.json()["id"])
        assert (stocke[2], stocke[3]) == ("failed", None)
        assert boite(app).invitations == []

    async def test_sans_origine_publique_c_est_503_et_rien_n_est_cree(
        self, base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, moi: Personne
    ) -> None:
        app = application_de_test(base, monkeypatch, identity_pepper=POIVRE, mail_provider="local")
        reponse = await invite(client_de(app), fabrique, moi.id)
        assert (reponse.status_code, reponse.json()["code"]) == (503, "lien_indisponible")
        assert lignes(fabrique, moi.foyer_id) == []
        assert boite(app).invitations == []

    async def test_l_empreinte_gardee_n_est_pas_un_sha256_du_corps(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        corps = {"first_name": "Léa", "email": adresse()}
        reponse = await invite(client, fabrique, moi.id, corps=corps)
        brute = hashlib.sha256()
        for partie in (b"POST", CHEMIN.encode(), b""):
            brute.update(partie + b"\0")
        brute.update(httpx.Request("POST", CHEMIN, json=corps).content)
        gardee = fabrique.admin.execute(
            "select fingerprint from public.idempotency_key where person_id = %s", (moi.id,)
        ).fetchone()
        assert reponse.status_code == 201
        assert gardee is not None
        assert gardee[0] != brute.hexdigest()
        assert re.fullmatch(r"[0-9a-f]{64}", gardee[0])

    @pytest.mark.serie("ouvre le coupe-circuit commun des mails")
    async def test_le_coupe_circuit_global_ouvert_jette_le_mail(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        for _ in range(60):
            fabrique.admin.execute("select private.prend_un_envoi(60, 3600, now())")
        reponse = await invite(client, fabrique, moi.id)
        assert reponse.status_code == 201
        assert ligne(fabrique, reponse.json()["id"])[2] == "failed"
        assert boite(app).invitations == []

    async def test_aucun_journal_ne_porte_l_adresse_le_prenom_ni_le_lien(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        moi: Personne,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        boite(app).en_panne = True
        destinataire = adresse()
        with caplog.at_level(logging.DEBUG):
            await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": destinataire})
        texte = "\n".join(r.getMessage() + repr(r.args) for r in caplog.records)
        assert destinataire not in texte
        assert "Léa" not in texte
        assert "/invitation#" not in texte

    async def test_un_foyer_complet_ou_sans_foyer_n_invite_pas(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        conjoint = fabrique.personne(moi.foyer_id)
        refus = await invite(client, fabrique, moi.id)
        assert (refus.status_code, refus.json()["code"]) == (409, "foyer_complet")
        assert lignes(fabrique, conjoint.foyer_id) == []
        orpheline = uuid4()
        fabrique.admin.execute(
            "insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at,"
            " updated_at) values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated',"
            " 'authenticated', %s, now(), now(), now())",
            (orpheline, f"{orpheline.hex[:12]}@test.local"),
        )
        try:
            sans_foyer = await invite(client, fabrique, orpheline)
            assert (sans_foyer.status_code, sans_foyer.json()["code"]) == (403, "aucun_foyer")
        finally:
            fabrique.admin.execute("delete from auth.users where id = %s", (orpheline,))

    async def test_une_adresse_qui_a_deja_un_compte_est_invitee_comme_une_autre(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        ailleurs = fabrique.personne(fabrique.foyer())
        existante = fabrique.admin.execute(
            "select email from auth.users where id = %s", (ailleurs.id,)
        ).fetchone()
        assert existante is not None
        reponse = await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": existante[0]})
        assert reponse.status_code == 201
        assert len(boite(app).invitations) == 1

    async def test_l_hote_ne_s_invite_pas_a_sa_propre_adresse(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        # Le lien partirait à l'hôte, qui ne peut pas rejoindre son propre foyer : la place resterait prise.
        sienne = fabrique.admin.execute("select email from auth.users where id = %s", (moi.id,)).fetchone()
        assert sienne is not None
        corps = {"first_name": "Léa", "email": f"  {sienne[0].upper()} "}
        refus = await invite(client, fabrique, moi.id, corps=corps)
        assert (refus.status_code, refus.json()["code"]) == (422, "invitation_a_soi_meme")
        assert lignes(fabrique, moi.foyer_id) == []
        assert boite(app).invitations == []


class TestUnLienParAdresse:
    async def test_un_second_lien_pour_la_meme_adresse_est_409(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        corps = {"first_name": "Léa", "email": adresse()}
        assert (await invite(client, fabrique, moi.id, corps=corps)).status_code == 201
        refus = await invite(client, fabrique, moi.id, corps=corps)
        assert (refus.status_code, refus.json()["code"]) == (409, "invitation_deja_en_attente")
        assert len(lignes(fabrique, moi.foyer_id)) == 1
        assert len(boite(app).invitations) == 1

    async def test_la_casse_de_l_adresse_ne_contourne_pas_la_regle(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        texte = adresse()
        await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": texte})
        refus = await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": texte.upper()})
        assert refus.status_code == 409

    @pytest.mark.parametrize("jours_d_echeance", [1, 6])
    async def test_un_lien_echu_pour_la_meme_adresse_est_remplace(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, jours_d_echeance: int
    ) -> None:
        corps = {"first_name": "Léa", "email": adresse()}
        ancien = (await invite(client, fabrique, moi.id, corps=corps)).json()["id"]
        fabrique.admin.execute(
            "update public.invite_link set created_at = now() - interval '8 days',"
            " expires_at = now() - make_interval(days => %s) where id = %s",
            (jours_d_echeance, ancien),
        )
        nouveau = await invite(client, fabrique, moi.id, corps=corps)
        assert nouveau.status_code == 201
        revoque = ligne(fabrique, ancien)
        assert revoque[9] is not None
        assert revoque[1] is None
        assert [
            e[0]
            for e in fabrique.admin.execute(
                "select kind from public.security_event where invitation_id = %s order by id", (ancien,)
            ).fetchall()
        ] == ["invitation_creee", "invitation_envoyee", "invitation_revoquee"]

    async def test_deux_creations_simultanees_pour_la_meme_adresse_n_en_font_qu_une(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        corps = {"first_name": "Léa", "email": adresse()}
        reponses = await asyncio.gather(*(invite(client, fabrique, moi.id, corps=corps) for _ in range(4)))
        assert sorted(r.status_code for r in reponses) == [201, 409, 409, 409]

    async def test_la_meme_adresse_chez_un_autre_foyer_est_independante(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        autre = fabrique.personne(fabrique.foyer())
        corps = {"first_name": "Léa", "email": adresse()}
        assert (await invite(client, fabrique, moi.id, corps=corps)).status_code == 201
        assert (await invite(client, fabrique, autre.id, corps=corps)).status_code == 201


class TestQuota:
    async def test_dix_passent_le_onzieme_est_429_revoquees_comprises(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        for _ in range(10):
            assert (await invite(client, fabrique, moi.id)).status_code == 201
        fabrique.admin.execute(
            "update public.invite_link set revoked_at = now(), invited_email = null where household_id = %s",
            (moi.foyer_id,),
        )
        refus = await invite(client, fabrique, moi.id, cle='"onze"')
        assert (refus.status_code, refus.json()["code"]) == (429, "quota_invitations")
        assert 1 <= int(refus.headers["retry-after"]) <= 86_400
        assert len(lignes(fabrique, moi.foyer_id)) == 10
        assert fabrique.admin.execute(
            "select count(*) from public.idempotency_key where person_id = %s and key = 'onze'", (moi.id,)
        ).fetchone() == (0,)

    async def test_quinze_creations_paralleles_en_laissent_passer_dix(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponses = await asyncio.gather(*(invite(client, fabrique, moi.id) for _ in range(15)))
        assert sorted(r.status_code for r in reponses) == [201] * 10 + [429] * 5
        assert len(lignes(fabrique, moi.foyer_id)) == 10
        assert len(boite(app).invitations) == 10


class TestInspection:
    def lien(self, fabrique: Fabrique, personne: Personne, **colonnes: str) -> tuple[str, UUID]:
        """Un lien d'invitation par mail déjà posé ; `colonnes` : des affectations SQL (`expires_at = …`)."""
        jeton = "j" + uuid4().hex + uuid4().hex[:10]
        creee = fabrique.admin.execute(
            CREE_A,
            (
                personne.id,
                hashlib.sha256(jeton.encode("ascii")).digest(),
                "Léa",
                adresse(),
                datetime.now(UTC),
            ),
        ).fetchone()
        assert creee is not None
        if colonnes:
            affectations = ", ".join(f"{nom} = {valeur}" for nom, valeur in colonnes.items())
            fabrique.admin.execute(f"update public.invite_link set {affectations} where id = %s", (creee[1],))  # noqa: S608
        return jeton, UUID(str(creee[1]))

    async def inspecte(self, client: httpx.AsyncClient, jeton: str) -> httpx.Response:
        return await client.post(INSPECTION, json={"token": jeton}, headers=ECRITURE)

    async def test_rend_les_deux_prenoms_jamais_l_adresse_et_note_l_ouverture(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        jeton, id_ = self.lien(fabrique, moi)
        assert ligne(fabrique, id_)[6] is None
        reponse = await self.inspecte(client, jeton)
        assert reponse.status_code == 200
        corps = reponse.json()
        assert set(corps) == {
            "host_first_name",
            "host_color_slot",
            "invited_first_name",
            "expires_at",
            "needs_mail_code",
        }
        assert (corps["host_first_name"], corps["invited_first_name"], corps["needs_mail_code"]) == (
            "Camille",
            "Léa",
            False,
        )
        assert "@" not in reponse.text
        ouvert = ligne(fabrique, id_)[6]
        assert ouvert is not None
        await self.inspecte(client, jeton)
        assert ligne(fabrique, id_)[6] == ouvert

    async def test_rend_la_couleur_de_l_hote_celle_qu_il_a_choisie(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        jeton, _ = self.lien(fabrique, moi)
        fabrique.admin.execute("update public.user_profile set color_slot = 2 where id = %s", (moi.id,))

        assert (await self.inspecte(client, jeton)).json()["host_color_slot"] == 2

    async def test_le_lien_de_secours_demande_un_code(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        jeton, _ = self.lien(fabrique, moi, delivered_by_host="true")
        assert (await self.inspecte(client, jeton)).json()["needs_mail_code"] is True

    @pytest.mark.parametrize("etat", ["revoked_at = now()", "accepted_at = now()"])
    async def test_un_lien_revoque_ou_utilise_est_410_sans_prenom_et_n_est_pas_ouvert(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, etat: str
    ) -> None:
        affectation, valeur = etat.split(" = ")
        jeton, id_ = self.lien(fabrique, moi, **{affectation: valeur})
        reponse = await self.inspecte(client, jeton)
        assert reponse.status_code == 410
        assert "host_first_name" not in reponse.json()
        assert ligne(fabrique, id_)[6] is None

    async def test_un_lien_echu_en_grace_est_410_avec_le_prenom_de_l_hote_et_n_est_pas_ouvert(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        jeton, id_ = self.lien(
            fabrique, moi, created_at="now() - interval '10 days'", expires_at="now() - interval '3 days'"
        )
        reponse = await self.inspecte(client, jeton)
        assert (reponse.status_code, reponse.json()["code"]) == (410, "invitation_expiree")
        assert reponse.json()["host_first_name"] == "Camille"
        assert ligne(fabrique, id_)[6] is None

    async def test_un_prenom_d_hote_indigne_n_est_pas_rendu(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        fabrique.admin.execute(
            "update public.user_profile set display_name = 'Ca(mille' where id = %s", (moi.id,)
        )
        jeton, _ = self.lien(fabrique, moi)
        assert (await self.inspecte(client, jeton)).json()["host_first_name"] is None

    async def test_un_lien_echu_hors_grace_est_410_sans_prenom(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        jeton, _ = self.lien(
            fabrique, moi, created_at="now() - interval '20 days'", expires_at="now() - interval '8 days'"
        )
        reponse = await self.inspecte(client, jeton)
        assert (reponse.status_code, reponse.json()["code"]) == (410, "invitation_expiree")
        assert "host_first_name" not in reponse.json()

    async def test_un_jeton_inconnu_est_404_sans_prenom(self, client: httpx.AsyncClient) -> None:
        reponse = await self.inspecte(client, "j" * 43)
        assert reponse.status_code == 404
        assert "host_first_name" not in reponse.json()

    async def test_un_ancien_lien_sans_prenom_se_lit_toujours(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        jeton = "k" + uuid4().hex + uuid4().hex[:10]
        fabrique.admin.execute(
            "insert into public.invite_link (household_id, created_by, token_hash) values (%s, %s, %s)",
            (moi.foyer_id, moi.id, hashlib.sha256(jeton.encode("ascii")).digest()),
        )
        corps = (await self.inspecte(client, jeton)).json()
        assert (corps["invited_first_name"], corps["needs_mail_code"]) == (None, False)
