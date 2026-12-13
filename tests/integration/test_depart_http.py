"""0.4ter F4 (R3) : `POST /api/v1/me/household-departure` et la sortie lue par `GET /api/v1/me`, en local.

La base (`quitte_le_foyer`, `ma_sortie`, migrations 0184 et 0185) est éprouvée par
`test_quitter_le_foyer_sql.py` ; ici, le chemin HTTP : les gardes et leur ordre, la traduction des issues, la
réponse, le mail vidé après la réponse, la course de deux départs. Données inventées.
"""

import logging
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _course import course
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import en_tant_que
from fastapi import FastAPI

from popote_api.infra.db import Base
from popote_api.infra.mails import BoiteDeTest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("valide le déclencheur releve_le_delai ; une passe de la file prend tous les mails"),
]

Ligne = tuple[object, ...]
ROUTE = "/api/v1/me/household-departure"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
TRENTE_JOURS = timedelta(hours=720)


@pytest.fixture
def app(base: Base, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    return application_de_test(base, monkeypatch, mail_provider="local")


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


def boite(app: FastAPI) -> BoiteDeTest:
    mails = app.state.mails
    assert isinstance(mails, BoiteDeTest)
    return mails


def prenom_et_adresse(fabrique: Fabrique, personne: UUID) -> tuple[str, str]:
    ligne = fabrique.admin.execute(
        "select p.display_name, u.email from public.user_profile p join auth.users u on u.id = p.id"
        " where p.id = %s",
        (personne,),
    ).fetchone()
    assert ligne is not None
    return str(ligne[0]), str(ligne[1])


def a_un_profil(fabrique: Fabrique, personne: UUID) -> bool:
    ligne = fabrique.admin.execute(
        "select exists(select 1 from public.user_profile where id = %s)", (personne,)
    )
    resultat = ligne.fetchone()
    assert resultat is not None
    return bool(resultat[0])


async def part(client: httpx.AsyncClient, session: SessionDeTest) -> httpx.Response:
    return await client.post(ROUTE, headers=cookie(session) | ECRITURE)


async def moi(client: httpx.AsyncClient, session: SessionDeTest) -> dict[str, Any]:
    reponse = await client.get("/api/v1/me", headers=cookie(session))
    assert reponse.status_code == 200
    corps: dict[str, Any] = reponse.json()
    return corps


class TestDepart:
    async def test_le_membre_part_garde_sa_session_et_lit_sa_sortie(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        session, sur_un_autre_appareil = fabrique.session(membre.id), fabrique.session(membre.id)
        reponse = await part(client, session)
        assert reponse.status_code == 200
        assert reponse.headers["cache-control"] == "no-store"
        corps = reponse.json()
        assert set(corps) == {"left_at", "scheduled_deletion_at"}
        parti_le = datetime.fromisoformat(corps["left_at"])
        assert datetime.fromisoformat(corps["scheduled_deletion_at"]) - parti_le == TRENTE_JOURS

        for ouverte in (session, sur_un_autre_appareil):
            fiche = await moi(client, ouverte)
            assert (fiche["household"], fiche["role"]) == (None, None)
            assert datetime.fromisoformat(fiche["left_household_at"]) == parti_le
            assert fiche["scheduled_deletion_at"] == corps["scheduled_deletion_at"]
            assert fiche["left_reason"] == "left"
            assert fiche["other_member_first_name"] == prenom_et_adresse(fabrique, responsable.id)[0]
        foyer = await client.get("/api/v1/household", headers=cookie(session))
        assert (foyer.status_code, foyer.json()["code"]) == (403, "aucun_foyer")

    async def test_le_responsable_qui_part_passe_la_main(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        assert (await part(client, fabrique.session(responsable.id))).status_code == 200
        reste = (await client.get("/api/v1/household", headers=cookie(fabrique.session(membre.id)))).json()
        assert [(m["id"], m["role"]) for m in reste["members"]] == [(str(membre.id), "owner")]

    async def test_dans_un_foyer_la_sortie_de_get_me_est_nulle(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        fiche = await moi(client, fabrique.session(duo[1].id))
        sortie = ("scheduled_deletion_at", "left_household_at", "left_reason", "other_member_first_name")
        assert [fiche[champ] for champ in sortie] == [None] * 4

    async def test_le_prenom_de_la_personne_restee_disparait_avec_son_compte(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        session = fabrique.session(membre.id)
        assert (await part(client, session)).status_code == 200
        fabrique.admin.execute("delete from public.user_profile where id = %s", (responsable.id,))
        assert (await moi(client, session))["other_member_first_name"] is None

    async def test_seule_dans_le_foyer_c_est_409_et_rien_ne_change(
        self, client: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        seule = fabrique.personne(fabrique.foyer())
        reponse = await part(client, fabrique.session(seule.id))
        assert (reponse.status_code, reponse.json()["code"]) == (409, "seule_dans_le_foyer")
        assert reponse.json()["detail"] == "Tu es seule dans le foyer : il disparaît avec toi."
        assert a_un_profil(fabrique, seule.id)

    async def test_rejouer_apres_le_depart_rend_403_aucun_foyer(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        session = fabrique.session(duo[1].id)
        assert (await part(client, session)).status_code == 200
        rejeu = await part(client, session)
        assert (rejeu.status_code, rejeu.json()["code"]) == (403, "aucun_foyer")

    async def test_le_depart_a_vingt_secondes_et_non_les_huit_d_une_route(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        # La copie d'un foyer de plusieurs années dépasse les 8 s des autres transactions (§ 4.30) : le délai
        # en vigueur pendant l'appel est relevé dans la ligne de départ par un déclencheur de test.
        membre = duo[1]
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
            assert (await part(client, fabrique.session(membre.id))).status_code == 200
        finally:
            admin.execute("drop trigger releve_le_delai on public.account_departure")
            admin.execute("drop function public.releve_le_delai()")
        ligne = admin.execute(
            "select first_name from public.account_departure where person_id = %s", (membre.id,)
        ).fetchone()
        assert ligne == ("20s",)


class TestGardes:
    async def test_sans_foyer_c_est_aucun_foyer_avant_la_preuve(
        self, client: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        sans_foyer = fabrique.compte()
        reponse = await part(client, fabrique.session(sans_foyer, preuve_il_y_a=timedelta(hours=1)))
        assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")

    @pytest.mark.parametrize(("secondes", "statut"), [(299, 200), (301, 403)])
    async def test_la_preuve_a_moins_de_cinq_minutes(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        duo: tuple[Personne, Personne],
        secondes: int,
        statut: int,
    ) -> None:
        membre = duo[1]
        session = fabrique.session(membre.id)
        (posee,) = fabrique.admin.execute(
            "select reauth_at from public.login_session where id = %s", (session.id,)
        ).fetchall()
        app.state.horloge = lambda: posee[0] + timedelta(seconds=secondes)
        reponse = await part(client, session)
        assert reponse.status_code == statut
        if statut == 403:
            assert reponse.json()["code"] == "reauthentification_requise"
            assert a_un_profil(fabrique, membre.id)

    async def test_sans_session_c_est_401(self, client: httpx.AsyncClient) -> None:
        assert (await client.post(ROUTE, headers=ECRITURE)).status_code == 401

    async def test_une_origine_etrangere_est_refusee(
        self, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        etrangere = {"Origin": "https://ailleurs.example", "X-Popote-Client": "web"}
        reponse = await client.post(ROUTE, headers=cookie(fabrique.session(duo[1].id)) | etrangere)
        assert reponse.status_code == 403
        assert a_un_profil(fabrique, duo[1].id)


class TestMail:
    async def test_la_personne_restee_est_prevenue_apres_la_reponse_une_fois_sans_fuite(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        duo: tuple[Personne, Personne],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        responsable, membre = duo
        prenom_parti, adresse_partie = prenom_et_adresse(fabrique, membre.id)
        prenom_reste, adresse_restee = prenom_et_adresse(fabrique, responsable.id)
        with caplog.at_level(logging.DEBUG):
            reponse = await part(client, fabrique.session(membre.id))
        assert reponse.status_code == 200
        (mail,) = [m for m in boite(app).departs if m.destinataire == adresse_restee]
        assert mail.prenom_parti == prenom_parti
        etat = fabrique.admin.execute(
            "select state from public.mail_outbox where kind = 'depart_de_l_autre' and person_id = %s",
            (responsable.id,),
        ).fetchall()
        assert etat == [("sent",)]
        for secret in (prenom_parti, adresse_partie, prenom_reste, adresse_restee):
            assert secret not in reponse.text
            assert secret not in caplog.text

    async def test_un_envoi_en_echec_ne_change_pas_la_reponse_et_le_mail_reste_en_file(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        boite(app).en_panne = True
        reponse = await part(client, fabrique.session(membre.id))
        assert reponse.status_code == 200
        assert set(reponse.json()) == {"left_at", "scheduled_deletion_at"}
        etat = fabrique.admin.execute(
            "select state, attempts from public.mail_outbox where kind = 'depart_de_l_autre'"
            " and person_id = %s",
            (responsable.id,),
        ).fetchall()
        assert etat == [("queued", 1)]

    async def test_une_base_tombee_apres_la_reponse_ne_change_pas_la_reponse(
        self, app: FastAPI, client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        base = app.state.base

        class FileEnPanne:
            """La base de la requête, mais la file d'envoi ne s'ouvre plus : la tâche du jour reprendra."""

            def __getattr__(self, nom: str) -> Any:
                return getattr(base, nom)

            def connexion(self) -> Any:
                raise psycopg.OperationalError("base tombée")

        app.state.base = FileEnPanne()
        reponse = await part(client, fabrique.session(membre.id))
        assert reponse.status_code == 200
        etat = fabrique.admin.execute(
            "select state from public.mail_outbox where kind = 'depart_de_l_autre' and person_id = %s",
            (responsable.id,),
        ).fetchall()
        assert etat == [("queued",)]


async def test_deux_membres_qui_partent_ensemble_un_seul_part(
    client: httpx.AsyncClient, fabrique: Fabrique, duo: tuple[Personne, Personne]
) -> None:
    responsable, membre = duo
    session = fabrique.session(membre.id)

    def le_responsable_part(a: psycopg.Connection[Ligne]) -> None:
        en_tant_que(a, responsable.id)
        a.execute("select public.quitte_le_foyer()")

    reponse = await course(
        fabrique.admin, le_responsable_part, lambda: part(client, session), "quitte_le_foyer"
    )
    assert (reponse.status_code, reponse.json()["code"]) == (409, "seule_dans_le_foyer")
    assert a_un_profil(fabrique, membre.id)
    assert not a_un_profil(fabrique, responsable.id)
