# ruff: noqa: F811
"""« Actualiser » de bout en bout : la route, la base et un faux Enable Banking qui suit le contrat."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from _banque_http import RETOUR, Banque, banque, cle  # noqa: F401
from _budget_http import Acteur, Monde, monde  # noqa: F401

from popote_api.infra.banque_fabrique import DispositifBancaire

pytestmark = pytest.mark.integration

LECTURES = "/api/v1/budget/bank-readings"
SANS_EN_TETES = {"User-Agent": ""}


@dataclass
class Branchement:
    connexion: UUID
    comptes: list[UUID]


async def branche(monde: Monde, banque: Banque, acteur: Acteur, *, usage: str = "joint") -> Branchement:
    """Un accord chez le faux, puis ses lignes en base comme K4 les écrira : session et `uid` chiffrés."""
    banques = await banque.client.banques("FR")
    depart = await banque.client.demarre(
        banques[0], datetime.now(UTC) + timedelta(days=90), RETOUR, "etat-1", avec_soldes=True
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=banque.faux.app), base_url="http://faux"
    ) as brut:
        jeton = banque.client._signataire.jeton()
        code = (
            await brut.post(
                f"/_test/accord/{depart.authorization_id}", headers={"Authorization": f"Bearer {jeton}"}
            )
        ).json()["code"]
    session = await banque.client.echange(code)
    admin = monde.fabrique.admin
    foyer = admin.execute(
        "select household_id from public.user_profile where id = %s", (acteur.id,)
    ).fetchone()
    assert foyer is not None
    connexion = uuid4()
    admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state, required_psu_headers, valid_until)"
        " values (%s, %s, %s, %s, %s, 'FR', 'reading', %s, now() + interval '90 days')",
        (connexion, foyer[0], acteur.id, usage, banques[0].name, ["PSU-IP-ADDRESS", "PSU-USER-AGENT"]),
    )
    admin.execute(
        "insert into public.budget_bank_secret (connection_id, key_id, session_enc) values (%s, 1, %s)",
        (
            connexion,
            banque.coffre.chiffre(
                session.session_id.encode(), f"budget_bank_secret|session|{connexion}".encode()
            ),
        ),
    )
    lu = session.comptes[0] if usage == "joint" else session.comptes[1]
    compte = uuid4()
    admin.execute(
        "insert into public.budget_bank_account (id, connection_id, account_use, owner_person_id, ordinal,"
        " last4, identity_hmac, kind, chosen, uid_enc, uid_key_id) values (%s, %s, %s, %s, 0, %s, %s, 'CACC',"
        " true, %s, 1)",
        (
            compte,
            connexion,
            usage,
            acteur.id if usage == "personal" else None,
            lu.last4,
            bytes.fromhex("ab" * 32),
            banque.coffre.chiffre(str(lu.uid).encode(), f"budget_bank_account|uid|{compte}".encode()),
        ),
    )
    return Branchement(connexion, [compte])


def corps(branchement: Branchement, **plus: object) -> dict[str, object]:
    return {"id": str(uuid4()), "connection_id": str(branchement.connexion)} | plus


def commence_le_suivi(monde: Monde, acteur: Acteur, il_y_a: timedelta) -> None:
    """Le budget posé, suivi depuis `il_y_a` : une opération plus ancienne est de l'historique, invisible."""
    admin = monde.fabrique.admin
    admin.execute(
        "insert into public.budget_plan (household_id)"
        " select household_id from public.user_profile where id = %s",
        (acteur.id,),
    )
    admin.execute(
        "update public.budget_plan set state = 'posed', posed_at = now(), tracking_from = current_date - %s"
        " where household_id = (select household_id from public.user_profile where id = %s)",
        (il_y_a, acteur.id),
    )


def recule_la_derniere_lecture(monde: Monde, branchement: Branchement, minutes: int) -> None:
    monde.fabrique.admin.execute(
        "update public.budget_bank_read set finished_at = finished_at - make_interval(mins => %s),"
        " started_at = started_at - make_interval(mins => %s) where connection_id = %s",
        (minutes, minutes, branchement.connexion),
    )


async def test_une_lecture_du_joint_range_les_operations_et_le_solde(monde: Monde, banque: Banque) -> None:
    commence_le_suivi(monde, monde.sam, timedelta(days=60))
    branchement = await branche(monde, banque, monde.sam)
    reponse = await monde.sam.ecrit("POST", LECTURES, corps(branchement))
    assert reponse.status_code == 201, reponse.text
    lue = reponse.json()
    assert (lue["outcome"], lue["new_operations"], lue["pending"], lue["pages"]) == ("ok", 20, 3, 3)
    assert lue["with_person"] is True
    admin = monde.fabrique.admin
    assert admin.execute(
        "select count(*), count(distinct dedupe_key) from public.budget_operation where account_id = any(%s)",
        (branchement.comptes,),
    ).fetchone() == (20, 20)
    assert admin.execute(
        "select balance_kind from public.budget_balance where account_id = any(%s)", (branchement.comptes,)
    ).fetchall() == [("CLBD",)]
    assert admin.execute(
        "select request_count, fetch_count, pages, with_psu, outcome from public.budget_bank_read"
        " where connection_id = %s",
        (branchement.connexion,),
    ).fetchall() == [(4, 1, 3, True, "ok")]
    assert admin.execute(
        "select state from public.budget_bank_connection where id = %s", (branchement.connexion,)
    ).fetchone() == ("connected",)


async def test_relire_ne_range_rien_de_plus_et_une_opération_neuve_est_seule_rangée(
    monde: Monde,
    banque: Banque,
) -> None:
    commence_le_suivi(monde, monde.sam, timedelta(days=60))
    branchement = await branche(monde, banque, monde.sam)
    assert (await monde.sam.ecrit("POST", LECTURES, corps(branchement))).json()["new_operations"] == 20
    recule_la_derniere_lecture(monde, branchement, 11)
    seconde = await monde.sam.ecrit("POST", LECTURES, corps(branchement))
    assert seconde.status_code == 201 and seconde.json()["new_operations"] == 0
    assert monde.fabrique.admin.execute(
        "select count(*) from public.budget_operation where account_id = any(%s)", (branchement.comptes,)
    ).fetchone() == (20,)


@pytest.mark.parametrize("suivi", [timedelta(days=9), None], ids=["commence", "pas_commence"])
async def test_les_nouvelles_operations_ne_comptent_que_celles_du_suivi(
    monde: Monde, banque: Banque, suivi: timedelta | None
) -> None:
    """L'historique d'avant le suivi n'est jamais montré : « N nouvelles » ne le compte pas."""
    if suivi is not None:
        commence_le_suivi(monde, monde.sam, suivi)
    branchement = await branche(monde, banque, monde.sam)
    lue = (await monde.sam.ecrit("POST", LECTURES, corps(branchement))).json()
    ligne = monde.fabrique.admin.execute(
        "select count(*) from public.budget_operation where account_id = any(%s) and state <> 'history'",
        (branchement.comptes,),
    ).fetchone()
    assert ligne is not None
    visibles = ligne[0]
    assert (visibles == 0) if suivi is None else (0 < visibles < 20)
    assert lue["new_operations"] == visibles
    relue = await monde.sam.lit(f"{LECTURES}/{lue['id']}")
    assert relue.json()["new_operations"] == visibles


async def test_rejouer_le_meme_identifiant_rend_la_meme_lecture(monde: Monde, banque: Banque) -> None:
    branchement = await branche(monde, banque, monde.sam)
    demande = corps(branchement)
    premiere = await monde.sam.ecrit("POST", LECTURES, demande)
    rejouee = await monde.sam.ecrit("POST", LECTURES, demande)
    assert (
        rejouee.status_code == 201 and rejouee.json()["new_operations"] == premiere.json()["new_operations"]
    )
    assert monde.fabrique.admin.execute(
        "select count(*) from public.budget_bank_read where connection_id = %s", (branchement.connexion,)
    ).fetchone() == (1,)
    lue = await monde.sam.lit(f"{LECTURES}/{demande['id']}")
    assert lue.status_code == 200 and lue.json()["outcome"] == "ok"
    assert (await monde.eve.lit(f"{LECTURES}/{demande['id']}")).status_code == 404


async def test_une_deuxieme_lecture_tout_de_suite_attend_la_pause(monde: Monde, banque: Banque) -> None:
    branchement = await branche(monde, banque, monde.sam)
    await monde.sam.ecrit("POST", LECTURES, corps(branchement))
    refusee = await monde.sam.ecrit("POST", LECTURES, corps(branchement))
    assert refusee.status_code == 429 and refusee.json()["code"] == "lecture_en_pause"
    assert 590 <= int(refusee.headers["Retry-After"]) <= 600


async def test_sans_les_en_tetes_de_la_personne_la_lecture_est_bornee_et_compte_au_quota(
    monde: Monde, banque: Banque
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    premiere = (await monde.sam.ecrit("POST", LECTURES, corps(branchement), **SANS_EN_TETES)).json()
    # Une page et un solde : la banque compte deux requêtes, la lecture s'arrête là.
    assert (premiere["with_person"], premiere["outcome"], premiere["pages"]) == (False, "partial", 1)
    recule_la_derniere_lecture(monde, branchement, 11)
    assert (await monde.sam.ecrit("POST", LECTURES, corps(branchement), **SANS_EN_TETES)).status_code == 201
    recule_la_derniere_lecture(monde, branchement, 11)
    plafond = await monde.sam.ecrit("POST", LECTURES, corps(branchement), **SANS_EN_TETES)
    assert plafond.status_code == 429 and plafond.json()["code"] == "lecture_hors_quota"
    avec = await monde.sam.ecrit("POST", LECTURES, corps(branchement))
    assert avec.status_code == 201 and avec.json()["with_person"] is True


async def test_une_banque_qui_exige_un_en_tete_introuvable_compte_au_quota_des_la_reservation(
    monde: Monde, banque: Banque
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    monde.fabrique.admin.execute(
        "update public.budget_bank_connection set required_psu_headers = %s where id = %s",
        (["PSU-IP-ADDRESS", "PSU-GEO-LOCATION"], branchement.connexion),
    )
    lue = (await monde.sam.ecrit("POST", LECTURES, corps(branchement))).json()
    assert (lue["with_person"], lue["outcome"]) == (False, "partial")


async def test_les_refus_de_perimetre(monde: Monde, banque: Banque) -> None:
    joint = await branche(monde, banque, monde.sam)
    perso = await branche(monde, banque, monde.sam, usage="personal")
    assert (await monde.lea.ecrit("POST", LECTURES, corps(joint))).status_code == 201
    autre = await monde.lea.ecrit("POST", LECTURES, corps(perso))
    assert autre.status_code == 403 and autre.json()["code"] == "compte_d_un_autre"
    assert (await monde.eve.ecrit("POST", LECTURES, corps(joint))).status_code == 404
    assert (await monde.orpheline.ecrit("POST", LECTURES, corps(joint))).status_code == 403
    assert (await monde.sam.ecrit("POST", LECTURES, corps(perso))).status_code == 201


async def test_une_lecture_sans_banque_configuree_est_indisponible(monde: Monde, banque: Banque) -> None:
    branchement = await branche(monde, banque, monde.sam)
    application = monde.sam.client._transport.app  # type: ignore[attr-defined]
    application.state.banque_configuree = DispositifBancaire(banque.client, None, None)
    reponse = await monde.sam.ecrit("POST", LECTURES, corps(branchement))
    assert reponse.status_code == 503 and reponse.json()["code"] == "banque_indisponible"


async def test_une_panne_de_la_banque_garde_les_chiffres_et_marque_le_consentement(
    monde: Monde,
    banque: Banque,
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    banque.faux.etat.en_panne = True
    lue = (await monde.sam.ecrit("POST", LECTURES, corps(branchement))).json()
    assert lue["outcome"] == "unreachable" and lue["new_operations"] == 0
    admin = monde.fabrique.admin
    assert admin.execute(
        "select count(*) from public.budget_operation where account_id = any(%s)", (branchement.comptes,)
    ).fetchone() == (0,)
    assert admin.execute(
        "select state, unreachable_since is not null from public.budget_bank_connection where id = %s",
        (branchement.connexion,),
    ).fetchone() == ("unreachable", True)


async def test_une_session_expiree_arrete_le_consentement_et_efface_la_session(
    monde: Monde,
    banque: Banque,
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    for session in banque.faux.etat.sessions.values():
        session.statut = "EXPIRED"
    lue = (await monde.sam.ecrit("POST", LECTURES, corps(branchement))).json()
    assert lue["outcome"] == "lost_access"
    admin = monde.fabrique.admin
    assert admin.execute(
        "select state from public.budget_bank_connection where id = %s", (branchement.connexion,)
    ).fetchone() == ("expired",)
    assert admin.execute(
        "select count(*) from public.budget_bank_secret where connection_id = %s", (branchement.connexion,)
    ).fetchone() == (0,)
    reprise = await monde.sam.ecrit("POST", LECTURES, corps(branchement))
    assert reprise.status_code == 409 and reprise.json()["code"] == "acces_arrete"


async def test_un_compte_dont_l_uid_est_illisible_n_est_jamais_lu(monde: Monde, banque: Banque) -> None:
    branchement = await branche(monde, banque, monde.sam)
    monde.fabrique.admin.execute(
        "update public.budget_bank_account set uid_enc = %s where id = %s",
        (b"\x01\x01" + b"x" * 40, branchement.comptes[0]),
    )
    lue = (await monde.sam.ecrit("POST", LECTURES, corps(branchement))).json()
    assert lue["outcome"] == "failed" and lue["new_operations"] == 0


async def test_une_lecture_demande_une_session_et_une_origine(monde: Monde, banque: Banque) -> None:
    branchement = await branche(monde, banque, monde.sam)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=monde.sam.client._transport.app),  # type: ignore[attr-defined]
        base_url="http://test",
    ) as anonyme:
        reponse = await anonyme.post(
            LECTURES,
            json=corps(branchement),
            headers={"Origin": "http://localhost:5173", "X-Popote-Client": "web", "Idempotency-Key": '"a"'},
        )
    assert reponse.status_code == 401


async def test_aucun_montant_libelle_ni_secret_dans_le_journal(
    monde: Monde,
    banque: Banque,
    caplog: pytest.LogCaptureFixture,
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    session = next(iter(banque.faux.etat.sessions.values()))
    caplog.set_level(logging.DEBUG)
    await monde.sam.ecrit("POST", LECTURES, corps(branchement))
    interdits = ["OPERATION ", session.session_id, str(session.comptes[0].uid), "ITBD", "CLBD", "ref-"]
    assert not [texte for texte in interdits if texte in caplog.text]


async def test_un_compte_ecarte_rend_la_lecture_partielle_et_n_avance_pas_le_jour(
    monde: Monde, banque: Banque
) -> None:
    branchement = await branche(monde, banque, monde.sam, usage="personal")
    admin = monde.fabrique.admin
    second = uuid4()
    admin.execute(
        "insert into public.budget_bank_account (id, connection_id, account_use, owner_person_id, ordinal,"
        " last4, identity_hmac, kind, chosen, uid_enc, uid_key_id) values (%s, %s, 'personal', %s, 1, '0000',"
        " %s, 'CACC', true, %s, 1)",
        (second, branchement.connexion, monde.sam.id, bytes.fromhex("cd" * 32), b"\x01\x01" + b"x" * 40),
    )
    lue = (await monde.sam.ecrit("POST", LECTURES, corps(branchement))).json()
    assert lue["outcome"] == "partial"


async def test_la_derniere_lecture_complete_se_compte_par_compte(monde: Monde, banque: Banque) -> None:
    branchement = await branche(monde, banque, monde.sam, usage="personal")
    admin = monde.fabrique.admin
    autre = uuid4()
    admin.execute(
        "insert into public.budget_bank_account (id, connection_id, account_use, owner_person_id, ordinal,"
        " last4, identity_hmac, kind, chosen, uid_enc, uid_key_id) values (%s, %s, 'personal', %s, 1, '0000',"
        " %s, 'CACC', true, %s, 1)",
        (autre, branchement.connexion, monde.sam.id, bytes.fromhex("cd" * 32), b"\x01\x01" + b"x" * 40),
    )
    insere = (
        "insert into public.budget_bank_read (id, connection_id, account_id, requested_by, kind, with_psu,"
        " outcome, started_at, finished_at) values (%s, %s, %s, %s, 'user', true, %s,"
        " now() - interval '1 hour', case when %s = 'running' then null else now() - interval '1 hour' end)"
    )
    admin.execute(insere, (uuid4(), branchement.connexion, autre, monde.sam.id, "ok", "ok"))
    en_cours = uuid4()
    admin.execute(insere, (en_cours, branchement.connexion, None, monde.sam.id, "running", "running"))
    lignes = dict(
        admin.execute(
            "select account_id, last_complete_read_at is not null"
            " from public.budget_secret_pour_lire(%s, %s)",
            (monde.sam.id, en_cours),
        ).fetchall()
    )
    assert lignes == {autre: True, branchement.comptes[0]: False}
