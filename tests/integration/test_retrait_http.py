"""0.4ter F5 (R4) : `DELETE /api/v1/household/members/{member_id}`, en local.

La base (`retire_un_membre`, migration 0250) est éprouvée par `test_retirer_un_membre_sql.py` et
`test_course_retrait.py` ; ici, le chemin HTTP : les gardes et leur ordre (le rôle avant la preuve), la
traduction des issues, la déconnexion de la personne retirée, le mail vidé après la réponse.
Données inventées.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _course import attend_un_verrou, course
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import en_tant_que
from fastapi import FastAPI
from test_depart_http import a_un_profil, boite, moi, prenom_et_adresse

from popote_api.infra.db import Base
from popote_api.security.idempotence import empreinte_de_la_requete

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("valide le déclencheur releve_le_delai ; une passe de la file prend tous les mails"),
]

Ligne = tuple[object, ...]
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
VIEILLE_PREUVE = timedelta(hours=1)


@pytest.fixture
def app(base: Base, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    return application_de_test(
        base, monkeypatch, mail_provider="local", public_base_url="http://localhost:5173"
    )


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_de(app) as client:
        yield client


@pytest.fixture
def duo(fabrique: Fabrique) -> Iterator[tuple[Personne, Personne]]:
    """Un foyer de deux : le responsable, puis le membre ; leurs événements et mails retirés à la fin."""
    foyer = fabrique.foyer()
    responsable, membre = fabrique.personne(foyer), fabrique.personne(foyer)
    yield responsable, membre
    for personne in (responsable, membre):
        fabrique.admin.execute("delete from public.security_event where person_id = %s", (personne.id,))
        fabrique.admin.execute("delete from public.mail_outbox where person_id = %s", (personne.id,))


async def retire(client: httpx.AsyncClient, session: SessionDeTest, membre: UUID | str) -> httpx.Response:
    return await client.delete(f"/api/v1/household/members/{membre}", headers=cookie(session) | ECRITURE)


class TestRetrait:
    async def test_le_responsable_retire_le_membre_deconnecte_partout(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        siennes = [fabrique.session(membre.id), fabrique.session(membre.id)]
        session = fabrique.session(responsable.id)
        reponse = await retire(client, session, membre.id)
        assert (reponse.status_code, reponse.content) == (204, b"")
        for sienne in siennes:
            refus = await client.get("/api/v1/me", headers=cookie(sienne))
            assert (refus.status_code, refus.json()["code"]) == (401, "pas_de_session")
        reste = (await client.get("/api/v1/household", headers=cookie(session))).json()
        assert [(m["id"], m["role"]) for m in reste["members"]] == [(str(responsable.id), "owner")]

    async def test_reconnectee_elle_lit_son_retrait_et_rien_du_foyer(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        assert (await retire(client, fabrique.session(responsable.id), membre.id)).status_code == 204
        reconnectee = fabrique.session(membre.id)
        fiche = await moi(client, reconnectee)
        assert (fiche["household"], fiche["role"], fiche["left_reason"]) == (None, None, "removed")
        assert fiche["other_member_first_name"] == prenom_et_adresse(fabrique, responsable.id)[0]
        foyer = await client.get("/api/v1/household", headers=cookie(reconnectee))
        assert (foyer.status_code, foyer.json()["code"]) == (403, "aucun_foyer")

    async def test_reconnectee_elle_ne_rejoue_aucune_reponse_gardee(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        chemin, cle = f"/api/v1/me/invitations/{uuid4()}/deliveries", str(uuid4())
        fabrique.admin.execute(
            "insert into public.idempotency_key (person_id, key, method, path, fingerprint, status, body)"
            " values (%s, %s, 'POST', %s, %s, 201, '{\"gardee\": true}')",
            (membre.id, cle, chemin, empreinte_de_la_requete("POST", chemin.encode(), b"", b"")),
        )
        entetes = ECRITURE | {"Idempotency-Key": f'"{cle}"'}
        avant = await client.post(chemin, headers=cookie(fabrique.session(membre.id)) | entetes)
        assert (avant.status_code, avant.json()) == (201, {"gardee": True})
        assert (await retire(client, fabrique.session(responsable.id), membre.id)).status_code == 204
        rejeu = await client.post(chemin, headers=cookie(fabrique.session(membre.id)) | entetes)
        # La route répond elle-même : sans foyer, elle ne voit aucune invitation.
        assert (rejeu.status_code, rejeu.json()["code"]) == (404, "invitation_introuvable")

    async def test_le_retrait_a_vingt_secondes_et_non_les_huit_d_une_route(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        # Comme le départ (§ 4.33) : le délai en vigueur est relevé dans la ligne de départ par un déclencheur
        responsable, membre = duo
        admin = fabrique.admin
        admin.execute(
            "create function public.releve_le_delai() returns trigger language plpgsql as $$"
            " begin new.first_name := current_setting('statement_timeout'); return new; end $$"
        )
        admin.execute(
            "create trigger releve_le_delai before insert on public.account_departure"
            f" for each row when (new.person_id = '{membre.id}') execute function public.releve_le_delai()"
        )
        try:
            assert (await retire(client, fabrique.session(responsable.id), membre.id)).status_code == 204
        finally:
            admin.execute("drop trigger releve_le_delai on public.account_departure")
            admin.execute("drop function public.releve_le_delai()")
        ligne = admin.execute(
            "select first_name from public.account_departure where person_id = %s", (membre.id,)
        ).fetchone()
        assert ligne == ("20s",)


class TestGardes:
    async def test_le_membre_est_refuse_avant_qu_on_lui_demande_une_preuve(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        reponse = await retire(
            client, fabrique.session(membre.id, preuve_il_y_a=VIEILLE_PREUVE), responsable.id
        )
        assert (reponse.status_code, reponse.json()["code"]) == (403, "reserve_au_responsable")
        assert a_un_profil(fabrique, responsable.id)

    async def test_le_responsable_ne_se_retire_pas_lui_meme(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, _ = duo
        reponse = await retire(client, fabrique.session(responsable.id), responsable.id)
        assert (reponse.status_code, reponse.json()["code"]) == (409, "retrait_de_soi")
        assert a_un_profil(fabrique, responsable.id)

    async def test_un_autre_foyer_et_un_inconnu_rendent_le_meme_404(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, _ = duo
        ailleurs = fabrique.personne(fabrique.foyer())
        session = fabrique.session(responsable.id)
        d_ailleurs, inconnu = (
            await retire(client, session, ailleurs.id),
            await retire(client, session, uuid4()),
        )
        assert (d_ailleurs.status_code, d_ailleurs.json()["code"]) == (404, "membre_introuvable")
        corps_sans_instance = [
            {k: v for k, v in r.json().items() if k not in {"instance", "request_id"}}
            for r in (d_ailleurs, inconnu)
        ]
        assert corps_sans_instance[0] == corps_sans_instance[1]
        assert a_un_profil(fabrique, ailleurs.id)

    async def test_un_identifiant_qui_n_est_pas_un_uuid_est_422(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        reponse = await retire(client, fabrique.session(duo[0].id), "pas-un-uuid")
        assert reponse.status_code == 422

    async def test_sans_preuve_recente_le_responsable_est_refuse_et_rien_ne_change(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        reponse = await retire(
            client, fabrique.session(responsable.id, preuve_il_y_a=VIEILLE_PREUVE), membre.id
        )
        assert (reponse.status_code, reponse.json()["code"]) == (403, "reauthentification_requise")
        assert a_un_profil(fabrique, membre.id)

    async def test_une_preuve_qui_vieillit_avant_la_base_est_refusee_par_elle(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        """L'horloge de l'API voit une preuve fraîche ; la base, la sienne, la voit vieille de 301 s."""
        responsable, membre = duo
        session = fabrique.session(responsable.id, preuve_il_y_a=timedelta(seconds=301))
        ligne = fabrique.admin.execute(
            "select reauth_at from public.login_session where id = %s", (session.id,)
        ).fetchone()
        assert ligne is not None
        app.state.horloge = lambda: ligne[0]
        reponse = await retire(client, session, membre.id)
        assert (reponse.status_code, reponse.json()["code"]) == (403, "reauthentification_requise")
        assert a_un_profil(fabrique, membre.id)

    async def test_sans_foyer_c_est_aucun_foyer(self, client: httpx.AsyncClient, fabrique: Fabrique) -> None:
        reponse = await retire(client, fabrique.session(fabrique.compte()), uuid4())
        assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")

    async def test_sans_session_c_est_401(self, client: httpx.AsyncClient) -> None:
        assert (
            await client.delete(f"/api/v1/household/members/{uuid4()}", headers=ECRITURE)
        ).status_code == 401


class TestMail:
    async def test_la_personne_retiree_est_prevenue_apres_la_reponse_sans_fuite(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        duo: tuple[Personne, Personne],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        responsable, membre = duo
        prenom_reste, adresse_restee = prenom_et_adresse(fabrique, responsable.id)
        prenom_retire, adresse_retiree = prenom_et_adresse(fabrique, membre.id)
        with caplog.at_level(logging.DEBUG):
            reponse = await retire(client, fabrique.session(responsable.id), membre.id)
        assert reponse.status_code == 204
        assert [(m.destinataire, m.prenom_reste) for m in boite(app).retraits] == [
            (adresse_retiree, prenom_reste)
        ]
        etat = fabrique.admin.execute(
            "select state from public.mail_outbox where kind = 'retrait' and person_id = %s", (membre.id,)
        ).fetchall()
        assert etat == [("sent",)]
        for secret in (prenom_reste, adresse_restee, prenom_retire, adresse_retiree):
            assert secret not in caplog.text

    async def test_un_envoi_en_echec_ne_change_pas_la_reponse_et_le_mail_reste_en_file(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        boite(app).en_panne = True
        assert (await retire(client, fabrique.session(responsable.id), membre.id)).status_code == 204
        etat = fabrique.admin.execute(
            "select state, attempts from public.mail_outbox where kind = 'retrait' and person_id = %s",
            (membre.id,),
        ).fetchall()
        assert etat == [("queued", 1)]


async def test_une_requete_de_la_personne_retiree_pendant_le_retrait_rend_401(
    client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
) -> None:
    """Sa session périmée attend le verrou de la personne pour noter l'activité, puis se relit fermée."""
    responsable, membre = duo
    perimee = fabrique.session(membre.id, vue_il_y_a=timedelta(minutes=10))

    cookie_du_responsable = fabrique.session(responsable.id).empreinte

    def retrait(a: psycopg.Connection[Ligne]) -> None:
        en_tant_que(a, responsable.id)
        a.execute("select public.retire_un_membre(%s, %s)", (cookie_du_responsable, membre.id))

    reponse = await course(
        fabrique.admin,
        retrait,
        lambda: client.get("/api/v1/me", headers=cookie(perimee)),
        "note_l_activite_de_la_session",
    )
    assert (reponse.status_code, reponse.json()["code"]) == (401, "pas_de_session")


async def test_le_responsable_deconnecte_pendant_le_retrait_ne_retire_personne(
    client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
) -> None:
    """Sa session, lue valide par l'API, se ferme quand le retrait attend le foyer : la base la relit."""
    responsable, membre = duo
    session = fabrique.session(responsable.id)
    with connecte(DSN_ADMIN) as a:
        a.execute("select public.verrou_du_foyer(%s)", (responsable.foyer_id,))
        a.execute("update public.login_session set revoked_at = now() where id = %s", (session.id,))
        tache = asyncio.create_task(retire(client, session, membre.id))
        try:
            await attend_un_verrou(fabrique.admin, "retire_un_membre", a.info.backend_pid)
        except BaseException:
            tache.cancel()
            a.rollback()
            await asyncio.gather(tache, return_exceptions=True)
            raise
        a.commit()
        reponse = await tache
    assert (reponse.status_code, reponse.json()["code"]) == (401, "pas_de_session")
    assert a_un_profil(fabrique, membre.id)
