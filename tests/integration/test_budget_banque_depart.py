"""Quelqu'un quitte le foyer ou supprime son compte (0203) : ses consentements coupés dans son départ."""

import asyncio
import json
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_banque import MAINTENANT, ROLES, SESSION, Scene, compte
from _budget_foyers import Foyers, Ligne
from _connexions import DSN_ADMIN, DSN_API, connecte
from _course import attend_un_verrou
from psycopg import errors
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.integration

AIDES = ("budget_coupe_l_acces_de(uuid)", "budget_apres_un_depart(uuid)")


@pytest.mark.parametrize("signature", AIDES)
def test_les_aides_du_depart_ne_sont_a_personne(scene: Scene, signature: str) -> None:
    for role in ROLES:
        droit = scene.un(
            "select has_function_privilege(%s, %s::regprocedure, 'execute')", role, f"private.{signature}"
        )
        assert droit == (False,), (signature, role)


def part(scene: Scene, qui: UUID, chemin: str = "efface_mes_donnees") -> None:
    scene.moi(qui)
    scene.cx.execute(f"select public.{chemin}()")
    scene.cx.execute("reset role")


def aad(connexion: UUID) -> str:
    return f"budget_bank_secret|session|{connexion}"


def fermetures(scene: Scene, connexion: UUID) -> list[Ligne]:
    scene.cx.execute("reset role")
    return scene.cx.execute(
        "select key_id, session_enc, done_at from public.budget_bank_closure where aad = %s",
        (aad(connexion),),
    ).fetchall()


def nombre(scene: Scene, requete: str, *parametres: Any) -> int:
    ligne = scene.un(requete, *parametres)
    assert ligne is not None
    return int(ligne[0])


def secrets(scene: Scene, connexion: UUID) -> int:
    return nombre(scene, "select count(*) from public.budget_bank_secret where connection_id = %s", connexion)


def connexion_de(scene: Scene, connexion: UUID) -> Ligne | None:
    return scene.un(
        "select state, granted_by, revoked_at, version from public.budget_bank_connection where id = %s",
        connexion,
    )


def operation(scene: Scene, compte_id: UUID, *, perso: UUID | None = None, etat: str = "proposed") -> UUID:
    id = uuid4()
    scene.cx.execute("reset role")
    scene.cx.execute(
        "insert into public.budget_operation (id, household_id, account_id, scope, owner_person_id, op_date,"
        " amount_cents, label, dedupe_key, state)"
        " values (%s, %s, %s, %s, %s, '2026-12-01', -1250, 'CARTE CAFE', %s, %s)",
        (id, scene.f.a, compte_id, "personal" if perso else "household", perso, uuid4().bytes * 2, etat),
    )
    return id


def reserve(scene: Scene, qui: UUID, connexion: UUID) -> dict[str, Any]:
    scene.moi(qui)
    return scene.appel("select public.budget_reserve_une_lecture(%s, %s, null, false)", uuid4(), connexion)


def evenements(scene: Scene, qui: UUID) -> list[Ligne]:
    scene.cx.execute("reset role")
    return scene.cx.execute(
        "select person_id, session_id, invitation_id, account_key, ip_hash, request_id"
        " from public.security_event where kind = 'banque_debranchee' and person_id = %s",
        (qui,),
    ).fetchall()


# ── Le joint ──────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("chemin", ["efface_mes_donnees", "delete_my_account"])
def test_le_joint_du_partant_est_coupe_dans_la_transaction_du_depart(scene: Scene, chemin: str) -> None:
    connexion, (choisi,) = scene.branche(scene.f.sam)
    version = int(scene.etat(connexion)[1])
    validee, proposee = operation(scene, choisi, etat="validated"), operation(scene, choisi)
    part(scene, scene.f.sam, chemin)
    etat, donneur, revoquee_le, nouvelle_version = connexion_de(scene, connexion) or ()
    assert (etat, donneur, nouvelle_version) == ("revoked", None, version + 1)
    assert revoquee_le is not None
    assert secrets(scene, connexion) == 0
    assert fermetures(scene, connexion) == [(1, SESSION, None)]
    assert scene.comptes_de(connexion) == []
    # Comme au débranchement : la validée reste au foyer, sans compte ; la proposée part avec le consentement.
    assert scene.cx.execute(
        "select id, account_id from public.budget_operation where id in (%s, %s)", (validee, proposee)
    ).fetchall() == [(validee, None)]  # fmt: skip


def test_apres_le_depart_aucune_lecture_ne_trouve_le_secret(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    pour_lea = UUID(reserve(scene, scene.f.lea, connexion)["read_id"])
    part(scene, scene.f.sam)
    scene.en_tant_que("popote_api")
    assert scene.cx.execute(
        "select * from public.budget_secret_pour_lire(%s, %s)", (scene.f.lea, pour_lea)
    ).fetchall() == []  # fmt: skip
    # La lecture commencée avant le départ est close : son rangement est refusé, rien ne s'écrit après.
    lecture = scene.un(
        "select outcome, finished_at is not null from public.budget_bank_read where id = %s", pour_lea
    )
    assert lecture == ("failed", True)
    scene.en_tant_que("popote_api")
    range_ = scene.appel(
        "select public.budget_range_une_lecture(%s, %s, '[]', 1, 0, 1, 'ok', %s, false)",
        scene.f.lea, pour_lea, MAINTENANT + timedelta(seconds=30),
    )  # fmt: skip
    assert range_ == {"status": "introuvable"}
    assert reserve(scene, scene.f.lea, connexion) == {"status": "banque_non_branchee"}


def test_le_tour_planifie_en_cours_ne_lit_plus_apres_le_depart(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    scene.en_tant_que("service_role")
    tour = UUID(
        scene.appel(
            "select public.budget_reserve_une_lecture_de_service(%s, 'morning', %s)", connexion, MAINTENANT
        )["read_id"]
    )
    part(scene, scene.f.sam)
    scene.en_tant_que("service_role")
    assert scene.cx.execute("select * from public.budget_secret_du_service(%s)", (tour,)).fetchall() == []
    range_ = scene.appel(
        "select public.budget_range_une_lecture(null, %s, '[]', 1, 0, 1, 'ok', %s, false)",
        tour, MAINTENANT + timedelta(seconds=30),
    )  # fmt: skip
    assert range_ == {"status": "introuvable"}


def test_lea_branche_son_propre_joint_apres_le_depart_de_sam(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    reprise = scene.demarre(scene.f.lea, but="take_over", remplace=connexion)
    assert reprise["status"] == "ok"
    part(scene, scene.f.sam)
    # Sa reprise visait une connexion coupée : elle expire, Léa branche à neuf.
    assert scene.un("select state from public.budget_bank_authorization where id = %s", reprise["id"]) == (
        "expired",
    )
    nouvelle, _ = scene.branche(scene.f.lea)
    assert scene.etat(nouvelle)[0] == "reading"


def test_un_joint_deja_debranche_perd_seulement_son_donneur(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    scene.moi(scene.f.sam)
    scene.appel("select public.budget_debranche(%s, %s)", connexion, int(scene.etat(connexion)[1]))
    avant = connexion_de(scene, connexion)
    assert avant is not None
    part(scene, scene.f.sam)
    assert connexion_de(scene, connexion) == (avant[0], None, avant[2], avant[3])
    assert len(fermetures(scene, connexion)) == 1
    assert evenements(scene, scene.f.sam) == []


@pytest.mark.parametrize("chemin", ["efface_mes_donnees", "delete_my_account"])
@pytest.mark.parametrize("debranche_avant", [False, True])
def test_apres_le_depart_du_donneur_le_foyer_n_a_plus_de_banque(
    scene: Scene, chemin: str, debranche_avant: bool
) -> None:
    # Ni « s'est arrêté » sans bouton, ni la bulle qui cache la part à confirmer une fois le budget reposé.
    connexion, _ = scene.branche(scene.f.sam)
    if debranche_avant:
        scene.moi(scene.f.sam)
        scene.appel("select public.budget_debranche(%s, %s)", connexion, int(scene.etat(connexion)[1]))
    part(scene, scene.f.sam, chemin)
    vue = scene.un("select private.budget_etat_banque(%s, %s, %s)", scene.f.a, scene.f.lea, MAINTENANT)
    assert vue is not None
    banque = vue[0]["bank"]
    assert (banque["state"], banque["bank_name"], banque["valid_until"], banque["can_take_over"]) == (
        "none", None, None, False,
    )  # fmt: skip


# ── Les consentements perso ───────────────────────────────────────────────────────────────────────────


def test_sam_part_avec_deux_perso_tout_est_coupe_et_efface(scene: Scene) -> None:
    premier, comptes = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0), compte(1)])
    second, (autre,) = scene.branche(
        scene.f.sam, usage="personal", comptes=[compte(2)], banque="Banque d'exemple 02"
    )
    operations = [operation(scene, c, perso=scene.f.sam, etat="validated") for c in (*comptes, autre)]
    lecture = UUID(reserve(scene, scene.f.sam, premier)["read_id"])
    part(scene, scene.f.sam)
    for connexion in (premier, second):
        assert connexion_de(scene, connexion) is None
        assert fermetures(scene, connexion) == [(1, SESSION, None)]
    assert nombre(scene, "select count(*) from public.budget_operation where id = any(%s)", operations) == 0
    assert nombre(scene, "select count(*) from public.budget_bank_read where id = %s", lecture) == 0
    assert nombre(
        scene, "select count(*) from public.budget_bank_account where id = any(%s)", [*comptes, autre]
    ) == 0  # fmt: skip


def test_lea_part_sans_toucher_aux_consentements_de_sam(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    perso, (compte_perso,) = scene.branche(scene.f.sam, usage="personal", comptes=[compte(1)])
    operation_perso = operation(scene, compte_perso, perso=scene.f.sam)
    avant = {c: connexion_de(scene, c) for c in (joint, perso)}
    part(scene, scene.f.lea)
    assert {c: connexion_de(scene, c) for c in (joint, perso)} == avant
    assert (secrets(scene, joint), secrets(scene, perso)) == (1, 1)
    assert fermetures(scene, joint) == fermetures(scene, perso) == []
    assert nombre(scene, "select count(*) from public.budget_operation where id = %s", operation_perso) == 1
    assert evenements(scene, scene.f.lea) == []


def test_sam_part_lea_garde_son_perso(scene: Scene) -> None:
    perso, (compte_perso,) = scene.branche(scene.f.lea, usage="personal")
    operation_perso = operation(scene, compte_perso, perso=scene.f.lea)
    scene.branche(scene.f.sam, usage="personal", comptes=[compte(1)])
    avant = connexion_de(scene, perso)
    part(scene, scene.f.sam)
    assert connexion_de(scene, perso) == avant
    assert secrets(scene, perso) == 1
    assert nombre(scene, "select count(*) from public.budget_operation where id = %s", operation_perso) == 1


def test_debranche_la_veille_puis_parti_ne_laisse_rien(scene: Scene) -> None:
    perso, (compte_perso,) = scene.branche(scene.f.sam, usage="personal")
    operation(scene, compte_perso, perso=scene.f.sam, etat="validated")
    scene.moi(scene.f.sam)
    debranche = scene.appel(
        "select public.budget_debranche_un_perso(%s, %s)", perso, int(scene.etat(perso)[1])
    )
    assert debranche["status"] == "ok"
    part(scene, scene.f.sam)
    assert connexion_de(scene, perso) is None
    assert nombre(scene, "select count(*) from public.budget_bank_read where connection_id = %s", perso) == 0
    assert (
        nombre(scene, "select count(*) from public.budget_operation where owner_person_id = %s", scene.f.sam)
        == 0
    )
    assert nombre(
        scene, "select count(*) from public.budget_bank_account where owner_person_id = %s", scene.f.sam
    ) == 0  # fmt: skip
    # Une seule fermeture : celle du débranchement, la session n'existe plus au départ.
    assert len(fermetures(scene, perso)) == 1
    assert evenements(scene, scene.f.sam) == []


# ── Ce qui n'est pas encore branché ───────────────────────────────────────────────────────────────────


def test_la_candidate_et_la_demande_en_cours_sont_coupees(scene: Scene) -> None:
    _, candidate, _ = scene.accorde(scene.f.sam)
    demande = uuid4()
    assert scene.demarre(scene.f.sam, id=demande, usage="personal")["status"] == "ok"
    assert scene.prend(demande)["status"] == "ok"
    scene.cx.execute("reset role")
    scene.cx.execute("select private.budget_coupe_l_acces_de(%s)", (scene.f.sam,))
    etat_demande = scene.un(
        "select state, lease_until from public.budget_bank_authorization where id = %s", demande
    )
    assert etat_demande == ("expired", None)
    etat, donneur, _, _ = connexion_de(scene, candidate) or ()
    assert (etat, donneur) == ("revoked", None)
    assert (secrets(scene, candidate), len(fermetures(scene, candidate))) == (0, 1)


def test_la_banque_qui_repond_apres_le_depart_n_ouvre_rien(scene: Scene) -> None:
    demande, connexion = uuid4(), uuid4()
    assert scene.demarre(scene.f.sam, id=demande)["status"] == "ok"
    assert scene.prend(demande)["status"] == "ok"
    part(scene, scene.f.sam)
    assert scene.termine(demande, connexion=connexion) == {"status": "introuvable"}
    assert connexion_de(scene, connexion) is None
    assert fermetures(scene, connexion) == [(1, SESSION, None)]


# ── La transaction, le journal ────────────────────────────────────────────────────────────────────────


def test_une_erreur_au_milieu_du_depart_annule_la_coupure(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    avant = connexion_de(scene, connexion)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "insert into public.compte (household_id, nom, genre, titulaire_id)"
        " values (%s, 'Perso de Sam', 'perso', %s)",
        (scene.f.a, scene.f.sam),
    )
    # La suppression des comptes perso de l'ancienne appli vient après la coupure : elle échoue ici.
    scene.cx.execute("set local lock_timeout = '5s'")
    scene.cx.execute(
        "create function pg_temp.injecte() returns trigger language plpgsql"
        " as $$ begin raise exception 'injectee'; end $$"
    )
    scene.cx.execute(
        "create trigger injecte before delete on public.compte"
        " for each row execute function pg_temp.injecte()"
    )
    with pytest.raises(errors.RaiseException), scene.cx.connection.transaction():
        part(scene, scene.f.sam)
    assert connexion_de(scene, connexion) == avant
    assert secrets(scene, connexion) == 1
    assert fermetures(scene, connexion) == []
    assert evenements(scene, scene.f.sam) == []


def test_l_evenement_du_depart_ne_dit_rien_de_la_banque(scene: Scene) -> None:
    scene.branche(scene.f.sam)
    scene.branche(scene.f.sam, usage="personal", comptes=[compte(1)])
    part(scene, scene.f.sam)
    assert evenements(scene, scene.f.sam) == [(scene.f.sam, None, None, None, None, None)]


# ── La course ─────────────────────────────────────────────────────────────────────────────────────────


def en_tant_que(cx: psycopg.Connection[Ligne], qui: UUID) -> None:
    cx.execute(
        "select set_config('request.jwt.claims', %s, true)",
        (json.dumps({"sub": str(qui), "role": "authenticated"}),),
    )
    cx.execute("set local role authenticated")


def reserve_ailleurs(qui: UUID, connexion: UUID) -> dict[str, Any]:
    with connecte(DSN_ADMIN) as cx:
        en_tant_que(cx, qui)
        ligne = cx.execute(
            "select public.budget_reserve_une_lecture(%s, %s, null, false)", (uuid4(), connexion)
        ).fetchone()
        cx.commit()
    assert ligne is not None
    resultat: dict[str, Any] = ligne[0]  # type: ignore[assignment]
    return resultat


def joint_de_sam(foyers: Foyers) -> UUID:
    admin, connexion = foyers.admin, uuid4()
    admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state) values (%s, %s, %s, 'joint', 'Caisse d''exemple 01', 'FR', 'connected')",
        (connexion, foyers.a, foyers.sam),
    )
    admin.execute(
        "insert into public.budget_bank_account"
        " (id, connection_id, account_use, ordinal, last4, identity_hmac, kind, chosen)"
        " values (%s, %s, 'joint', 0, '0001', %s, 'CACC', true)",
        (uuid4(), connexion, b"\x01" * 32),
    )
    admin.execute(
        "insert into public.budget_bank_secret (connection_id, key_id, session_enc) values (%s, 1, %s)",
        (connexion, SESSION),
    )
    return connexion


CLE_DE_LA_DEMANDE = b"\x02" * 32


def demande_en_attente(foyers: Foyers, qui: UUID, *, remplace: UUID | None = None) -> UUID:
    demande = uuid4()
    foyers.admin.execute(
        "insert into public.budget_bank_authorization (id, household_id, person_id, account_use, purpose,"
        " supersedes_id, aspsp_name, aspsp_country, secret_hash, membership_at, state, expires_at)"
        " select %s, household_id, id, 'joint', %s, %s, 'Caisse d''exemple 01', 'FR', %s, created_at,"
        " 'pending', now() + interval '1 hour' from public.user_profile where id = %s",
        (demande, "take_over" if remplace else "new", remplace, CLE_DE_LA_DEMANDE, qui),
    )
    return demande


def part_ailleurs(qui: UUID) -> None:
    with connecte(DSN_ADMIN) as cx:
        en_tant_que(cx, qui)
        cx.execute("select public.efface_mes_donnees()")
        cx.commit()


async def la_banque_repond_pendant_le_depart(
    foyers: Foyers, demande: UUID, candidate: UUID
) -> dict[str, Any]:
    """Le retour de la banque tient la ligne de la demande quand Sam part, puis écrit sa candidate pendant
    que le départ attend ; rend la réponse de `budget_termine_la_demande`, une fois le départ validé."""
    with connecte(DSN_API) as banque:
        pris = banque.execute(
            "select public.budget_prend_la_demande(%s, %s, null, now())", (demande, CLE_DE_LA_DEMANDE)
        ).fetchone()
        assert pris is not None and pris[0]["status"] == "ok"  # type: ignore[index]
        depart = asyncio.create_task(asyncio.to_thread(part_ailleurs, foyers.sam))
        try:
            await attend_un_verrou(foyers.admin, "efface_mes_donnees", banque.info.backend_pid)
            ligne = banque.execute(
                "select public.budget_termine_la_demande(%s, %s, %s, 1::smallint, %s, 'consumed',"
                " now() + interval '90 days', '{}'::text[], now())",
                (demande, candidate, SESSION, Jsonb([compte(0)])),
            ).fetchone()
            banque.commit()
        except BaseException:
            banque.rollback()
            await asyncio.gather(depart, return_exceptions=True)
            raise
        await depart
    assert ligne is not None
    resultat: dict[str, Any] = ligne[0]  # type: ignore[assignment]
    return resultat


async def test_la_candidate_ecrite_pendant_le_depart_est_coupee(foyers: Foyers) -> None:
    demande, candidate = demande_en_attente(foyers, foyers.sam), uuid4()
    try:
        resultat = await la_banque_repond_pendant_le_depart(foyers, demande, candidate)
        assert resultat == {"status": "ok", "outcome": "consumed", "connection_id": str(candidate)}
        assert foyers.admin.execute(
            "select c.state, c.granted_by,"
            " (select count(*) from public.budget_bank_secret s where s.connection_id = c.id),"
            " (select count(*) from public.budget_bank_closure f where f.aad = %s)"
            " from public.budget_bank_connection c where c.id = %s",
            (aad(candidate), candidate),
        ).fetchone() == ("revoked", None, 0, 1)  # fmt: skip
    finally:
        foyers.admin.execute("delete from public.budget_bank_closure where aad = %s", (aad(candidate),))


async def test_la_reprise_de_lea_ecrite_pendant_le_depart_de_sam_ne_bloque_personne(foyers: Foyers) -> None:
    joint = joint_de_sam(foyers)
    demande, candidate = demande_en_attente(foyers, foyers.lea, remplace=joint), uuid4()
    try:
        resultat = await la_banque_repond_pendant_le_depart(foyers, demande, candidate)
        assert resultat == {"status": "ok", "outcome": "consumed", "connection_id": str(candidate)}
        etats = foyers.admin.execute(
            "select id, state, granted_by, supersedes_id from public.budget_bank_connection"
            " where id in (%s, %s)",
            (joint, candidate),
        ).fetchall()
        assert sorted(etats, key=lambda ligne: ligne[0] != joint) == [
            (joint, "revoked", None, None),
            (candidate, "choosing_account", foyers.lea, joint),
        ]
    finally:
        foyers.admin.execute(
            "delete from public.budget_bank_closure where aad in (%s, %s)", (aad(joint), aad(candidate))
        )


async def test_une_lecture_qui_croise_le_depart_attend_et_est_refusee(foyers: Foyers) -> None:
    admin, connexion = foyers.admin, joint_de_sam(foyers)
    try:
        with connecte(DSN_ADMIN) as depart:
            en_tant_que(depart, foyers.sam)
            depart.execute("select public.efface_mes_donnees()")
            lecture = asyncio.create_task(asyncio.to_thread(reserve_ailleurs, foyers.lea, connexion))
            try:
                await attend_un_verrou(admin, "budget_reserve_une_lecture", depart.info.backend_pid)
            except BaseException:
                depart.rollback()
                await asyncio.gather(lecture, return_exceptions=True)
                raise
            depart.commit()
        assert await lecture == {"status": "banque_non_branchee"}
        assert admin.execute(
            "select count(*) from public.budget_bank_read where connection_id = %s", (connexion,)
        ).fetchone() == (0,)  # fmt: skip
    finally:
        admin.execute("delete from public.budget_bank_closure where aad = %s", (aad(connexion),))
