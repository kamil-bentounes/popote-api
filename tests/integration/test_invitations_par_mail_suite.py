"""0.4bis S12b : la liste, le renvoi, le lien de secours et le retrait d'une invitation par mail.

Contre la base locale, boîte de test en mémoire. Données inventées.
"""

# ruff: noqa: F811, F401

import asyncio
import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne
from fastapi import FastAPI
from test_invitations_par_mail import (
    ECRITURE,
    INSPECTION,
    app,
    boite,
    client,
    compteurs_propres,
    invite,
    jeton_du_lien,
    ligne,
    moi,
)
from test_invitations_par_mail_base import CREE_A, adresse, empreinte

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

CHEMIN = "/api/v1/me/invitations"
CHAMPS_LISTE = {
    "id",
    "first_name",
    "email",
    "status",
    "mail",
    "created_at",
    "expires_at",
    "last_sent_at",
    "resend_count",
    "renewal_requested_at",
}


def recule_le_dernier_envoi(fabrique: Fabrique, id_: object, minutes: int = 11) -> None:
    fabrique.admin.execute(
        "update public.invite_link set last_sent_at = now() - make_interval(mins => %s) where id = %s",
        (minutes, id_),
    )


async def poste(
    client: httpx.AsyncClient, fabrique: Fabrique, personne: UUID, chemin: str, cle: str | None = None
) -> httpx.Response:
    en_tetes = cookie(fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": cle or f'"{uuid4().hex}"'}
    return await client.post(chemin, headers=en_tetes)


async def renvoie(
    client: httpx.AsyncClient, fabrique: Fabrique, personne: UUID, id_: object
) -> httpx.Response:
    return await poste(client, fabrique, personne, f"{CHEMIN}/{id_}/deliveries")


async def donne(client: httpx.AsyncClient, fabrique: Fabrique, personne: UUID, id_: object) -> httpx.Response:
    return await poste(client, fabrique, personne, f"{CHEMIN}/{id_}/links")


async def liste(client: httpx.AsyncClient, fabrique: Fabrique, personne: UUID) -> httpx.Response:
    return await client.get(CHEMIN, headers=cookie(fabrique.session(personne)))


async def inspecte(client: httpx.AsyncClient, jeton: str) -> httpx.Response:
    return await client.post(INSPECTION, json={"token": jeton}, headers=ECRITURE)


def empreinte_du_jeton(fabrique: Fabrique, id_: object) -> bytes:
    trouvee = fabrique.admin.execute(
        "select token_hash from public.invite_link where id = %s", (id_,)
    ).fetchone()
    assert trouvee is not None
    return bytes(trouvee[0])


async def une_invitation(client: httpx.AsyncClient, fabrique: Fabrique, personne: Personne) -> str:
    reponse = await invite(client, fabrique, personne.id)
    assert reponse.status_code == 201
    return str(reponse.json()["id"])


class TestListe:
    async def test_les_champs_exacts_les_statuts_et_l_adresse_seulement_en_attente(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        envoyee = await une_invitation(client, fabrique, moi)
        ouverte = await une_invitation(client, fabrique, moi)
        acceptee = await une_invitation(client, fabrique, moi)
        echue = await une_invitation(client, fabrique, moi)
        fabrique.admin.execute("update public.invite_link set opened_at = now() where id = %s", (ouverte,))
        fabrique.admin.execute(
            "update public.invite_link set accepted_at = now(), accepted_by = %s where id = %s",
            (moi.id, acceptee),
        )
        fabrique.admin.execute(
            "update public.invite_link set created_at = now() - interval '8 days',"
            " expires_at = now() - interval '1 day' where id = %s",
            (echue,),
        )
        reponse = await liste(client, fabrique, moi.id)
        assert reponse.status_code == 200
        assert reponse.headers["cache-control"] == "no-store"
        par_id = {i["id"]: i for i in reponse.json()["items"]}
        assert {k: v["status"] for k, v in par_id.items()} == {
            envoyee: "sent",
            ouverte: "opened",
            acceptee: "accepted",
            echue: "expired",
        }
        assert all(set(i) == CHAMPS_LISTE for i in par_id.values())
        assert par_id[acceptee]["email"] is None
        assert par_id[envoyee]["email"] is not None
        assert par_id[envoyee]["first_name"] == "Léa"
        assert par_id[envoyee]["mail"] == {"state": "accepted_by_provider"}
        assert par_id[envoyee]["resend_count"] == 0

    async def test_ni_jeton_ni_empreinte_ni_autre_foyer(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        mienne = await une_invitation(client, fabrique, moi)
        etrangere = fabrique.personne(fabrique.foyer())
        sienne = await une_invitation(client, fabrique, etrangere)
        texte = (await liste(client, fabrique, moi.id)).text
        assert jeton_du_lien(boite(app).invitations[0]) not in texte
        assert empreinte_du_jeton(fabrique, mienne).hex() not in texte
        assert sienne not in texte
        assert str(moi.id) not in texte

    async def test_un_envoi_en_queued_depuis_plus_de_cinq_minutes_se_lit_failed(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        fabrique.admin.execute(
            "update public.invite_link set mail_state = 'queued', last_sent_at = now() - interval '6 minutes'"
            " where id = %s",
            (id_,),
        )
        assert (await liste(client, fabrique, moi.id)).json()["items"][0]["mail"] == {"state": "failed"}
        fabrique.admin.execute(
            "update public.invite_link set last_sent_at = now() - interval '2 minutes' where id = %s", (id_,)
        )
        assert (await liste(client, fabrique, moi.id)).json()["items"][0]["mail"] == {"state": "queued"}

    async def test_un_lien_ouvert_par_l_invite_passe_en_opened(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        await une_invitation(client, fabrique, moi)
        assert (await inspecte(client, jeton_du_lien(boite(app).invitations[0]))).status_code == 200
        assert (await liste(client, fabrique, moi.id)).json()["items"][0]["status"] == "opened"


class TestRenvoi:
    async def test_un_nouveau_jeton_un_nouveau_mail_et_l_ancien_lien_meurt(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        ancien = jeton_du_lien(boite(app).invitations[0])
        assert (await inspecte(client, ancien)).status_code == 200
        recule_le_dernier_envoi(fabrique, id_)
        reponse = await renvoie(client, fabrique, moi.id, id_)
        assert reponse.status_code == 201
        assert set(reponse.json()) == {"id", "mail", "expires_at"}
        assert reponse.json()["mail"] == {"state": "queued"}
        [premier, second] = boite(app).invitations
        assert second.destinataire == premier.destinataire
        nouveau = jeton_du_lien(second)
        assert nouveau != ancien
        assert (await inspecte(client, ancien)).status_code == 404
        assert (await inspecte(client, nouveau)).status_code == 200
        stocke = ligne(fabrique, id_)
        assert (stocke[2], stocke[5], stocke[7]) == ("accepted_by_provider", 1, False)
        assert abs(stocke[8] - datetime.now(UTC) - timedelta(days=7)) < timedelta(minutes=1)

    async def test_le_renvoi_remet_l_ouverture_et_le_lien_de_secours_a_zero(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        fabrique.admin.execute(
            "update public.invite_link set opened_at = now(), delivered_by_host = true,"
            " renewal_requested_at = now() where id = %s",
            (id_,),
        )
        recule_le_dernier_envoi(fabrique, id_)
        await renvoie(client, fabrique, moi.id, id_)
        item = (await liste(client, fabrique, moi.id)).json()["items"][0]
        assert (item["status"], item["renewal_requested_at"]) == ("sent", None)
        assert ligne(fabrique, id_)[6:8] == (None, False)

    async def test_trois_renvois_passent_le_quatrieme_est_429_renvois_epuises(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        for _ in range(3):
            recule_le_dernier_envoi(fabrique, id_)
            assert (await renvoie(client, fabrique, moi.id, id_)).status_code == 201
        recule_le_dernier_envoi(fabrique, id_)
        refus = await renvoie(client, fabrique, moi.id, id_)
        assert (refus.status_code, refus.json()["code"]) == (429, "renvois_epuises")
        assert len(boite(app).invitations) == 4
        assert ligne(fabrique, id_)[5] == 3

    async def test_moins_de_dix_minutes_apres_un_envoi_est_429_avec_retry_after(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        recule_le_dernier_envoi(fabrique, id_, minutes=4)
        refus = await renvoie(client, fabrique, moi.id, id_)
        assert (refus.status_code, refus.json()["code"]) == (429, "renvoi_trop_proche")
        assert 1 <= int(refus.headers["retry-after"]) <= 6 * 60 + 1
        assert len(boite(app).invitations) == 1
        assert ligne(fabrique, id_)[5] == 0

    async def test_juste_apres_la_creation_le_renvoi_est_trop_proche(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        refus = await renvoie(client, fabrique, moi.id, id_)
        assert refus.status_code == 429

    async def test_deux_renvois_simultanes_n_en_font_qu_un(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        recule_le_dernier_envoi(fabrique, id_)
        reponses = await asyncio.gather(*(renvoie(client, fabrique, moi.id, id_) for _ in range(4)))
        assert sorted(r.status_code for r in reponses) == [201, 429, 429, 429]
        assert ligne(fabrique, id_)[5] == 1
        assert len(boite(app).invitations) == 2

    async def test_un_rejeu_de_la_meme_cle_ne_renvoie_rien_de_plus(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        recule_le_dernier_envoi(fabrique, id_)
        chemin = f"{CHEMIN}/{id_}/deliveries"
        premier = await poste(client, fabrique, moi.id, chemin, '"rejeu"')
        rejeu = await poste(client, fabrique, moi.id, chemin, '"rejeu"')
        assert (premier.status_code, rejeu.status_code) == (201, 201)
        assert rejeu.json() == premier.json()
        assert len(boite(app).invitations) == 2

    async def test_un_lien_echu_en_grace_ressuscite_hors_grace_c_est_409(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        fabrique.admin.execute(
            "update public.invite_link set created_at = now() - interval '10 days',"
            " expires_at = now() - interval '3 days', last_sent_at = now() - interval '1 hour' where id = %s",
            (id_,),
        )
        assert (await renvoie(client, fabrique, moi.id, id_)).status_code == 201
        assert (await liste(client, fabrique, moi.id)).json()["items"][0]["status"] == "sent"
        fabrique.admin.execute(
            "update public.invite_link set created_at = now() - interval '30 days',"
            " expires_at = now() - interval '8 days', last_sent_at = now() - interval '1 hour' where id = %s",
            (id_,),
        )
        refus = await renvoie(client, fabrique, moi.id, id_)
        assert (refus.status_code, refus.json()["code"]) == (409, "invitation_terminee")

    @pytest.mark.parametrize("colonne", ["accepted_at", "revoked_at"])
    async def test_un_lien_accepte_ou_retire_est_409(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, colonne: str
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        recule_le_dernier_envoi(fabrique, id_)
        fabrique.admin.execute(f"update public.invite_link set {colonne} = now() where id = %s", (id_,))  # noqa: S608
        assert (await renvoie(client, fabrique, moi.id, id_)).status_code == 409

    async def test_un_ancien_lien_sans_adresse_est_409_un_lien_d_un_autre_foyer_est_404(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        ancien = fabrique.admin.execute(  # un lien d'avant les adresses : il en reste en base
            "insert into public.invite_link (household_id, created_by, token_hash) values (%s, %s, %s)"
            " returning id",
            (moi.foyer_id, moi.id, empreinte()),
        ).fetchone()
        assert ancien is not None
        assert (await renvoie(client, fabrique, moi.id, ancien[0])).status_code == 409
        etrangere = fabrique.personne(fabrique.foyer())
        assert (await renvoie(client, fabrique, etrangere.id, ancien[0])).status_code == 404
        assert (await renvoie(client, fabrique, moi.id, uuid4())).status_code == 404

    async def test_l_evenement_est_ecrit_sans_adresse_ni_jeton(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        moi: Personne,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        recule_le_dernier_envoi(fabrique, id_)
        with caplog.at_level(logging.DEBUG):
            await renvoie(client, fabrique, moi.id, id_)
        [(compte, cle_compte, ip)] = fabrique.admin.execute(
            "select count(*), max(account_key::text), max(ip_hash::text) from public.security_event"
            " where invitation_id = %s and kind = 'invitation_renvoyee'",
            (id_,),
        ).fetchall()
        assert (compte, cle_compte, ip) == (1, None, None)
        jetons = [jeton_du_lien(m) for m in boite(app).invitations]
        texte = "\n".join(r.getMessage() for r in caplog.records)
        assert not any(j in texte for j in jetons)
        assert "/invitation#" not in texte


class TestLienDeSecours:
    async def test_rend_le_lien_une_fois_remplace_celui_du_mail_et_n_envoie_rien(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        ancien = jeton_du_lien(boite(app).invitations[0])
        reponse = await donne(client, fabrique, moi.id, id_)
        assert reponse.status_code == 201
        assert set(reponse.json()) == {"link", "expires_at"}
        lien = reponse.json()["link"]
        assert lien.startswith("http://localhost:5173/invitation#")
        jeton = lien.split("#", 1)[1]
        assert empreinte_du_jeton(fabrique, id_) == hashlib.sha256(jeton.encode("ascii")).digest()
        assert len(boite(app).invitations) == 1
        stocke = ligne(fabrique, id_)
        assert (stocke[5], stocke[7]) == (0, True)
        assert (await inspecte(client, ancien)).status_code == 404
        inspectee = (await inspecte(client, jeton)).json()
        assert inspectee["needs_mail_code"] is True

    async def test_le_lien_n_est_dans_aucune_table_ni_journal_et_un_rejeu_le_rend_a_null(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, caplog: pytest.LogCaptureFixture
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        chemin = f"{CHEMIN}/{id_}/links"
        with caplog.at_level(logging.DEBUG):
            premier = await poste(client, fabrique, moi.id, chemin, '"rejeu"')
        jeton = premier.json()["link"].split("#", 1)[1]
        for table in ("public.invite_link", "public.idempotency_key", "public.security_event"):
            texte = repr(fabrique.admin.execute(f"select t::text from {table} t").fetchall())  # noqa: S608
            assert jeton not in texte
        assert jeton not in "\n".join(r.getMessage() for r in caplog.records)
        avant = empreinte_du_jeton(fabrique, id_)
        rejeu = await poste(client, fabrique, moi.id, chemin, '"rejeu"')
        assert rejeu.status_code == 201
        assert rejeu.json() == premier.json() | {"link": None}
        assert empreinte_du_jeton(fabrique, id_) == avant

    async def test_un_renvoi_apres_le_lien_de_secours_remet_delivered_by_host_a_faux(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        await donne(client, fabrique, moi.id, id_)
        recule_le_dernier_envoi(fabrique, id_)
        await renvoie(client, fabrique, moi.id, id_)
        assert ligne(fabrique, id_)[7] is False

    async def test_ne_compte_pas_comme_un_renvoi(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        for _ in range(5):
            assert (await donne(client, fabrique, moi.id, id_)).status_code == 201
        assert ligne(fabrique, id_)[5] == 0

    @pytest.mark.parametrize("colonne", ["accepted_at", "revoked_at"])
    async def test_un_lien_accepte_ou_retire_est_409_un_autre_foyer_404(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, colonne: str
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        fabrique.admin.execute(f"update public.invite_link set {colonne} = now() where id = %s", (id_,))  # noqa: S608
        assert (await donne(client, fabrique, moi.id, id_)).status_code == 409
        etrangere = fabrique.personne(fabrique.foyer())
        assert (await donne(client, fabrique, etrangere.id, id_)).status_code == 404

    async def test_sans_origine_publique_c_est_503_et_rien_ne_change(
        self,
        base: Base,
        monkeypatch: pytest.MonkeyPatch,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        moi: Personne,
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        avant = empreinte_du_jeton(fabrique, id_)
        reglages = {"identity_pepper": "p" * 32, "mail_provider": "local"}
        sans_origine = client_de(application_de_test(base, monkeypatch, **reglages))
        assert (await donne(sans_origine, fabrique, moi.id, id_)).status_code == 503
        assert empreinte_du_jeton(fabrique, id_) == avant


class TestPlafondDeVie:
    @pytest.mark.parametrize("route", ["deliveries", "links"])
    async def test_aucune_prolongation_ne_depasse_cinquante_six_jours_de_vie(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, route: str
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        fabrique.admin.execute(
            "update public.invite_link set created_at = now() - interval '50 days',"
            " expires_at = now() - interval '1 hour', last_sent_at = now() - interval '1 hour' where id = %s",
            (id_,),
        )
        refus = await poste(client, fabrique, moi.id, f"{CHEMIN}/{id_}/{route}")
        assert (refus.status_code, refus.json()["code"]) == (409, "invitation_terminee")

    async def test_cinquante_jours_moins_un_passent_encore(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        fabrique.admin.execute(
            "update public.invite_link set created_at = now() - interval '48 days',"
            " expires_at = now() - interval '1 hour', last_sent_at = now() - interval '1 hour' where id = %s",
            (id_,),
        )
        assert (await donne(client, fabrique, moi.id, id_)).status_code == 201


class TestSansOrigine:
    async def test_le_renvoi_refuse_avant_la_base(
        self,
        base: Base,
        monkeypatch: pytest.MonkeyPatch,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        moi: Personne,
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        recule_le_dernier_envoi(fabrique, id_)
        avant = empreinte_du_jeton(fabrique, id_)
        reglages = {"identity_pepper": "p" * 32, "mail_provider": "local"}
        sans_origine = client_de(application_de_test(base, monkeypatch, **reglages))
        assert (await renvoie(sans_origine, fabrique, moi.id, id_)).status_code == 503
        assert (empreinte_du_jeton(fabrique, id_), ligne(fabrique, id_)[5]) == (avant, 0)


class TestAcceptation:
    def test_l_acceptation_efface_l_adresse_mais_pas_le_prenom(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        creee = fabrique.admin.execute(
            CREE_A, (moi.id, empreinte(), "Léa", adresse(), datetime.now(UTC))
        ).fetchone()
        assert creee is not None
        fabrique.admin.execute("update public.invite_link set accepted_at = now() where id = %s", (creee[1],))
        termine = fabrique.admin.execute(
            "select public.termine_invitation(%s, %s)", (creee[1], moi.id)
        ).fetchone()
        assert termine == (True,)
        stocke = ligne(fabrique, creee[1])
        assert (stocke[0], stocke[1]) == ("Léa", None)


class TestRetrait:
    async def test_retire_efface_l_adresse_et_ecrit_l_evenement_une_seule_fois(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        en_tetes = cookie(fabrique.session(moi.id)) | ECRITURE
        assert (await client.delete(f"{CHEMIN}/{id_}", headers=en_tetes)).status_code == 204
        assert (await client.delete(f"{CHEMIN}/{id_}", headers=en_tetes)).status_code == 204
        stocke = ligne(fabrique, id_)
        assert (stocke[1], stocke[9] is not None) == (None, True)
        assert fabrique.admin.execute(
            "select count(*) from public.security_event"
            " where invitation_id = %s and kind = 'invitation_revoquee'",
            (id_,),
        ).fetchone() == (1,)
        assert (await liste(client, fabrique, moi.id)).json()["items"] == []

    async def test_un_lien_accepte_est_409_un_autre_foyer_404(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = await une_invitation(client, fabrique, moi)
        fabrique.admin.execute("update public.invite_link set accepted_at = now() where id = %s", (id_,))
        en_tetes = cookie(fabrique.session(moi.id)) | ECRITURE
        assert (await client.delete(f"{CHEMIN}/{id_}", headers=en_tetes)).status_code == 409
        etrangere = fabrique.personne(fabrique.foyer())
        autre = cookie(fabrique.session(etrangere.id)) | ECRITURE
        assert (await client.delete(f"{CHEMIN}/{id_}", headers=autre)).status_code == 404

    async def test_retirer_libere_l_adresse_mais_pas_le_quota(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        texte = adresse()
        premiere = await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": texte})
        en_tetes = cookie(fabrique.session(moi.id)) | ECRITURE
        await client.delete(f"{CHEMIN}/{premiere.json()['id']}", headers=en_tetes)
        seconde = await invite(client, fabrique, moi.id, corps={"first_name": "Léa", "email": texte})
        assert seconde.status_code == 201


class TestRenvoiEnBase:
    def cree(self, fabrique: Fabrique, personne: Personne, a: datetime) -> UUID:
        creee = fabrique.admin.execute(CREE_A, (personne.id, empreinte(), "Léa", adresse(), a)).fetchone()
        assert creee is not None
        return UUID(str(creee[1]))

    def renvoie(self, fabrique: Fabrique, personne: Personne, id_: UUID, a: datetime) -> tuple[Any, ...]:
        rendu = fabrique.admin.execute(
            "select * from private.renvoie_une_invitation(%s, %s, %s, %s)", (personne.id, id_, empreinte(), a)
        ).fetchone()
        assert rendu is not None
        return rendu

    def test_dix_minutes_d_ecart_exactes_et_trois_renvois(self, fabrique: Fabrique, moi: Personne) -> None:
        debut = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
        id_ = self.cree(fabrique, moi, debut)
        trop_tot = self.renvoie(fabrique, moi, id_, debut + timedelta(minutes=9, seconds=30))
        assert (trop_tot[0], trop_tot[1]) == ("trop_proche", 30)
        assert self.renvoie(fabrique, moi, id_, debut + timedelta(minutes=10))[0] == "renvoyee"
        assert self.renvoie(fabrique, moi, id_, debut + timedelta(minutes=20))[0] == "renvoyee"
        assert self.renvoie(fabrique, moi, id_, debut + timedelta(minutes=30))[0] == "renvoyee"
        assert self.renvoie(fabrique, moi, id_, debut + timedelta(minutes=40))[0] == "epuisee"
        assert self.renvoie(fabrique, moi, id_, debut + timedelta(days=30))[0] == "terminee"
