"""Débrancher une banque (0175) : le joint, un perso, le donneur seul, la session fermée, les droits."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_banque import ROLES, SESSION, Scene, compte

pytestmark = pytest.mark.integration

FONCTIONS = ("budget_debranche(uuid, int)", "budget_debranche_un_perso(uuid, int)")


@pytest.mark.parametrize("signature", FONCTIONS)
def test_seul_authenticated_debranche(scene: Scene, signature: str) -> None:
    for role in ROLES:
        droit = scene.un(
            "select has_function_privilege(%s, %s::regprocedure, 'execute')", role, f"public.{signature}"
        )
        assert droit == (role == "authenticated",), (signature, role)
    public = scene.un(
        "select count(*) from pg_proc p, aclexplode(p.proacl) a"
        " where p.oid = %s::regprocedure and a.grantee = 0",
        f"public.{signature}",
    )
    assert public == (0,)


@pytest.mark.parametrize(
    "signature",
    ["budget_efface_les_donnees_lues(uuid, boolean)", "budget_debranche_la_connexion(uuid, boolean)"],
)
def test_les_aides_privees_ne_sont_a_personne(scene: Scene, signature: str) -> None:
    for role in ROLES:
        droit = scene.un(
            "select has_function_privilege(%s, %s::regprocedure, 'execute')", role, f"private.{signature}"
        )
        assert droit == (False,), (signature, role)


def debranche(
    scene: Scene, qui: UUID, connexion: UUID, version: int, *, perso: bool = False
) -> dict[str, Any]:
    scene.moi(qui)
    fonction = "budget_debranche_un_perso" if perso else "budget_debranche"
    return scene.appel(f"select public.{fonction}(%s, %s)", connexion, version)


def version_de(scene: Scene, connexion: UUID) -> int:
    return int(scene.etat(connexion)[1])


def test_le_donneur_debranche_le_joint(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    version = version_de(scene, connexion)
    resultat = debranche(scene, scene.f.sam, connexion, version)
    assert resultat == {"status": "ok", "replay": False, "version": version + 1}
    assert scene.etat(connexion) == ("revoked", version + 1)
    assert scene.comptes_de(connexion) == []
    assert scene.un("select count(*) from public.budget_bank_secret where connection_id = %s", connexion) == (
        0,
    )
    ligne = scene.un(
        "select session_enc, aad from public.budget_bank_closure where aad like %s", f"%{connexion}"
    )
    assert ligne == (SESSION, f"budget_bank_secret|session|{connexion}")
    revoque = scene.un("select revoked_at from public.budget_bank_connection where id = %s", connexion)
    assert revoque is not None and revoque[0] is not None


def test_rejouer_un_debranchement_fini_ne_change_rien(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    version = version_de(scene, connexion)
    debranche(scene, scene.f.sam, connexion, version)
    resultat = debranche(scene, scene.f.sam, connexion, version)
    assert resultat == {"status": "ok", "replay": True, "version": version + 1}
    assert scene.un("select count(*) from public.budget_bank_closure where aad like %s", f"%{connexion}") == (
        1,
    )


def test_un_autre_membre_ne_debranche_pas_le_joint_de_sam(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    version = version_de(scene, connexion)
    assert debranche(scene, scene.f.lea, connexion, version) == {"status": "compte_d_un_autre"}
    assert scene.etat(connexion) == ("reading", version)
    assert scene.un("select count(*) from public.budget_bank_secret where connection_id = %s", connexion) == (
        1,
    )


def test_un_autre_foyer_ne_voit_pas_la_connexion(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    version = version_de(scene, connexion)
    assert debranche(scene, scene.f.eve, connexion, version) == {"status": "introuvable"}
    assert debranche(scene, scene.f.sam, uuid4(), version) == {"status": "introuvable"}


def test_une_version_perimee_ne_debranche_pas(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    version = version_de(scene, connexion)
    assert debranche(scene, scene.f.sam, connexion, version - 1) == {
        "status": "version_perimee",
        "version": version,
    }
    assert scene.etat(connexion)[0] == "reading"


def test_chaque_fonction_a_son_usage(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    perso, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(3)])
    assert debranche(scene, scene.f.sam, perso, version_de(scene, perso)) == {"status": "mauvais_usage"}
    assert debranche(scene, scene.f.sam, joint, version_de(scene, joint), perso=True) == {
        "status": "mauvais_usage"
    }


def test_le_titulaire_debranche_son_perso_et_ses_comptes_partent(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0), compte(1)])
    version = version_de(scene, connexion)
    assert len(scene.comptes_de(connexion)) == 2
    resultat = debranche(scene, scene.f.sam, connexion, version, perso=True)
    assert resultat == {"status": "ok", "replay": False, "version": version + 1}
    assert scene.etat(connexion)[0] == "revoked"
    assert scene.comptes_de(connexion) == []
    assert scene.un("select count(*) from public.budget_bank_closure where aad like %s", f"%{connexion}") == (
        1,
    )


def test_lea_ne_choisit_ni_ne_renouvelle_ni_ne_debranche_le_perso_de_sam(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0)])
    version = version_de(scene, connexion)
    assert debranche(scene, scene.f.lea, connexion, version, perso=True) == {"status": "compte_d_un_autre"}
    assert (
        scene.demarre(scene.f.lea, but="renew", usage="personal", remplace=connexion)["status"]
        == "acces_d_un_autre"
    )
    _, candidate, comptes = scene.accorde(scene.f.sam, usage="personal", comptes=[compte(5)])
    resultat = scene.choisit(scene.f.lea, candidate, comptes, confirmation="confirm_personal")
    assert resultat == {"status": "introuvable"}
    assert scene.etat(connexion)[0] == "reading"


def test_debrancher_une_candidate_la_ferme(scene: Scene) -> None:
    _, candidate, _ = scene.accorde(scene.f.sam)
    resultat = debranche(scene, scene.f.sam, candidate, version_de(scene, candidate))
    assert resultat["status"] == "ok"
    assert scene.etat(candidate)[0] == "revoked"
    assert scene.un("select count(*) from public.budget_bank_secret where connection_id = %s", candidate) == (
        0,
    )


def test_debrancher_une_connexion_echue_la_revoque(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    scene.cx.execute("reset role")
    scene.cx.execute("update public.budget_bank_connection set state = 'expired' where id = %s", (connexion,))
    resultat = debranche(scene, scene.f.sam, connexion, version_de(scene, connexion))
    assert resultat["status"] == "ok" and scene.etat(connexion)[0] == "revoked"


def test_debrancher_expire_la_demande_de_renouvellement_en_cours(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    demande = scene.demarre(scene.f.sam, but="renew", remplace=connexion)["id"]
    debranche(scene, scene.f.sam, connexion, version_de(scene, connexion))
    assert scene.un("select state from public.budget_bank_authorization where id = %s", demande) == (
        "expired",
    )


def test_debrancher_vaut_meme_plan_en_pause(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    for etat in ("posed", "paused"):
        scene.cx.execute("reset role")
        scene.cx.execute(
            "update public.budget_plan set state = %s, posed_at = coalesce(posed_at, now())"
            " where household_id = %s",
            (etat, scene.f.a),
        )
    assert debranche(scene, scene.f.sam, connexion, version_de(scene, connexion))["status"] == "ok"


def test_apres_un_debranchement_on_rebranche(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    debranche(scene, scene.f.sam, connexion, version_de(scene, connexion))
    assert scene.demarre(scene.f.lea)["status"] == "ok"


def test_une_connexion_sans_donneur_ne_se_debranche_par_personne(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    scene.cx.execute("reset role")
    scene.cx.execute("update public.budget_bank_connection set granted_by = null where id = %s", (connexion,))
    for personne in (scene.f.sam, scene.f.lea):
        assert debranche(scene, personne, connexion, 2) == {"status": "compte_d_un_autre"}
    assert scene.demarre(scene.f.lea, but="take_over", remplace=connexion)["status"] == "ok"


def echoit(scene: Scene, connexion: UUID) -> None:
    scene.cx.execute("reset role")
    scene.cx.execute(
        "update public.budget_bank_connection set state = 'expired', version = version + 1 where id = %s",
        (connexion,),
    )


def banque_lue_par(scene: Scene, personne: UUID) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """La banque de l'écran du Budget et celle de ses réglages."""
    etat = scene.moi(personne).appel("select public.budget_etat()")
    reglages = scene.moi(personne).appel("select public.budget_reglages()")
    return etat["bank"], reglages["bank"]


def test_le_remplacant_d_un_acces_echu_debranche_il_n_y_a_plus_de_banque(scene: Scene) -> None:
    echu, _ = scene.branche(scene.f.lea)
    echoit(scene, echu)
    _, remplacant, comptes = scene.accorde(scene.f.lea, but="renew", remplace=echu)
    assert scene.choisit(scene.f.lea, remplacant, comptes[:1])["status"] == "ok"

    assert debranche(scene, scene.f.lea, remplacant, version_de(scene, remplacant))["status"] == "ok"

    # L'échu a passé ses comptes au remplaçant : il ne revient pas en « L'accès s'est arrêté ».
    for personne in (scene.f.lea, scene.f.sam):
        budget, reglages = banque_lue_par(scene, personne)
        assert (budget["state"], budget["bank_name"], budget["valid_until"]) == ("none", None, None)
        assert reglages is None


def test_une_reprise_laissee_en_plan_laisse_l_acces_echu_a_renouveler(scene: Scene) -> None:
    echu, _ = scene.branche(scene.f.lea)
    echoit(scene, echu)
    _, candidate, _ = scene.accorde(scene.f.sam, but="take_over", remplace=echu)
    assert debranche(scene, scene.f.sam, candidate, version_de(scene, candidate))["status"] == "ok"

    budget, reglages = banque_lue_par(scene, scene.f.lea)
    assert (budget["state"], budget["granted_by"]["is_me"]) == ("stopped", True)
    assert reglages is not None and (reglages["id"], reglages["state"]) == (str(echu), "expired")
