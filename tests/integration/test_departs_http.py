"""0.4ter F8b : `POST /internal/departures/processing`, la passe quotidienne des départs, de bout en bout.

La route est signée (`404` sinon) ; elle rappelle à J-7, efface à l'échéance (drapeau armé), vide Auth, puis
la file d'envoi, et rend des nombres. Le vrai Auth de la pile locale supprime les comptes ; ses pannes sont
simulées. Les départs se posent en direct (`test_departs_sql`). La passe traite toute la base : chaque test
part d'une base sans départ ni mail en attente, ce que `base_sans_depart` vérifie. Données inventées.
"""

# ruff: noqa: F811, F401

import asyncio
import logging
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from _fabrique import Fabrique
from _suppression import nombre
from test_departs_sql import Ligne, drapeau, partie
from test_reauthentification import Personne, fabrique_de_banc, sans_coupe_circuit
from test_suppression_route import TOUS_LES_JETONS_VIDES, AuthEnPanne, AuthEnregistre

from popote_api.infra.mails import BoiteDeTest, MessageRappelDEffacement
from popote_api.security import departs, signature

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("lance la tâche des départs, qui prend tous les mails dus"),
]

ROUTE = "/internal/departures/processing"
SECRET_INTERNE = "i" * 32
CORPS_DE_PG_NET = b"{}"
CLES_DE_LA_REPONSE = {
    "reminders_sent",
    "accounts_erased",
    "remaining",
    "abandoned",
    "dropped",
    "armed",
    "due",
}
PRENOM = "Prénom-Secret"


@pytest.fixture
def base_sans_depart(fabrique: Fabrique) -> None:
    """La passe compte toute la base : un reste d'un autre test fausserait les nombres attendus."""
    restes = fabrique.admin.execute(
        "select (select count(*) from public.account_departure),"
        " (select count(*) from public.compte_a_supprimer),"
        " (select count(*) from public.mail_outbox where state <> 'sent')"
    ).fetchone()
    assert restes == (0, 0, 0), (
        "La base locale garde des départs ou des mails d'un autre essai : les retirer."
    )


@pytest.fixture
def interne(
    fabrique_de_banc: Callable[..., Personne], sans_coupe_circuit: None, base_sans_depart: None
) -> Personne:
    return fabrique_de_banc(mail_provider="local", internal_secret=SECRET_INTERNE)


def signee(corps: bytes = CORPS_DE_PG_NET, *, chemin: str = ROUTE, decalage: int = 0) -> dict[str, str]:
    valeur = signature.signe(
        SECRET_INTERNE.encode(), "POST", chemin.encode(), corps, int(time.time()) + decalage
    )
    return {signature.EN_TETE: valeur, "Content-Type": "application/json"}


async def passe(interne: Personne, en_tetes: dict[str, str] | None = None) -> httpx.Response:
    """La passe, appelée comme `pg_net` l'appelle : le corps `{}`, signé."""
    return await interne.banc.client().post(
        ROUTE, content=CORPS_DE_PG_NET, headers=signee() if en_tetes is None else en_tetes
    )


async def bilan(interne: Personne) -> dict[str, Any]:
    reponse = await passe(interne)
    assert reponse.status_code == 200, reponse.text
    corps: dict[str, Any] = reponse.json()
    return corps


def boite(interne: Personne) -> BoiteDeTest:
    mails = interne.banc.app.state.mails
    assert isinstance(mails, BoiteDeTest)
    return mails


def adresse(admin: psycopg.Connection[Ligne], personne: UUID) -> str:
    ligne = admin.execute("select email from auth.users where id = %s", (personne,)).fetchone()
    assert ligne is not None
    return str(ligne[0])


def existe_chez_auth(admin: psycopg.Connection[Ligne], personne: UUID) -> bool:
    return nombre(admin, "select count(*) from auth.users where id = %s", personne) == 1


def inscrite(admin: psycopg.Connection[Ligne], personne: UUID) -> bool:
    return nombre(admin, "select count(*) from public.compte_a_supprimer where person_id = %s", personne) == 1


def echue(fabrique: Fabrique) -> UUID:
    """Un départ échu depuis deux jours, dont le compte peut passer par le vrai Auth."""
    personne = partie(fabrique, -timedelta(days=2))
    fabrique.admin.execute(TOUS_LES_JETONS_VIDES, (personne,))
    return personne


def rappels_pour(interne: Personne, personne: UUID) -> list[MessageRappelDEffacement]:
    destinataire = adresse(interne.banc.fabrique.admin, personne)
    return [message for message in boite(interne).rappels if message.destinataire == destinataire]


class TestLaSignature:
    # Signées pendant le test, pas à la collecte : une signature déjà périmée ferait passer chaque cas.
    @pytest.mark.parametrize(
        "faute",
        [
            pytest.param(lambda: {"Content-Type": "application/json"}, id="absente"),
            pytest.param(lambda: signee(decalage=-301), id="perimee"),
            pytest.param(lambda: signee(chemin="/internal/accounts/deletions"), id="d-un-autre-chemin"),
            pytest.param(lambda: signee(b""), id="d-un-autre-corps"),
        ],
    )
    async def test_une_requete_mal_signee_rend_404_et_ne_fait_rien(
        self, interne: Personne, faute: Callable[[], dict[str, str]]
    ) -> None:
        personne = partie(interne.banc.fabrique, timedelta(days=6))
        reponse = await passe(interne, faute())
        assert reponse.status_code == 404
        assert reponse.json()["code"] == "introuvable"
        assert rappels_pour(interne, personne) == []

    async def test_la_signature_calculee_par_la_base_sur_le_corps_de_pg_net_est_acceptee(
        self, interne: Personne
    ) -> None:
        ligne = interne.banc.fabrique.admin.execute(
            "select private.signe_interne('POST', %s, %s, %s, extract(epoch from now())::bigint)",
            (ROUTE, CORPS_DE_PG_NET, SECRET_INTERNE),
        ).fetchone()
        assert ligne is not None
        reponse = await passe(interne, {signature.EN_TETE: ligne[0], "Content-Type": "application/json"})
        assert reponse.status_code == 200


class TestLaReponse:
    async def test_elle_ne_porte_que_des_nombres_et_le_drapeau(self, interne: Personne) -> None:
        partie(interne.banc.fabrique, timedelta(days=6))
        corps = await bilan(interne)
        assert set(corps) == CLES_DE_LA_REPONSE
        assert corps.pop("armed") is False
        assert all(type(valeur) is int for valeur in corps.values())

    async def test_les_mails_abandonnes_et_ecartes_se_comptent_a_part(self, interne: Personne) -> None:
        fabrique = interne.banc.fabrique
        destinataire = fabrique.compte()
        for etat, cle in (("abandoned", "a"), ("abandoned", "b"), ("dropped", "c")):
            fabrique.admin.execute(
                "insert into public.mail_outbox (kind, person_id, params, dedupe_key, deadline_at, state)"
                " values ('depart_de_l_autre', %s, jsonb_build_object('prenom_parti', 'Alix'), %s,"
                " now() - interval '1 day', %s)",
                (destinataire, cle, etat),
            )
        corps = await bilan(interne)
        assert (corps["abandoned"], corps["dropped"]) == (2, 1)


class TestLeRappel:
    async def test_a_j_moins_sept_le_rappel_part_une_seule_fois(self, interne: Personne) -> None:
        personne = partie(interne.banc.fabrique, timedelta(days=6))
        premier = await bilan(interne)
        assert (premier["reminders_sent"], premier["remaining"]) == (1, 0)
        assert len(rappels_pour(interne, personne)) == 1
        etat = interne.banc.fabrique.admin.execute(
            "select state from public.mail_outbox where person_id = %s", (personne,)
        ).fetchall()
        assert etat == [("sent",)]

        rejeu = await bilan(interne)  # dans les 300 s de la signature : même état, aucun second mail
        assert rejeu["reminders_sent"] == 0
        assert len(rappels_pour(interne, personne)) == 1

    async def test_a_j_moins_huit_rien(self, interne: Personne) -> None:
        personne = partie(interne.banc.fabrique, timedelta(days=8))
        assert (await bilan(interne))["reminders_sent"] == 0
        assert rappels_pour(interne, personne) == []

    async def test_au_dela_de_vingt_comptes_le_reste_se_compte_et_la_passe_suivante_le_finit(
        self, interne: Personne
    ) -> None:
        for _ in range(departs.COMPTES_PAR_PASSE + 3):
            partie(interne.banc.fabrique, timedelta(days=6))
        premier = await bilan(interne)
        assert (premier["reminders_sent"], premier["remaining"]) == (departs.COMPTES_PAR_PASSE, 3)
        second = await bilan(interne)
        assert (second["reminders_sent"], second["remaining"]) == (3, 0)
        assert len(boite(interne).rappels) == departs.COMPTES_PAR_PASSE + 3


class TestLEffacement:
    async def test_drapeau_desarme_le_compte_echu_reste_et_se_voit(self, interne: Personne) -> None:
        fabrique = interne.banc.fabrique
        personne = echue(fabrique)
        interne.banc.app.state.auth_admin = auth = AuthEnregistre()
        corps = await bilan(interne)
        assert (corps["armed"], corps["due"], corps["accounts_erased"], corps["remaining"]) == (
            False,
            1,
            0,
            0,
        )
        assert auth.appels == []
        assert existe_chez_auth(fabrique.admin, personne)

    @pytest.mark.usefixtures("drapeau")
    async def test_drapeau_arme_le_compte_echu_s_efface_jusque_chez_auth(self, interne: Personne) -> None:
        fabrique = interne.banc.fabrique
        personne = echue(fabrique)
        interne.banc.app.state.auth_admin = auth = AuthEnregistre()
        corps = await bilan(interne)
        assert (corps["armed"], corps["due"], corps["accounts_erased"], corps["remaining"]) == (True, 0, 1, 0)
        assert auth.appels == [personne]
        assert not existe_chez_auth(fabrique.admin, personne)
        assert not inscrite(fabrique.admin, personne)

        rejeu = await bilan(interne)
        assert (rejeu["accounts_erased"], rejeu["remaining"]) == (0, 0)
        assert auth.appels == [personne]

    @pytest.mark.usefixtures("drapeau")
    async def test_auth_n_est_appele_qu_une_fois_la_personne_inscrite_en_base(
        self, interne: Personne
    ) -> None:
        fabrique = interne.banc.fabrique
        personne = echue(fabrique)
        vues: list[bool] = []

        class AuthQuiRegarde(AuthEnregistre):
            async def supprime_compte(self, identifiant: UUID) -> None:
                # Lu par une autre connexion : seule une transaction validée se voit.
                vues.append(inscrite(fabrique.admin, identifiant))
                await super().supprime_compte(identifiant)

        interne.banc.app.state.auth_admin = AuthQuiRegarde()
        await bilan(interne)
        assert vues == [True]
        assert not existe_chez_auth(fabrique.admin, personne)

    @pytest.mark.usefixtures("drapeau")
    async def test_auth_en_panne_le_compte_reste_a_vider_puis_la_passe_suivante_le_finit(
        self, interne: Personne
    ) -> None:
        fabrique = interne.banc.fabrique
        personne = echue(fabrique)
        interne.banc.app.state.auth_admin = AuthEnPanne()
        corps = await bilan(interne)
        assert (corps["accounts_erased"], corps["due"], corps["remaining"]) == (1, 0, 1)
        assert inscrite(fabrique.admin, personne) and existe_chez_auth(fabrique.admin, personne)

        interne.banc.app.state.auth_admin = AuthEnregistre()
        suivante = await bilan(interne)
        assert (suivante["accounts_erased"], suivante["remaining"]) == (0, 0)
        assert not inscrite(fabrique.admin, personne) and not existe_chez_auth(fabrique.admin, personne)


class TestLesDelais:
    async def test_une_file_trop_longue_pour_le_budget_attend_la_passe_suivante(
        self, interne: Personne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for _ in range(3):
            partie(interne.banc.fabrique, timedelta(days=6))
        monkeypatch.setattr(departs, "BUDGET_DE_LA_FILE_S", 0.5)

        class BoiteLente(BoiteDeTest):
            async def envoie_le_rappel_d_effacement(self, message: MessageRappelDEffacement) -> str | None:
                await asyncio.sleep(0.3)
                return await super().envoie_le_rappel_d_effacement(message)

        interne.banc.app.state.mails = lente = BoiteLente()
        debut = time.monotonic()
        corps = await bilan(interne)
        assert time.monotonic() - debut < 2
        assert corps["reminders_sent"] == 3
        assert 1 <= len(lente.rappels) < 3

    @pytest.mark.usefixtures("drapeau")
    async def test_un_auth_trop_lent_n_empeche_pas_la_passe_de_repondre(
        self, interne: Personne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        personne = echue(interne.banc.fabrique)
        monkeypatch.setattr(departs, "DELAI_DU_TRAVAIL_S", 0.5)

        class AuthLent(AuthEnregistre):
            async def supprime_compte(self, identifiant: UUID) -> None:
                await asyncio.sleep(5)

        interne.banc.app.state.auth_admin = AuthLent()
        debut = time.monotonic()
        corps = await bilan(interne)
        assert time.monotonic() - debut < 2
        assert (corps["accounts_erased"], corps["remaining"]) == (1, 1)
        assert inscrite(interne.banc.fabrique.admin, personne)


class TestLeJournal:
    async def test_ni_adresse_ni_prenom_dans_le_journal(
        self, interne: Personne, caplog: pytest.LogCaptureFixture
    ) -> None:
        fabrique = interne.banc.fabrique
        rappelee = partie(fabrique, timedelta(days=6))
        retiree = fabrique.compte()
        fabrique.admin.execute(
            "select private.met_en_file('retrait', %s, '{}', jsonb_build_object('prenom_reste', %s::text),"
            " 'journal', now() + interval '1 day')",
            (retiree, PRENOM),
        )
        boite(interne).en_panne = True  # les échecs se journalisent aussi
        with caplog.at_level(logging.DEBUG):
            await bilan(interne)
            boite(interne).en_panne = False
            interne.banc.fabrique.admin.execute(
                "update public.mail_outbox set next_attempt_at = now() where state = 'queued'"
            )
            await bilan(interne)
        assert len(boite(interne).retraits) == 1
        for secret in (adresse(fabrique.admin, rappelee), adresse(fabrique.admin, retiree), PRENOM):
            assert secret not in caplog.text
