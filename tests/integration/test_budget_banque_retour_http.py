# ruff: noqa: F811
"""Le retour de la banque, de bout en bout : route publique, base et faux Enable Banking (B5, D9).

La route est publique : le `state` seul désigne la demande. Les tests la frappent sans cookie, sauf quand la
session présentée est le sujet. Un espion se glisse entre la route et le faux : il compte les appels et peut
retoucher la session rendue (une autre banque, aucun compte) ou la retarder.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from _banque_http import (  # noqa: F401
    ACCORDS,
    CLE_DE_DEDOUBLONNAGE,
    Banque,
    appuie,
    avec_un_budget,
    banque,
    cle,
    connexion,
    nouvel_accord,
)
from _budget_http import ECRITURE, Acteur, Monde, monde  # noqa: F401
from faux_enable_banking import EN_TETES_REQUIS, VIE_D_UN_CODE_S

from popote_api.domain.banque.proposition import identite
from popote_api.infra.banque import Session
from popote_api.infra.secrets_banque import SecretIllisible
from popote_api.security import debit, retour_banque
from popote_api.security.debit import Politique

pytestmark = pytest.mark.integration

RETOURS = "/api/v1/budget/bank-authorizations/returns"
INTROUVABLE = {
    "type": "https://notre-popote.fr/problemes/autorisation_introuvable",
    "title": "Introuvable",
    "status": 404,
    "code": "autorisation_introuvable",
    "detail": "Cette demande d'accès n'existe pas ou n'est plus valable : recommence depuis Popote.",
}


def introuvable(reponse: httpx.Response) -> bool:
    """Le même `404` pour toute raison : seul l'identifiant de la requête (`instance`) change."""
    corps = {cle: valeur for cle, valeur in reponse.json().items() if cle != "instance"}
    return reponse.status_code == 404 and corps == INTROUVABLE


@dataclass
class Espion:
    """La banque vue par la route : chaque appel est noté ; la session échangée peut être retouchée."""

    banque: Any
    retouche: Callable[[Session], Session] = lambda session: session
    attente_s: float = 0.0
    appels: list[str] = field(default_factory=list)

    async def banques(self, country: str) -> Any:
        self.appels.append("banques")
        return await self.banque.banques(country)

    async def demarre(self, *args: Any, **kwargs: Any) -> Any:
        self.appels.append("demarre")
        return await self.banque.demarre(*args, **kwargs)

    async def echange(self, code: str) -> Session:
        self.appels.append("echange")
        session: Session = await self.banque.echange(code)
        await asyncio.sleep(self.attente_s)
        return self.retouche(session)

    async def ferme(self, session_id: str) -> None:
        self.appels.append("ferme")
        await self.banque.ferme(session_id)


@pytest.fixture
def espion(monde: Monde, banque: Banque) -> Espion:
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    espion = Espion(banque.client)
    application.state.banque_configuree = replace(application.state.banque_configuree, banque=espion)
    return espion


@dataclass(frozen=True)
class Depart:
    demande: UUID
    autorisation: str


async def part(monde: Monde, acteur: Acteur, usage: str = "joint") -> Depart:
    await avec_un_budget(monde.sam, monde.lea)
    corps = nouvel_accord(usage)
    reponse = await acteur.ecrit("POST", ACCORDS, corps)
    assert reponse.status_code == 201, reponse.text
    return Depart(UUID(corps["id"]), reponse.json()["url"].rsplit("/", 1)[1])


async def accorde(banque: Banque, depart: Depart) -> dict[str, str]:
    """La personne accepte à la banque : le corps que le front enverra, tiré de l'adresse de retour."""
    accord = await appuie(banque, f"/_test/accord/{depart.autorisation}")
    return {"state": accord["state"], "code": accord["code"]}


async def refuse(banque: Banque, depart: Depart) -> dict[str, str]:
    await appuie(banque, "/_test/refuse-l-accord")
    retour = await appuie(banque, f"/_test/accord/{depart.autorisation}")
    parametres = parse_qs(urlsplit(retour["redirect_url"]).query)
    return {"state": parametres["state"][0], "error": parametres["error"][0]}


async def revient(monde: Monde, corps: Any, cookies: dict[str, str] | None = None) -> httpx.Response:
    return await monde.sam.client.post(RETOURS, json=corps, headers=(cookies or {}) | ECRITURE)


def etat_de(monde: Monde, demande: UUID) -> str:
    ligne = monde.fabrique.admin.execute(
        "select state from public.budget_bank_authorization where id = %s", (demande,)
    ).fetchone()
    assert ligne is not None
    return str(ligne[0])


def connexions_de(monde: Monde, personne: Acteur) -> list[tuple[Any, ...]]:
    return monde.fabrique.admin.execute(
        "select id, state, account_use, required_psu_headers from public.budget_bank_connection"
        " where granted_by = %s",
        (personne.id,),
    ).fetchall()


def comptes_de(monde: Monde, connexion_id: UUID) -> list[tuple[Any, ...]]:
    return monde.fabrique.admin.execute(
        "select ordinal, last4, kind, encode(identity_hmac, 'hex'), owner_person_id, chosen"
        " from public.budget_bank_account where connection_id = %s order by ordinal",
        (connexion_id,),
    ).fetchall()


def sessions_a_fermer(monde: Monde, banque: Banque) -> set[str]:
    """Les sessions de CE faux mises en file de fermeture (d'autres bancs écrivent dans la même base)."""
    lignes = monde.fabrique.admin.execute(
        "select session_enc, aad from public.budget_bank_closure"
        " where done_at is null and next_attempt_at > now() - interval '10 minutes'"
    ).fetchall()
    sessions = set()
    for chiffre, contexte in lignes:
        try:
            session = banque.coffre.dechiffre(bytes(chiffre), contexte.encode()).decode()
        except SecretIllisible:
            continue
        if session in banque.faux.etat.sessions:
            sessions.add(session)
    return sessions


def branche_deja(monde: Monde, donneur: Acteur, *empreintes: str, usage: str = "joint") -> UUID:
    """Une connexion lue du foyer, dont les comptes des `empreintes` sont choisis."""
    connexion_id = connexion(monde, donneur, usage)
    for rang, empreinte in enumerate(empreintes):
        monde.fabrique.admin.execute(
            "insert into public.budget_bank_account (id, connection_id, account_use, owner_person_id,"
            " ordinal, last4, identity_hmac, kind, chosen)"
            " values (%s, %s, %s, %s, %s, '0000', decode(%s, 'hex'), 'CACC', true)",
            (
                uuid4(),
                connexion_id,
                usage,
                donneur.id if usage == "personal" else None,
                rang,
                identite(CLE_DE_DEDOUBLONNAGE, empreinte),
            ),
        )
    return connexion_id


# ── Le chemin nominal ───────────────────────────────────────────────────────────────────────────────────


async def test_le_retour_sans_cookie_ouvre_le_choix_du_compte(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    depart = await part(monde, monde.sam)
    reponse = await revient(monde, await accorde(banque, depart))
    assert reponse.status_code == 200, reponse.text
    assert reponse.json() == {"outcome": "received"}
    assert reponse.headers["Cache-Control"] == "no-store"
    assert etat_de(monde, depart.demande) == "consumed"

    [(connexion_id, etat, usage, en_tetes)] = connexions_de(monde, monde.sam)
    assert (etat, usage, tuple(en_tetes)) == ("choosing_account", "joint", EN_TETES_REQUIS)
    assert comptes_de(monde, connexion_id) == [
        (0, "0189", "CACC", identite(CLE_DE_DEDOUBLONNAGE, "empreinte-joint"), None, False),
        (1, "0912", "CACC", identite(CLE_DE_DEDOUBLONNAGE, "empreinte-personnel"), None, False),
    ]
    secret = monde.fabrique.admin.execute(
        "select key_id, session_enc from public.budget_bank_secret where connection_id = %s", (connexion_id,)
    ).fetchone()
    assert secret is not None and secret[0] == 1
    session = banque.coffre.dechiffre(bytes(secret[1]), f"budget_bank_secret|session|{connexion_id}".encode())
    assert session.decode() in banque.faux.etat.sessions


async def test_le_retour_avec_sa_propre_session_marche_aussi(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    depart = await part(monde, monde.sam)
    reponse = await revient(monde, await accorde(banque, depart), monde.sam.cookies)
    assert reponse.json() == {"outcome": "received"}


async def test_le_passage_perso_ne_propose_pas_le_joint_branche(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    branche_deja(monde, monde.sam, "empreinte-joint")
    depart = await part(monde, monde.lea, "personal")
    assert (await revient(monde, await accorde(banque, depart))).json() == {"outcome": "received"}
    [(connexion_id, etat, usage, _)] = connexions_de(monde, monde.lea)
    assert (etat, usage) == ("choosing_account", "personal")
    assert comptes_de(monde, connexion_id) == [
        (0, "0912", "CACC", identite(CLE_DE_DEDOUBLONNAGE, "empreinte-personnel"), monde.lea.id, False)
    ]


async def test_un_compte_sans_identifiant_n_est_pas_propose(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    banque.faux.avec_un_compte_bloque = True
    depart = await part(monde, monde.sam)
    await revient(monde, await accorde(banque, depart))
    [(connexion_id, *_)] = connexions_de(monde, monde.sam)
    assert [compte[1] for compte in comptes_de(monde, connexion_id)] == ["0189", "0912"]


# ── Les issues sans connexion ───────────────────────────────────────────────────────────────────────────


async def test_un_refus_a_la_banque_ne_branche_rien(monde: Monde, banque: Banque, espion: Espion) -> None:
    depart = await part(monde, monde.sam)
    espion.appels.clear()
    reponse = await revient(monde, await refuse(banque, depart))
    assert reponse.json() == {"outcome": "refused"}
    assert etat_de(monde, depart.demande) == "refused"
    assert connexions_de(monde, monde.sam) == []
    assert espion.appels == []


async def test_un_retour_sans_code_vaut_un_refus(monde: Monde, banque: Banque, espion: Espion) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    del corps["code"]
    assert (await revient(monde, corps)).json() == {"outcome": "refused"}
    assert "echange" not in espion.appels


async def test_un_code_perime_chez_le_prestataire_rend_refused(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    banque.faux.etat.autorisations[depart.autorisation].code_cree_a -= VIE_D_UN_CODE_S + 1
    reponse = await revient(monde, corps)
    assert reponse.json() == {"outcome": "refused"}
    assert etat_de(monde, depart.demande) == "refused"
    assert connexions_de(monde, monde.sam) == []


async def test_aucun_compte_a_proposer_rend_no_accounts_et_ferme_la_session(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    branche_deja(monde, monde.sam, "empreinte-joint")
    branche_deja(monde, monde.sam, "empreinte-personnel", usage="personal")
    depart = await part(monde, monde.lea, "personal")
    assert (await revient(monde, await accorde(banque, depart))).json() == {"outcome": "no_accounts"}
    assert etat_de(monde, depart.demande) == "no_accounts"
    assert connexions_de(monde, monde.lea) == []
    assert sessions_a_fermer(monde, banque) == set(banque.faux.etat.sessions)


# ── Le rejeu : recharger la page ────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("issue", ["received", "refused", "no_accounts"])
async def test_retour_rejoue_200_sans_second_echange(
    monde: Monde, banque: Banque, espion: Espion, issue: str
) -> None:
    if issue == "no_accounts":
        espion.retouche = lambda session: replace(session, comptes=())
    depart = await part(monde, monde.sam)
    corps = await (refuse if issue == "refused" else accorde)(banque, depart)
    premiere = await revient(monde, corps)
    espion.appels.clear()
    rejouee = await revient(monde, corps)
    assert premiere.json() == rejouee.json() == {"outcome": issue}
    assert espion.appels == []
    # La session d'une autre personne ne lit pas l'issue d'une demande déjà terminée.
    assert introuvable(await revient(monde, corps, monde.lea.cookies))


async def test_retour_rejoue_hors_fenetre_404(monde: Monde, banque: Banque, espion: Espion) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    await revient(monde, corps)
    monde.fabrique.admin.execute(
        "update public.budget_bank_authorization set expires_at = now() - interval '1 second',"
        " created_at = now() - interval '16 minutes' where id = %s",
        (depart.demande,),
    )
    reponse = await revient(monde, corps)
    assert introuvable(reponse)


# ── Un seul 404, et rien ne part vers la banque ─────────────────────────────────────────────────────────


async def test_retour_perime_404(monde: Monde, banque: Banque, espion: Espion) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    monde.fabrique.admin.execute(
        "update public.budget_bank_authorization set expires_at = now() - interval '1 second',"
        " created_at = now() - interval '16 minutes' where id = %s",
        (depart.demande,),
    )
    espion.appels.clear()
    reponse = await revient(monde, corps)
    assert introuvable(reponse)
    assert espion.appels == []


def _formes_fausses(state: str) -> list[str]:
    identifiant, secret = state.split(".")
    return [
        "",
        "pas-un-state",
        identifiant,
        f"{identifiant}.",
        f"{identifiant.upper()}.{secret}",
        f"{{{identifiant}}}.{secret}",
        f"{identifiant}.{secret[:-1]}",
        f"{identifiant}.{secret}A",
        f"{identifiant}.{secret[:-1]}+",
        f"{identifiant}.{secret}=",
        f"{identifiant}:{secret}",
        f" {state}",
        f"{state}\n",
    ]


async def test_retour_sans_etat_valide_ne_touche_pas_la_banque(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    identifiant, secret = corps["state"].split(".")
    autre_secret = ("B" if secret[0] == "A" else "A") + secret[1:]
    espion.appels.clear()
    for state in (f"{uuid4()}.{secret}", f"{identifiant}.{autre_secret}"):
        reponse = await revient(monde, corps | {"state": state})
        assert introuvable(reponse), repr(state)
    assert espion.appels == []
    assert etat_de(monde, depart.demande) == "pending"
    assert (await revient(monde, corps)).json() == {"outcome": "received"}


async def test_un_state_mal_forme_ne_touche_ni_la_base_ni_la_banque(
    monde: Monde, banque: Banque, monkeypatch: pytest.MonkeyPatch
) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)

    async def interdit(*_: Any) -> None:
        raise AssertionError("un state mal formé a atteint la base")

    monkeypatch.setattr(retour_banque, "_traite", interdit)
    for state in _formes_fausses(corps["state"]):
        assert introuvable(await revient(monde, corps | {"state": state})), repr(state)


async def test_retour_autre_personne_404(monde: Monde, banque: Banque, espion: Espion) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    espion.appels.clear()
    for intrus in (monde.lea, monde.eve, monde.orpheline):
        reponse = await revient(monde, corps, intrus.cookies)
        assert introuvable(reponse)
    assert espion.appels == []
    assert banque.faux.etat.autorisations[depart.autorisation].code_utilise is False
    assert etat_de(monde, depart.demande) == "pending"
    # Un cookie illisible ou d'une session close ne désigne personne : le `state` seul compte.
    illisible = {"Cookie": "__Host-popote_session=illisible"}
    assert (await revient(monde, corps, illisible)).json() == {"outcome": "received"}


async def test_retour_pendant_l_echange_404(monde: Monde, banque: Banque, espion: Espion) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    monde.fabrique.admin.execute(
        "update public.budget_bank_authorization"
        " set state = 'exchanging', lease_until = now() + interval '1 minute' where id = %s",
        (depart.demande,),
    )
    espion.appels.clear()
    assert introuvable(await revient(monde, corps))
    assert espion.appels == []


async def test_retour_apres_changement_de_foyer_404(monde: Monde, banque: Banque, espion: Espion) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    nouveau = monde.fabrique.foyer()
    monde.fabrique.admin.execute(
        "update public.user_profile set household_id = %s, created_at = now() where id = %s",
        (nouveau, monde.sam.id),
    )
    espion.appels.clear()
    assert introuvable(await revient(monde, corps))
    assert introuvable(await revient(monde, corps, monde.sam.cookies))
    assert espion.appels == []
    assert connexions_de(monde, monde.sam) == []


async def test_retour_aspsp_different_404_et_la_demande_meurt(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    espion.retouche = lambda session: replace(session, aspsp_name="Une autre banque")
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    reponse = await revient(monde, corps)
    assert introuvable(reponse)
    assert etat_de(monde, depart.demande) == "expired"
    assert connexions_de(monde, monde.sam) == []
    assert sessions_a_fermer(monde, banque) == set(banque.faux.etat.sessions)
    espion.appels.clear()
    assert introuvable(await revient(monde, corps))
    assert espion.appels == []


async def test_retour_ne_repond_jamais_401(monde: Monde, banque: Banque) -> None:
    corps_faux: list[Any] = [
        None,
        {},
        [],
        "texte",
        {"state": 12},
        {"state": None},
        {"state": "x" * 10_000},
        {"state": f"{uuid4()}.{'A' * 43}", "inconnu": True},
        {"state": f"{uuid4()}.{'A' * 43}", "code": ""},
        {"state": f"{uuid4()}.{'A' * 43}", "code": "c"},
    ]
    for corps in corps_faux:
        for cookies in ({}, {"Cookie": "__Host-popote_session=illisible"}):
            reponse = await revient(monde, corps, cookies)
            assert reponse.status_code in {404, 422}, (corps, reponse.text)
    brut = await monde.sam.client.post(
        RETOURS, content=b"{", headers={**ECRITURE, "Content-Type": "application/json"}
    )
    assert brut.status_code == 422


# ── La banque défaille ──────────────────────────────────────────────────────────────────────────────────


async def test_une_panne_a_l_echange_rend_503_et_ne_branche_rien(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    await appuie(banque, "/_test/panne")
    reponse = await revient(monde, corps)
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_indisponible")
    assert connexions_de(monde, monde.sam) == []
    # L'échange a été tenté : la demande ne se reprend pas, un rechargement rend le même 404.
    assert introuvable(await revient(monde, corps))


async def test_sans_coffre_le_retour_rend_503_sans_rien_toucher(monde: Monde, banque: Banque) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    application.state.banque_configuree = replace(application.state.banque_configuree, coffre=None)
    reponse = await revient(monde, corps)
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_indisponible")
    assert etat_de(monde, depart.demande) == "pending"


async def test_une_banque_lente_rend_503_et_l_echange_se_termine_quand_meme(
    monde: Monde, banque: Banque, espion: Espion, monkeypatch: pytest.MonkeyPatch
) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    monkeypatch.setattr(retour_banque, "DELAI_DU_RETOUR_S", 0.05)
    espion.attente_s = 0.3
    reponse = await revient(monde, corps)
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_indisponible")
    await asyncio.gather(*retour_banque.ECHANGES_EN_COURS)
    # Le code est consommé chez le prestataire : l'échange va au bout, le rechargement en lit l'issue.
    assert etat_de(monde, depart.demande) == "consumed"
    assert (await revient(monde, corps)).json() == {"outcome": "received"}
    assert espion.appels.count("echange") == 1


async def test_un_rangement_en_echec_met_la_session_en_fermeture(
    monde: Monde, banque: Banque, espion: Espion, monkeypatch: pytest.MonkeyPatch
) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    monkeypatch.setattr(retour_banque, "TERMINE", "select public.n_existe_pas() as resultat")
    reponse = await revient(monde, corps)
    assert reponse.status_code == 500
    # Le code est consommé chez le prestataire : la session obtenue n'est ni branchée ni perdue.
    assert connexions_de(monde, monde.sam) == []
    assert sessions_a_fermer(monde, banque) == set(banque.faux.etat.sessions) != set()
    assert etat_de(monde, depart.demande) == "expired"
    assert introuvable(await revient(monde, corps))


async def test_sans_file_de_fermeture_la_session_est_fermee_chez_le_prestataire(
    monde: Monde, banque: Banque, espion: Espion, monkeypatch: pytest.MonkeyPatch
) -> None:
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    monkeypatch.setattr(retour_banque, "TERMINE", "select public.n_existe_pas() as resultat")
    monkeypatch.setattr(retour_banque, "ECARTE", "select public.n_existe_pas()")
    reponse = await revient(monde, corps)
    assert reponse.status_code == 500
    assert [session.statut for session in banque.faux.etat.sessions.values()] == ["CLOSED"]
    assert connexions_de(monde, monde.sam) == []


# ── Débit et journal ────────────────────────────────────────────────────────────────────────────────────


async def test_le_debit_par_adresse_arrete_le_retour(
    monde: Monde, banque: Banque, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(debit, "ECRITURE_PAR_ADRESSE", Politique("write", 2, 60))
    corps = {"state": f"{uuid4()}.{'A' * 43}", "code": "c"}
    assert [(await revient(monde, corps)).status_code for _ in range(2)] == [404, 404]
    refus = await revient(monde, corps)
    assert (refus.status_code, refus.json()["code"]) == (429, "trop_de_requetes")


async def test_ni_state_ni_code_ni_session_au_journal(
    monde: Monde, banque: Banque, espion: Espion, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    depart = await part(monde, monde.sam)
    corps = await accorde(banque, depart)
    await revient(monde, corps)
    await revient(monde, corps)
    espion.retouche = lambda session: replace(session, aspsp_name="Une autre banque")
    autre = await part(monde, monde.lea, "personal")
    corps_autre = await accorde(banque, autre)
    await revient(monde, corps_autre)

    secrets_vus = [
        corps["state"],
        corps["state"].split(".")[1],
        corps["code"],
        corps_autre["state"].split(".")[1],
        corps_autre["code"],
        *banque.faux.etat.sessions,
        *(c.uid for s in banque.faux.etat.sessions.values() for c in s.comptes if c.uid),
    ]
    journal = caplog.text
    assert caplog.records
    for secret in secrets_vus:
        assert secret not in journal
