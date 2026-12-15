# ruff: noqa: F811
"""Choisir les comptes et débrancher, de bout en bout : routes, base et faux Enable Banking (B5, D29, D44).

Un consentement naît du retour de la banque (`choosing_account`, comptes proposés) ; son donneur coche ses
comptes (`PUT …/accounts`), la route retrouve leur `uid` dans la session de la banque et les range chiffrés ;
il le débranche (`DELETE`). L'autre membre du foyer lit la liste sans rien pouvoir y écrire.
"""

import logging
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _banque_http import (  # noqa: F401
    CLE_DE_DEDOUBLONNAGE,
    Banque,
    Espion,
    accorde,
    appuie,
    banque,
    branche_deja,
    cle,
    comptes_de,
    connexions_de,
    espion,
    part,
    revient,
    sessions_a_fermer,
)
from _budget_http import Acteur, Monde, monde  # noqa: F401

from popote_api.domain.banque.proposition import identite

pytestmark = pytest.mark.integration

CONNEXIONS = "/api/v1/budget/bank-connections"
JOINT, PERSONNEL = "0189", "0912"  # les quatre derniers caractères des comptes du faux


async def propose(monde: Monde, banque: Banque, acteur: Acteur, usage: str = "joint", **plus: Any) -> UUID:
    """Départ, accord à la banque, retour sans cookie : la connexion candidate de l'acteur."""
    reponse = await revient(monde, await accorde(banque, await part(monde, acteur, usage, **plus)))
    assert (reponse.json()["outcome"], reponse.json()["account_use"]) == ("received", usage), reponse.text
    [candidate] = [
        ligne[0] for ligne in connexions_de(monde, acteur) if ligne[1:3] == ("choosing_account", usage)
    ]
    return UUID(str(candidate))


async def liste(acteur: Acteur) -> list[dict[str, Any]]:
    reponse = await acteur.lit(CONNEXIONS)
    assert reponse.status_code == 200, reponse.text
    assert reponse.json()["next_cursor"] is None
    items: list[dict[str, Any]] = reponse.json()["items"]
    return items


async def la_connexion(acteur: Acteur, connexion_id: UUID) -> dict[str, Any]:
    return next(c for c in await liste(acteur) if c["id"] == str(connexion_id))


async def comptes_proposes(acteur: Acteur, connexion_id: UUID, *derniers: str) -> list[str]:
    comptes = (await la_connexion(acteur, connexion_id))["accounts"]
    return [next(c["id"] for c in comptes if c["last4"] == quatre) for quatre in derniers]


def si_match(version: int) -> dict[str, str]:
    return {"If-Match": f'"v{version}"'}


async def choisit(
    acteur: Acteur, connexion_id: UUID, comptes: list[str], confirmation: str, version: int = 1
) -> httpx.Response:
    return await acteur.ecrit(
        "PUT",
        f"{CONNEXIONS}/{connexion_id}/accounts",
        {"account_ids": comptes, "confirmation": confirmation},
        **si_match(version),
    )


async def debranche(acteur: Acteur, connexion_id: UUID, version: int) -> httpx.Response:
    return await acteur.ecrit("DELETE", f"{CONNEXIONS}/{connexion_id}", **si_match(version))


async def branche(monde: Monde, banque: Banque, acteur: Acteur, usage: str = "joint", **plus: Any) -> UUID:
    """Un consentement lu : le joint de l'acteur, ou son perso (le compte personnel du faux)."""
    connexion_id = await propose(monde, banque, acteur, usage, **plus)
    quatre, confirmation = (JOINT, "confirm_joint") if usage == "joint" else (PERSONNEL, "confirm_personal")
    comptes = await comptes_proposes(acteur, connexion_id, quatre)
    reponse = await choisit(acteur, connexion_id, comptes, confirmation)
    assert reponse.status_code == 200, reponse.text
    return connexion_id


def uids_ranges(monde: Monde, banque: Banque, connexion_id: UUID) -> dict[str, str]:
    """L'`uid` de chaque compte choisi, déchiffré avec le contexte de son propre identifiant."""
    lignes = monde.fabrique.admin.execute(
        "select id, last4, uid_enc from public.budget_bank_account where connection_id = %s and chosen",
        (connexion_id,),
    ).fetchall()
    return {
        last4: banque.coffre.dechiffre(bytes(chiffre), f"budget_bank_account|uid|{compte}".encode()).decode()
        for compte, last4, chiffre in lignes
    }


def uids_du_faux(banque: Banque) -> dict[str, str]:
    """Les `uid` de l'unique session du faux, par compte."""
    [session] = banque.faux.etat.sessions.values()
    return {JOINT if c.nom == "joint" else PERSONNEL: str(c.uid) for c in session.comptes}


def secrets_du_faux(banque: Banque) -> list[str]:
    """Ce qui ne sort jamais : chaque session du faux et chaque `uid` de ses comptes."""
    sessions = banque.faux.etat.sessions.values()
    return [*(s.session_id for s in sessions), *(str(c.uid) for s in sessions for c in s.comptes)]


def rien_n_est_choisi(monde: Monde, connexion_id: UUID) -> bool:
    etat = monde.fabrique.admin.execute(
        "select state, version from public.budget_bank_connection where id = %s", (connexion_id,)
    ).fetchone()
    choisis = monde.fabrique.admin.execute(
        "select count(*) from public.budget_bank_account where connection_id = %s"
        " and (chosen or uid_enc is not null)",
        (connexion_id,),
    ).fetchone()
    return etat == ("choosing_account", 1) and choisis == (0,)


def refus(reponse: httpx.Response, statut: int, code: str) -> bool:
    return (reponse.status_code, reponse.json()["code"]) == (statut, code)


# ── Le chemin nominal ───────────────────────────────────────────────────────────────────────────────────


async def test_le_joint_propose_puis_choisi_passe_en_lecture(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    reponse = await monde.sam.lit(CONNEXIONS)
    assert reponse.headers["Cache-Control"] == "no-store"
    [proposee] = reponse.json()["items"]
    prenom = proposee["owner"]["first_name"]
    assert prenom.startswith("personne-")
    assert {cle: valeur for cle, valeur in proposee.items() if cle not in {"accounts", "valid_until"}} == {
        "id": str(connexion_id),
        "account_use": "joint",
        "owner": {"first_name": prenom, "is_me": True},
        "can_manage": True,
        "state": "choosing_account",
        "read_state": None,
        "version": 1,
    }
    # Aucun compte n'est coché d'avance.
    assert sorted((c["last4"], c["kind"], c["chosen"]) for c in proposee["accounts"]) == [
        (JOINT, "CACC", False),
        (PERSONNEL, "CACC", False),
    ]

    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    reponse = await choisit(monde.sam, connexion_id, [compte], "confirm_joint")
    assert reponse.status_code == 200, reponse.text
    assert reponse.headers["ETag"] == '"v2"'
    assert reponse.headers["Cache-Control"] == "no-store"
    choisie = reponse.json()
    assert (choisie["state"], choisie["version"], choisie["can_manage"]) == ("reading", 2, True)
    assert choisie["accounts"] == [{"id": compte, "last4": JOINT, "kind": "CACC", "chosen": True}]
    assert await liste(monde.sam) == [choisie]
    assert uids_ranges(monde, banque, connexion_id) == {JOINT: uids_du_faux(banque)[JOINT]}
    assert espion.appels.count("session") == 1


async def test_un_perso_a_deux_comptes_un_consentement_une_session_deux_uid(
    monde: Monde, banque: Banque
) -> None:
    connexion_id = await propose(monde, banque, monde.sam, "personal")
    comptes = await comptes_proposes(monde.sam, connexion_id, JOINT, PERSONNEL)
    reponse = await choisit(monde.sam, connexion_id, comptes, "confirm_personal")
    assert reponse.status_code == 200, reponse.text
    assert sorted(c["last4"] for c in reponse.json()["accounts"]) == [JOINT, PERSONNEL]
    assert [(ligne[1], ligne[2]) for ligne in connexions_de(monde, monde.sam)] == [("reading", "personal")]
    secrets = monde.fabrique.admin.execute(
        "select count(*) from public.budget_bank_secret where connection_id = %s", (connexion_id,)
    ).fetchone()
    assert secrets == (1,)
    assert uids_ranges(monde, banque, connexion_id) == uids_du_faux(banque)
    assert {ligne[4] for ligne in comptes_de(monde, connexion_id)} == {monde.sam.id}


# ── Les règles du choix ─────────────────────────────────────────────────────────────────────────────────


async def test_le_joint_exige_confirm_joint_et_un_seul_compte(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    comptes = await comptes_proposes(monde.sam, connexion_id, JOINT, PERSONNEL)
    mauvaise = await choisit(monde.sam, connexion_id, comptes[:1], "confirm_personal")
    assert refus(mauvaise, 422, "confirmation_requise")
    assert mauvaise.json()["expected"] == "confirm_joint"
    assert refus(await choisit(monde.sam, connexion_id, comptes, "confirm_joint"), 422, "un_seul_compte")
    assert rien_n_est_choisi(monde, connexion_id)
    # Un refus annoncé se juge sans lire la session chez la banque.
    assert "session" not in espion.appels


async def test_un_perso_exige_confirm_personal(monde: Monde, banque: Banque, espion: Espion) -> None:
    connexion_id = await propose(monde, banque, monde.sam, "personal")
    comptes = await comptes_proposes(monde.sam, connexion_id, PERSONNEL)
    mauvaise = await choisit(monde.sam, connexion_id, comptes, "confirm_joint")
    assert refus(mauvaise, 422, "confirmation_requise")
    assert mauvaise.json()["expected"] == "confirm_personal"
    assert rien_n_est_choisi(monde, connexion_id)
    assert "session" not in espion.appels


async def test_un_corps_mal_forme_rend_422_sans_toucher_la_banque(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    connexion_id = await propose(monde, banque, monde.sam, "personal")
    [compte] = await comptes_proposes(monde.sam, connexion_id, PERSONNEL)
    for corps in (
        {"account_ids": [], "confirmation": "confirm_personal"},
        {"account_ids": [compte, compte], "confirmation": "confirm_personal"},
        {"account_ids": [compte], "confirmation": "oui"},
        {"account_ids": [compte], "confirmation": "confirm_personal", "uid": "x"},
    ):
        reponse = await monde.sam.ecrit("PUT", f"{CONNEXIONS}/{connexion_id}/accounts", corps, **si_match(1))
        assert reponse.status_code == 422, corps
    assert "session" not in espion.appels
    assert rien_n_est_choisi(monde, connexion_id)


async def test_un_compte_d_une_autre_connexion_est_inconnu(monde: Monde, banque: Banque) -> None:
    connexion_id = await propose(monde, banque, monde.sam, "personal")
    reponse = await choisit(monde.sam, connexion_id, [str(uuid4())], "confirm_personal")
    assert refus(reponse, 422, "compte_inconnu")
    assert rien_n_est_choisi(monde, connexion_id)


async def test_le_joint_branche_est_absent_du_passage_perso_et_une_identite_branchee_est_refusee(
    monde: Monde, banque: Banque
) -> None:
    branche_deja(monde, monde.sam, "empreinte-joint")
    connexion_id = await propose(monde, banque, monde.sam, "personal")
    assert [c["last4"] for c in (await la_connexion(monde.sam, connexion_id))["accounts"]] == [PERSONNEL]
    # Entre le retour et le choix, Léa branche le même compte en perso : le choix de Sam est refusé.
    [compte] = await comptes_proposes(monde.sam, connexion_id, PERSONNEL)
    branche_deja(monde, monde.lea, "empreinte-personnel", usage="personal")
    reponse = await choisit(monde.sam, connexion_id, [compte], "confirm_personal")
    assert refus(reponse, 409, "compte_deja_branche")
    assert rien_n_est_choisi(monde, connexion_id)


# ── Les versions et le rejeu ────────────────────────────────────────────────────────────────────────────


async def test_if_match_absent_428_mal_forme_400_perime_412(monde: Monde, banque: Banque) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    chemin = f"{CONNEXIONS}/{connexion_id}/accounts"
    corps = {"account_ids": [compte], "confirmation": "confirm_joint"}
    assert refus(await monde.sam.ecrit("PUT", chemin, corps), 428, "precondition_requise")
    mal_forme = await monde.sam.ecrit("PUT", chemin, corps, **{"If-Match": "v1"})
    assert refus(mal_forme, 400, "requete_mal_formee")
    autre_etiquette = await monde.sam.ecrit("PUT", chemin, corps, **{"If-Match": '"abc"'})
    assert refus(autre_etiquette, 412, "precondition_echouee")
    assert autre_etiquette.headers["ETag"] == '"v1"'
    perime = await choisit(monde.sam, connexion_id, [compte], "confirm_joint", version=7)
    assert refus(perime, 412, "precondition_echouee")
    assert perime.headers["ETag"] == '"v1"'
    assert perime.json()["current"] == await la_connexion(monde.sam, connexion_id)
    assert refus(await monde.sam.ecrit("DELETE", f"{CONNEXIONS}/{connexion_id}"), 428, "precondition_requise")
    assert refus(await debranche(monde.sam, connexion_id, 7), 412, "precondition_echouee")
    assert rien_n_est_choisi(monde, connexion_id)


async def test_le_meme_choix_rejoue_rend_le_meme_resultat_sans_banque(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    premier = await choisit(monde.sam, connexion_id, [compte], "confirm_joint")
    second = await choisit(monde.sam, connexion_id, [compte], "confirm_joint")
    assert (second.status_code, second.json(), second.headers["ETag"]) == (200, premier.json(), '"v2"')
    assert espion.appels.count("session") == 1
    # Une autre version que celle du choix n'est pas un rejeu.
    assert refus(
        await choisit(monde.sam, connexion_id, [compte], "confirm_joint", 2), 404, "connexion_introuvable"
    )


# ── Renouveler, reprendre ───────────────────────────────────────────────────────────────────────────────


async def test_renouveler_rattache_le_compte_par_son_identite(monde: Monde, banque: Banque) -> None:
    ancienne = await branche(monde, banque, monde.sam)
    [compte] = (await la_connexion(monde.sam, ancienne))["accounts"]
    nouvelle = await propose(monde, banque, monde.sam, purpose="renew", aspsp=None, supersedes=str(ancienne))
    proposes = await comptes_proposes(monde.sam, nouvelle, JOINT)
    reponse = await choisit(monde.sam, nouvelle, proposes, "confirm_joint")
    assert reponse.status_code == 200, reponse.text
    # Le compte garde son identifiant (ses opérations le suivent) ; l'ancien accès est révoqué et fermé.
    assert reponse.json()["accounts"] == [compte]
    assert [c["id"] for c in await liste(monde.sam)] == [str(nouvelle)]
    assert dict((ligne[0], ligne[1]) for ligne in connexions_de(monde, monde.sam))[ancienne] == "revoked"
    assert len(sessions_a_fermer(monde, banque)) == 1


def arrete_a_la_banque(monde: Monde, connexion_id: UUID) -> None:
    """Ce qu'une lecture qui perd l'accès écrit : l'accès échu, sa session effacée."""
    admin = monde.fabrique.admin
    admin.execute(
        "update public.budget_bank_connection set state = 'expired', version = version + 1 where id = %s",
        (connexion_id,),
    )
    admin.execute("delete from public.budget_bank_secret where connection_id = %s", (connexion_id,))


async def test_un_acces_echu_reste_liste_jusqu_a_ce_que_son_remplacant_prenne_ses_comptes(
    monde: Monde, banque: Banque
) -> None:
    ancienne = await branche(monde, banque, monde.sam)
    arrete_a_la_banque(monde, ancienne)
    # Échu et pas remplacé : il reste listé, c'est là qu'on le renouvelle.
    assert [(c["id"], c["state"]) for c in await liste(monde.sam)] == [(str(ancienne), "expired")]
    nouvelle = await propose(monde, banque, monde.sam, purpose="renew", aspsp=None, supersedes=str(ancienne))
    # Remplacé, mais son compte pas encore repris : il reste listé.
    assert {c["id"] for c in await liste(monde.sam)} == {str(ancienne), str(nouvelle)}
    proposes = await comptes_proposes(monde.sam, nouvelle, JOINT)
    assert (await choisit(monde.sam, nouvelle, proposes, "confirm_joint")).status_code == 200

    # Échu, remplacé et vide : ni Sam ni Léa ne le voient plus ; la ligne reste.
    for acteur in (monde.sam, monde.lea):
        assert [c["id"] for c in await liste(acteur)] == [str(nouvelle)]
    assert dict((ligne[0], ligne[1]) for ligne in connexions_de(monde, monde.sam))[ancienne] == "expired"


async def test_l_ancien_acces_debranche_pendant_le_choix_rend_409_puis_le_choix_aboutit(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    ancienne = await branche(monde, banque, monde.sam, "personal")
    nouvelle = await propose(
        monde, banque, monde.sam, "personal", purpose="renew", aspsp=None, supersedes=str(ancienne)
    )
    proposes = await comptes_proposes(monde.sam, nouvelle, PERSONNEL)

    async def debranche_dans_un_autre_onglet() -> None:
        assert (await debranche(monde.sam, ancienne, 2)).status_code == 204

    # L'`uid` est chiffré pour le compte de l'ancien accès, qui disparaît pendant l'appel à la banque.
    espion.pendant_la_session = debranche_dans_un_autre_onglet
    reponse = await choisit(monde.sam, nouvelle, proposes, "confirm_personal")
    assert refus(reponse, 409, "comptes_changes")
    assert rien_n_est_choisi(monde, nouvelle)

    reponse = await choisit(monde.sam, nouvelle, proposes, "confirm_personal")
    assert reponse.status_code == 200, reponse.text
    assert [c["id"] for c in reponse.json()["accounts"]] == proposes
    # Chiffré pour le compte qui le porte : l'`uid` rangé se déchiffre.
    assert list(uids_ranges(monde, banque, nouvelle)) == [PERSONNEL]


async def test_l_autre_membre_reprend_le_joint(monde: Monde, banque: Banque) -> None:
    ancienne = await branche(monde, banque, monde.sam)
    [compte] = (await la_connexion(monde.sam, ancienne))["accounts"]
    reprise = await propose(
        monde, banque, monde.lea, purpose="take_over", aspsp=None, supersedes=str(ancienne)
    )
    proposes = await comptes_proposes(monde.lea, reprise, JOINT)
    reponse = await choisit(monde.lea, reprise, proposes, "confirm_joint")
    assert reponse.status_code == 200, reponse.text
    assert reponse.json()["accounts"] == [compte]
    [vue_de_sam] = await liste(monde.sam)
    assert (vue_de_sam["id"], vue_de_sam["can_manage"], vue_de_sam["owner"]["is_me"]) == (
        str(reprise),
        False,
        False,
    )


# ── Qui voit, qui écrit ─────────────────────────────────────────────────────────────────────────────────


async def test_l_autre_membre_lit_la_liste_sans_rien_y_ecrire(monde: Monde, banque: Banque) -> None:
    joint = await propose(monde, banque, monde.sam)
    perso = await branche(monde, banque, monde.sam, "personal")
    reponse = await monde.lea.lit(CONNEXIONS)
    [vu_joint, vu_perso] = reponse.json()["items"]
    assert (vu_joint["id"], vu_perso["id"]) == (str(joint), str(perso))
    for vue in (vu_joint, vu_perso):
        assert (vue["can_manage"], vue["owner"]["is_me"]) == (False, False)
        assert vue["owner"]["first_name"].startswith("personne-")
    # La candidate de Sam : ses comptes proposés ne se montrent qu'à lui.
    assert vu_joint["accounts"] == []
    assert [c["last4"] for c in vu_perso["accounts"]] == [PERSONNEL]
    for secret in secrets_du_faux(banque):
        assert secret not in reponse.text
    for empreinte in ("empreinte-joint", "empreinte-personnel"):
        assert identite(CLE_DE_DEDOUBLONNAGE, empreinte) not in reponse.text

    [compte] = await comptes_proposes(monde.sam, joint, JOINT)
    for ecriture in (
        await choisit(monde.lea, joint, [compte], "confirm_joint"),
        await debranche(monde.lea, joint, 1),
        await debranche(monde.lea, perso, 2),
    ):
        assert refus(ecriture, 403, "compte_d_un_autre")
    assert rien_n_est_choisi(monde, joint)
    assert connexions_de(monde, monde.sam) and all(
        ligne[1] != "revoked" for ligne in connexions_de(monde, monde.sam)
    )


async def test_un_autre_foyer_ne_voit_ni_ne_touche_rien(monde: Monde, banque: Banque) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    assert await liste(monde.eve) == []
    assert await liste(monde.orpheline) == []
    for acteur in (monde.eve, monde.orpheline):
        assert refus(
            await choisit(acteur, connexion_id, [compte], "confirm_joint"), 404, "connexion_introuvable"
        )
        assert refus(await debranche(acteur, connexion_id, 1), 404, "connexion_introuvable")
    assert refus(await debranche(monde.sam, uuid4(), 1), 404, "connexion_introuvable")
    assert rien_n_est_choisi(monde, connexion_id)


async def test_apres_un_changement_de_foyer_la_candidate_est_introuvable(
    monde: Monde, banque: Banque, espion: Espion
) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    monde.fabrique.admin.execute(
        "update public.user_profile set household_id = %s, created_at = now() where id = %s",
        (monde.fabrique.foyer(), monde.sam.id),
    )
    assert refus(
        await choisit(monde.sam, connexion_id, [compte], "confirm_joint"), 404, "connexion_introuvable"
    )
    assert refus(await debranche(monde.sam, connexion_id, 1), 404, "connexion_introuvable")
    assert await liste(monde.sam) == []
    assert "session" not in espion.appels
    assert rien_n_est_choisi(monde, connexion_id)


# ── La banque pendant le choix ──────────────────────────────────────────────────────────────────────────


async def test_la_banque_en_panne_rend_503_et_rien_n_est_ecrit(monde: Monde, banque: Banque) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    await appuie(banque, "/_test/panne")
    assert refus(
        await choisit(monde.sam, connexion_id, [compte], "confirm_joint"), 503, "banque_indisponible"
    )
    assert rien_n_est_choisi(monde, connexion_id)


async def test_un_acces_arrete_a_la_banque_rend_409_et_rien_n_est_ecrit(monde: Monde, banque: Banque) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    await appuie(banque, "/_test/expire-la-session")
    assert refus(await choisit(monde.sam, connexion_id, [compte], "confirm_joint"), 409, "acces_arrete")
    assert rien_n_est_choisi(monde, connexion_id)


async def test_un_compte_que_la_banque_n_ouvre_plus_rend_409(monde: Monde, banque: Banque) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    [session] = banque.faux.etat.sessions.values()
    session.comptes = [c for c in session.comptes if c.nom != "joint"]
    assert refus(await choisit(monde.sam, connexion_id, [compte], "confirm_joint"), 409, "compte_absent")
    assert rien_n_est_choisi(monde, connexion_id)


async def test_sans_coffre_le_choix_dit_la_banque_pas_configuree(monde: Monde, banque: Banque) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    [compte] = await comptes_proposes(monde.sam, connexion_id, JOINT)
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    application.state.banque_configuree = replace(application.state.banque_configuree, coffre=None)
    assert refus(
        await choisit(monde.sam, connexion_id, [compte], "confirm_joint"), 503, "banque_non_configuree"
    )
    assert rien_n_est_choisi(monde, connexion_id)


# ── Débrancher ──────────────────────────────────────────────────────────────────────────────────────────


def operation(monde: Monde, foyer: UUID, compte: UUID, etat: str, proprietaire: UUID | None = None) -> UUID:
    identifiant = uuid4()
    monde.fabrique.admin.execute(
        "insert into public.budget_operation (id, household_id, account_id, scope, owner_person_id, op_date,"
        " amount_cents, label, dedupe_key, state) values (%s, %s, %s, %s, %s, current_date, -1250,"
        " 'CARTE CAFE', %s, %s)",
        (
            identifiant,
            foyer,
            compte,
            "household" if proprietaire is None else "personal",
            proprietaire,
            uuid4().bytes * 2,
            etat,
        ),
    )
    return identifiant


def operations_de(monde: Monde, foyer: UUID) -> list[tuple[Any, ...]]:
    return monde.fabrique.admin.execute(
        "select id, account_id from public.budget_operation where household_id = %s", (foyer,)
    ).fetchall()


def foyer_de(monde: Monde, acteur: Acteur) -> UUID:
    ligne = monde.fabrique.admin.execute(
        "select household_id from public.user_profile where id = %s", (acteur.id,)
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


async def test_debrancher_le_joint_garde_les_validees_et_efface_le_brut(monde: Monde, banque: Banque) -> None:
    connexion_id = await branche(monde, banque, monde.sam)
    [compte] = (await la_connexion(monde.sam, connexion_id))["accounts"]
    foyer = foyer_de(monde, monde.sam)
    validee = operation(monde, foyer, compte["id"], "validated")
    for etat in ("history", "proposed", "to_tell"):
        operation(monde, foyer, compte["id"], etat)
    monde.fabrique.admin.execute(
        "insert into public.budget_balance (account_id, balance_cents, balance_kind, read_at)"
        " values (%s, 12000, 'CLBD', now())",
        (compte["id"],),
    )

    reponse = await debranche(monde.sam, connexion_id, 2)
    assert reponse.status_code == 204, reponse.text
    assert operations_de(monde, foyer) == [(validee, None)]
    assert comptes_de(monde, connexion_id) == []
    soldes = monde.fabrique.admin.execute(
        "select count(*) from public.budget_balance where account_id = %s", (compte["id"],)
    ).fetchone()
    assert soldes == (0,)
    assert len(sessions_a_fermer(monde, banque)) == 1
    assert await liste(monde.sam) == []
    # Rejouer un débranchement fini : `204`, rien de plus.
    assert (await debranche(monde.sam, connexion_id, 2)).status_code == 204
    assert len(sessions_a_fermer(monde, banque)) == 1


async def test_debrancher_un_perso_efface_toutes_ses_operations(monde: Monde, banque: Banque) -> None:
    joint = branche_deja(monde, monde.lea, "empreinte-autre")
    [compte_joint] = (await la_connexion(monde.lea, joint))["accounts"]
    perso = await branche(monde, banque, monde.sam, "personal")
    [compte] = (await la_connexion(monde.sam, perso))["accounts"]
    foyer = foyer_de(monde, monde.sam)
    sur_le_joint = operation(monde, foyer, compte_joint["id"], "validated")
    for etat in ("history", "proposed", "validated"):
        operation(monde, foyer, compte["id"], etat, proprietaire=monde.sam.id)

    assert (await debranche(monde.sam, perso, 2)).status_code == 204
    assert operations_de(monde, foyer) == [(sur_le_joint, UUID(compte_joint["id"]))]
    assert comptes_de(monde, perso) == []
    assert [c["id"] for c in await liste(monde.sam)] == [str(joint)]


async def test_debrancher_une_candidate_l_abandonne(monde: Monde, banque: Banque) -> None:
    connexion_id = await propose(monde, banque, monde.sam)
    assert (await debranche(monde.sam, connexion_id, 1)).status_code == 204
    assert comptes_de(monde, connexion_id) == []
    assert await liste(monde.sam) == []
    assert len(sessions_a_fermer(monde, banque)) == 1


# ── Le journal ──────────────────────────────────────────────────────────────────────────────────────────


async def test_ni_uid_ni_session_au_journal(
    monde: Monde, banque: Banque, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connexion_id = await branche(monde, banque, monde.sam, "personal")
    await debranche(monde.sam, connexion_id, 2)
    for secret in secrets_du_faux(banque):
        assert secret not in caplog.text
