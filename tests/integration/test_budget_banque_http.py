# ruff: noqa: F811
"""Les routes de la banque de bout en bout : la base, la route et un faux Enable Banking fidèle au contrat."""

import asyncio
import base64
import hashlib
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from _banque_http import (  # noqa: F401
    ACCORDS,
    BANQUE_D_EXEMPLE,
    RETOUR,
    Banque,
    appuie,
    avec_un_budget,
    banque,
    cle,
    connexion,
    nouvel_accord,
)
from _budget_http import SETUP, Acteur, Monde, monde  # noqa: F401

from popote_api.infra.banque import AucuneBanque, BanqueDeLaListe, Demarrage
from popote_api.infra.banque_fabrique import DispositifBancaire

pytestmark = pytest.mark.integration

BANQUES = "/api/v1/budget/banks"
GROUPE = "Groupe d'exemple"


def demandes(monde: Monde) -> list[tuple[Any, ...]]:
    return monde.fabrique.admin.execute(
        "select a.id, a.person_id, a.account_use, a.purpose, a.aspsp_name, a.secret_hash, a.state,"
        " a.disclosure_version from public.budget_bank_authorization a join public.user_profile u"
        " on u.id = a.person_id where u.id in (%s, %s, %s)",
        (monde.sam.id, monde.lea.id, monde.eve.id),
    ).fetchall()


# ── GET /budget/banks ───────────────────────────────────────────────────────────────────────────────────


async def test_la_racine_montre_un_groupe_en_une_entree_qui_compte_ses_caisses(
    monde: Monde, banque: Banque
) -> None:
    reponse = await monde.sam.lit(BANQUES)
    assert reponse.status_code == 200, reponse.text
    assert reponse.json() == {
        "items": [
            {"name": "Banque d'exemple", "country": "FR", "group": None, "entities_count": 1},
            {"name": GROUPE, "country": "FR", "group": {"name": GROUPE}, "entities_count": 15},
        ],
        "next_cursor": None,
    }
    assert reponse.headers["Cache-Control"] == "no-store"
    rejouee = await monde.sam.client.get(
        BANQUES, headers=monde.sam.cookies | {"If-None-Match": reponse.headers["ETag"]}
    )
    assert rejouee.status_code == 304


async def test_les_caisses_d_un_groupe_se_lisent_par_pages_et_se_cherchent(
    monde: Monde, banque: Banque
) -> None:
    chemin = f"{BANQUES}?group={quote(GROUPE)}&limit=10"
    premiere = (await monde.lea.lit(chemin)).json()
    assert [entree["name"] for entree in premiere["items"]] == [
        f"Caisse d'exemple {i:02d}" for i in range(1, 11)
    ]
    assert {entree["entities_count"] for entree in premiere["items"]} == {1}
    seconde = (await monde.lea.lit(f"{chemin}&cursor={premiere['next_cursor']}")).json()
    assert [entree["name"] for entree in seconde["items"]] == [
        f"Caisse d'exemple {i:02d}" for i in range(11, 16)
    ]
    assert seconde["next_cursor"] is None
    cherchee = (await monde.lea.lit(f"{chemin}&query={quote('CAISSE D\u2019EXEMPLE 07')}")).json()
    assert [entree["name"] for entree in cherchee["items"]] == ["Caisse d'exemple 07"]
    assert (await monde.lea.lit(f"{BANQUES}?group=Inconnu")).json() == {"items": [], "next_cursor": None}


async def test_la_liste_lue_sert_encore_quand_la_banque_tombe(monde: Monde, banque: Banque) -> None:
    assert (await monde.sam.lit(BANQUES)).status_code == 200
    await appuie(banque, "/_test/panne")
    assert (await monde.lea.lit(BANQUES)).status_code == 200


async def test_une_banque_en_panne_rend_503_a_reessayer(monde: Monde, banque: Banque) -> None:
    await appuie(banque, "/_test/panne")
    reponse = await monde.sam.lit(BANQUES)
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_indisponible")


async def test_une_banque_pas_configuree_le_dit_a_part(monde: Monde, banque: Banque) -> None:
    # Réessayer n'y change rien : le front annonce le branchement pour plus tard, sans « Réessayer ».
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    application.state.banque_configuree = DispositifBancaire(AucuneBanque(), None, None)
    for _ in range(2):
        reponse = await monde.sam.lit(BANQUES)
        assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_non_configuree")
        assert "retry-after" not in reponse.headers
    reponse = await monde.sam.ecrit("POST", ACCORDS, nouvel_accord())
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_non_configuree")
    assert banque.faux.etat.autorisations == {}


async def test_sans_coffre_le_depart_dit_la_banque_pas_configuree(monde: Monde, banque: Banque) -> None:
    await avec_un_budget(monde.sam)
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    application.state.banque_configuree = replace(application.state.banque_configuree, coffre=None)
    assert (await monde.sam.lit(BANQUES)).status_code == 200
    reponse = await monde.sam.ecrit("POST", ACCORDS, nouvel_accord())
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_non_configuree")
    assert banque.faux.etat.autorisations == {}


async def test_la_recherche_et_le_groupe_sont_bornes(monde: Monde, banque: Banque) -> None:
    for parametres in ("query=" + "a" * 121, "group=", "group=" + "g" * 121, "limit=101"):
        assert (await monde.sam.lit(f"{BANQUES}?{parametres}")).status_code == 422, parametres


# ── POST /budget/bank-authorizations ───────────────────────────────────────────────────────────────────


async def test_le_depart_du_joint_annonce_les_lectures_et_lie_la_demande_a_son_secret(
    monde: Monde, banque: Banque
) -> None:
    await avec_un_budget(monde.sam)
    corps = nouvel_accord()
    avant = datetime.now(UTC)
    reponse = await monde.sam.ecrit("POST", ACCORDS, corps)
    assert reponse.status_code == 201, reponse.text
    rendu = reponse.json()
    assert rendu["id"] == corps["id"]
    assert rendu["url"].startswith("https://auth.enablebanking.com/")
    assert (
        avant + timedelta(minutes=14)
        < datetime.fromisoformat(rendu["expires_at"])
        <= avant + timedelta(minutes=16)
    )
    assert rendu["disclosure"] == {
        "automatic_reads_per_day": 2,
        "min_reads_per_day": 2,
        "manual_refresh": True,
        "max_unattended_reads_per_24h": 4,
        "balance": True,
        "consent_days": 180,
    }
    (envoyee,) = banque.faux.etat.autorisations.values()
    assert (envoyee.redirect_url, envoyee.balances, envoyee.aspsp) == (RETOUR, True, BANQUE_D_EXEMPLE)
    assert avant + timedelta(days=179) < envoyee.valid_until <= datetime.now(UTC) + timedelta(days=180)
    identifiant, secret = envoyee.state.split(".")
    assert identifiant == corps["id"] and len(secret) == 43
    ((_, personne, usage, intention, nom, empreinte, etat, version),) = demandes(monde)
    assert (personne, usage, intention, nom, etat, version) == (
        monde.sam.id,
        "joint",
        "new",
        "Banque d'exemple",
        "pending",
        1,
    )
    assert bytes(empreinte) == hashlib.sha256(base64.urlsafe_b64decode(secret + "=")).digest()


async def test_le_depart_d_un_perso_n_annonce_ni_ne_demande_de_solde(monde: Monde, banque: Banque) -> None:
    await avec_un_budget(monde.lea)
    reponse = await monde.lea.ecrit("POST", ACCORDS, nouvel_accord("personal"))
    assert reponse.status_code == 201, reponse.text
    assert (reponse.json()["disclosure"]["balance"], reponse.json()["disclosure"]["min_reads_per_day"]) == (
        False,
        1,
    )
    (envoyee,) = banque.faux.etat.autorisations.values()
    assert envoyee.balances is False


async def test_le_meme_depart_rejoue_rend_la_meme_reponse_sans_second_accord(
    monde: Monde, banque: Banque
) -> None:
    await avec_un_budget(monde.sam)
    corps, cle_d_idempotence = nouvel_accord(), str(uuid4())
    premiere = await monde.sam.ecrit("POST", ACCORDS, corps, cle=cle_d_idempotence)
    seconde = await monde.sam.ecrit("POST", ACCORDS, corps, cle=cle_d_idempotence)
    assert (premiere.status_code, seconde.status_code) == (201, 201)
    assert premiere.json() == seconde.json()
    assert len(banque.faux.etat.autorisations) == 1
    autre_cle = await monde.sam.ecrit("POST", ACCORDS, corps)
    assert (autre_cle.status_code, autre_cle.json()["code"]) == (409, "identifiant_pris")


async def test_le_renouvellement_part_vers_la_banque_du_consentement(monde: Monde, banque: Banque) -> None:
    await avec_un_budget(monde.sam)
    ancienne = connexion(monde, monde.sam, etat="expired")
    corps = {"id": str(uuid4()), "purpose": "renew", "account_use": "joint", "supersedes": str(ancienne)}
    reponse = await monde.sam.ecrit("POST", ACCORDS, corps)
    assert reponse.status_code == 201, reponse.text
    (envoyee,) = banque.faux.etat.autorisations.values()
    assert envoyee.aspsp == BANQUE_D_EXEMPLE


async def test_changer_de_banque_part_vers_la_banque_choisie(monde: Monde, banque: Banque) -> None:
    await avec_un_budget(monde.sam)
    ancienne = connexion(monde, monde.sam)
    autre_banque = {"name": "Caisse d'exemple 02", "country": "FR"}
    corps = {
        "id": str(uuid4()), "purpose": "change_bank", "account_use": "joint",
        "aspsp": autre_banque, "supersedes": str(ancienne),
    }  # fmt: skip
    reponse = await monde.sam.ecrit("POST", ACCORDS, corps)
    assert reponse.status_code == 201, reponse.text
    (envoyee,) = banque.faux.etat.autorisations.values()
    assert envoyee.aspsp == autre_banque
    assert [(ligne[3], ligne[4]) for ligne in demandes(monde)] == [("change_bank", "Caisse d'exemple 02")]


async def test_seul_le_donneur_renouvelle_et_seul_l_autre_reprend_le_joint(
    monde: Monde, banque: Banque
) -> None:
    await avec_un_budget(monde.sam, monde.lea)
    joint, perso = connexion(monde, monde.sam), connexion(monde, monde.sam, "personal")

    def corps(intention: str, ancienne: UUID, usage: str = "joint") -> dict[str, Any]:
        return {"id": str(uuid4()), "purpose": intention, "account_use": usage, "supersedes": str(ancienne)}

    refus = {
        "renouvelle le joint de l'autre": (monde.lea, corps("renew", joint), 403, "acces_d_un_autre"),
        "change la banque du joint de l'autre": (
            monde.lea,
            corps("change_bank", joint) | {"aspsp": BANQUE_D_EXEMPLE},
            403,
            "acces_d_un_autre",
        ),
        "reprend son propre joint": (monde.sam, corps("take_over", joint), 422, "reprise_de_soi"),
        "reprend un perso": (monde.lea, corps("take_over", perso, "personal"), 422, "reprise_impossible"),
    }
    for cas, (acteur, demande, statut, code) in refus.items():
        reponse = await acteur.ecrit("POST", ACCORDS, demande)
        assert (reponse.status_code, reponse.json()["code"]) == (statut, code), cas
    reprise = await monde.lea.ecrit("POST", ACCORDS, corps("take_over", joint))
    assert reprise.status_code == 201, reprise.text
    assert [(ligne[1], ligne[3]) for ligne in demandes(monde)] == [(monde.lea.id, "take_over")]


@pytest.mark.parametrize(
    "intention", [{"purpose": "take_over"}, {"purpose": "change_bank", "aspsp": BANQUE_D_EXEMPLE}]
)
async def test_le_consentement_d_un_autre_foyer_est_introuvable_sans_appel_a_la_banque(
    monde: Monde, banque: Banque, intention: dict[str, Any]
) -> None:
    await avec_un_budget(monde.sam, monde.eve)
    chez_sam = connexion(monde, monde.sam)
    corps = {"id": str(uuid4()), "account_use": "joint", "supersedes": str(chez_sam)} | intention
    reponse = await monde.eve.ecrit("POST", ACCORDS, corps)
    assert (reponse.status_code, reponse.json()["code"]) == (404, "connexion_introuvable")
    assert banque.faux.etat.autorisations == {}


async def test_un_depart_refuse_ne_laisse_aucune_demande(monde: Monde, banque: Banque) -> None:
    await avec_un_budget(monde.sam, monde.lea)
    connexion(monde, monde.sam)
    refus = {
        "sans foyer": (monde.orpheline, nouvel_accord(), 403, "aucun_foyer"),
        "joint déjà branché": (monde.lea, nouvel_accord(), 409, "connexion_existante"),
        "banque inconnue": (
            monde.sam,
            nouvel_accord("personal", aspsp={"name": "Banque fermée", "country": "FR"}),
            422,
            "banque_inconnue",
        ),
    }
    for cas, (acteur, corps, statut, code) in refus.items():
        reponse = await acteur.ecrit("POST", ACCORDS, corps)
        assert (reponse.status_code, reponse.json()["code"]) == (statut, code), cas
    assert demandes(monde) == []


async def test_un_corps_incoherent_est_refuse(monde: Monde, banque: Banque) -> None:
    await avec_un_budget(monde.sam)
    incoherents = (
        {"id": str(uuid4()), "purpose": "new", "account_use": "joint"},
        nouvel_accord(supersedes=str(uuid4())),
        {"id": str(uuid4()), "purpose": "renew", "account_use": "joint", "aspsp": BANQUE_D_EXEMPLE},
        {"id": str(uuid4()), "purpose": "change_bank", "account_use": "joint", "aspsp": BANQUE_D_EXEMPLE},
        {"id": str(uuid4()), "purpose": "change_bank", "account_use": "joint", "supersedes": str(uuid4())},
        nouvel_accord(aspsp={"name": "Banque d'exemple", "country": "DE"}),
        nouvel_accord(aspsp={"name": "", "country": "FR"}),
    )
    for corps in incoherents:
        assert (await monde.sam.ecrit("POST", ACCORDS, corps)).status_code == 422, corps
    assert banque.faux.etat.autorisations == {}


class BanqueQuiRedirigeEnClair:
    """La vraie banque du faux, sauf l'adresse de départ, en `http` : la route ne doit jamais la suivre."""

    def __init__(self, banque: Banque) -> None:
        self._banque = banque.client

    async def banques(self, country: str) -> tuple[BanqueDeLaListe, ...]:
        return await self._banque.banques(country)

    async def demarre(self, *arguments: Any, **options: Any) -> Demarrage:
        depart = await self._banque.demarre(*arguments, **options)
        return replace(depart, url=depart.url.replace("https://", "http://"))


async def test_une_adresse_de_depart_en_clair_rend_503_et_rien_n_est_ecrit(
    monde: Monde, banque: Banque
) -> None:
    await avec_un_budget(monde.sam)
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    dispositif = application.state.banque_configuree
    application.state.banque_configuree = replace(dispositif, banque=BanqueQuiRedirigeEnClair(banque))
    reponse = await monde.sam.ecrit("POST", ACCORDS, nouvel_accord())
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_indisponible")
    assert demandes(monde) == []


async def test_une_panne_au_depart_rend_503_et_rien_n_est_ecrit(monde: Monde, banque: Banque) -> None:
    await avec_un_budget(monde.sam)
    assert (await monde.sam.lit(BANQUES)).status_code == 200
    await appuie(banque, "/_test/panne")
    reponse = await monde.sam.ecrit("POST", ACCORDS, nouvel_accord())
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_indisponible")
    assert demandes(monde) == []


class BanqueLente:
    """La vraie banque du faux, qui fait attendre la liste ou le départ au-delà du délai de la route."""

    def __init__(self, banque: Banque, *, liste: float = 0, depart: float = 0) -> None:
        self._banque = banque.client
        self._attentes = {"liste": liste, "depart": depart}

    async def banques(self, country: str) -> tuple[BanqueDeLaListe, ...]:
        await asyncio.sleep(self._attentes["liste"])
        return await self._banque.banques(country)

    async def demarre(self, *arguments: Any, **options: Any) -> Demarrage:
        await asyncio.sleep(self._attentes["depart"])
        return await self._banque.demarre(*arguments, **options)


@pytest.mark.parametrize("attente", ["liste", "depart"])
async def test_une_banque_trop_lente_rend_503_avant_que_la_transaction_ne_s_endorme(
    monde: Monde, banque: Banque, monkeypatch: pytest.MonkeyPatch, attente: str
) -> None:
    """La transaction de la personne attend la banque : au-delà de 15 s inactive, la base la couperait."""
    await avec_un_budget(monde.sam)
    monkeypatch.setattr("popote_api.api.budget_banque.DELAI_DE_LA_BANQUE_S", 0.2)
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    dispositif = application.state.banque_configuree
    application.state.banque_configuree = replace(dispositif, banque=BanqueLente(banque, **{attente: 1}))
    reponse = await monde.sam.ecrit("POST", ACCORDS, nouvel_accord())
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_indisponible")
    assert demandes(monde) == []
    if attente == "liste":
        liste = await monde.sam.lit(BANQUES)
        assert (liste.status_code, liste.json()["code"]) == (503, "banque_indisponible")


async def test_sans_origine_du_front_le_depart_dit_la_banque_pas_configuree(
    monde: Monde, banque: Banque
) -> None:
    await avec_un_budget(monde.sam)
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    application.state.settings = application.state.settings.model_copy(update={"public_base_url": None})
    reponse = await monde.sam.ecrit("POST", ACCORDS, nouvel_accord())
    assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_non_configuree")
    assert banque.faux.etat.autorisations == {}


async def test_le_secret_du_depart_n_est_jamais_journalise(
    monde: Monde, banque: Banque, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await avec_un_budget(monde.sam)
    assert (await monde.sam.ecrit("POST", ACCORDS, nouvel_accord())).status_code == 201
    (envoyee,) = banque.faux.etat.autorisations.values()
    assert envoyee.state.split(".")[1] not in caplog.text
