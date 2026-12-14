"""Réserver, lire et ranger une lecture (0177) : refus, quota, pause, rotation, secrets, rangement."""

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_banque import MAINTENANT, ROLES, SESSION, Scene, compte
from psycopg.types.json import Jsonb

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("remplace la fonction d'après-lecture et crée une table : verrous exclusifs"),
]

FONCTIONS = {
    "budget_reserve_une_lecture(uuid, uuid, uuid, boolean)": {"authenticated"},
    "budget_reserve_une_lecture_de_service(uuid, text, timestamptz)": {"service_role"},
    "budget_secret_pour_lire(uuid, uuid)": {"popote_api"},
    "budget_secret_du_service(uuid)": {"service_role"},
    "budget_range_une_lecture(uuid, uuid, jsonb, int, int, int, text, timestamptz, boolean)": {
        "popote_api",
        "service_role",
    },
}


def reserve(
    scene: Scene, personne: UUID, connexion: UUID, *, compte_id: UUID | None = None, psu: bool = False,
    id: UUID | None = None,
) -> dict[str, Any]:  # fmt: skip
    scene.moi(personne)
    return scene.appel(
        "select public.budget_reserve_une_lecture(%s, %s, %s, %s)", id or uuid4(), connexion, compte_id, psu
    )


def service(scene: Scene, connexion: UUID, genre: str, apres: int = 0) -> dict[str, Any]:
    scene.en_tant_que("service_role")
    return scene.appel(
        "select public.budget_reserve_une_lecture_de_service(%s, %s, %s)",
        connexion, genre, MAINTENANT + timedelta(seconds=apres),
    )  # fmt: skip


def operation(
    jour: str, centimes: int = -1250, libelle: str = "CARTE CAFE", cle: str | None = None
) -> dict[str, Any]:
    return {
        "op_date": jour, "amount_cents": centimes, "label": libelle, "undated": False,
        "dedupe_key": cle or uuid4().hex + uuid4().hex,
    }  # fmt: skip


def solde(centimes: int = 123456) -> dict[str, Any]:
    return {
        "balance_kind": "ITBD",
        "amount_cents": centimes,
        "pending_debit_cents": 500,
        "pending_charge_ids": [],
    }


def range_(
    scene: Scene, lecture: UUID, comptes: list[dict[str, Any]], *, issue: str = "ok", requetes: int = 2,
    personne: UUID | None = None, apres: int = 30, role: str = "popote_api", psu: bool = False,
) -> dict[str, Any]:  # fmt: skip
    scene.en_tant_que(role)
    return scene.appel(
        "select public.budget_range_une_lecture(%s, %s, %s, %s, %s, 1, %s, %s, %s)",
        personne, lecture, Jsonb(comptes), requetes, len(comptes), issue,
        MAINTENANT + timedelta(seconds=apres), psu,
    )  # fmt: skip


def du_compte(compte_id: UUID, operations: list[dict[str, Any]], **reste: Any) -> dict[str, Any]:
    return {"account_id": str(compte_id), "operations": operations, "pending_count": reste.get("pending", 0),
            "balance": reste.get("balance")}  # fmt: skip


def comptes_de(scene: Scene, connexion: UUID) -> list[UUID]:
    return [row[0] for row in scene.comptes_de(connexion)]


CREE_LE_CLASSEMENT = (
    "create or replace function private.budget_apres_une_lecture("
    "p_household uuid, p_read uuid, p_new_operations uuid[]) returns void language plpgsql as $$"
)


def suit_le_joint(scene: Scene, depuis: str = "2026-11-01") -> None:
    """Le budget posé : une opération du joint d'avant `depuis` est de l'historique, jamais montré."""
    scene.cx.execute(
        "update public.budget_plan set state = 'posed', posed_at = now(), tracking_from = %s"
        " where household_id = %s",
        (depuis, scene.f.a),
    )


def etat(scene: Scene, lecture: UUID) -> tuple[Any, ...]:
    ligne = scene.un(
        "select outcome, request_count, fetch_count, new_count, pending_count"
        " from public.budget_bank_read where id = %s",
        lecture,
    )
    assert ligne is not None
    return ligne


# ── Les droits ────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("signature", FONCTIONS)
def test_chaque_fonction_a_ses_roles(scene: Scene, signature: str) -> None:
    for role in ROLES:
        droit = scene.un(
            "select has_function_privilege(%s, %s::regprocedure, 'execute')", role, f"public.{signature}"
        )
        assert droit == (role in FONCTIONS[signature],), (signature, role)
    assert scene.un(
        "select count(*) from pg_proc p, aclexplode(p.proacl) a"
        " where p.oid = %s::regprocedure and a.grantee = 0",
        f"public.{signature}",
    ) == (0,)


def test_l_aide_privee_n_est_a_personne(scene: Scene) -> None:
    for role in ROLES:
        droit = scene.un(
            "select has_function_privilege(%s, %s::regprocedure, 'execute')",
            role, "private.budget_cree_la_lecture(uuid, uuid, uuid, uuid, text, boolean, timestamptz)",
        )  # fmt: skip
        assert droit == (False,), role


# ── Réserver ──────────────────────────────────────────────────────────────────────────────────────────
def test_une_reservation_ecrit_une_lecture_en_cours_et_rend_les_comptes(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    resultat = reserve(scene, scene.f.sam, connexion)
    assert resultat["status"] == "ok" and resultat["replay"] is False and resultat["with_psu"] is False
    assert [c["last4"] for c in resultat["accounts"]] == ["0001"]
    assert resultat["required_psu_headers"] == ["PSU-IP-ADDRESS"]
    ligne = scene.un(
        "select outcome, kind, requested_by, with_psu, account_id from public.budget_bank_read where id = %s",
        resultat["read_id"],
    )
    assert ligne == ("running", "user", scene.f.sam, False, None)


def test_les_refus_de_reservation(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    assert reserve(scene, scene.f.eve, connexion) == {"status": "introuvable"}
    assert reserve(scene, scene.f.sam, uuid4()) == {"status": "introuvable"}
    _, candidate, _ = scene.accorde(scene.f.lea, usage="personal", comptes=[compte(5)])
    assert reserve(scene, scene.f.lea, candidate) == {"status": "banque_non_branchee"}
    scene.cx.execute("reset role")
    scene.cx.execute("update public.budget_bank_connection set state = 'expired' where id = %s", (connexion,))
    assert reserve(scene, scene.f.sam, connexion) == {"status": "acces_arrete"}


def test_le_perso_d_un_autre_ne_s_actualise_pas(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(2)])
    assert reserve(scene, scene.f.lea, connexion) == {"status": "compte_d_un_autre"}
    assert reserve(scene, scene.f.sam, connexion)["status"] == "ok"


def test_le_joint_s_actualise_par_tout_le_foyer(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    assert reserve(scene, scene.f.lea, connexion)["status"] == "ok"


def test_rejouer_la_meme_reservation_rend_la_meme_lecture(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    lecture = uuid4()
    premier = reserve(scene, scene.f.sam, connexion, id=lecture)
    second = reserve(scene, scene.f.sam, connexion, id=lecture)
    assert second == {"status": "ok", "replay": True, "read_id": str(lecture), "outcome": "running"}
    assert premier["status"] == "ok"
    assert reserve(scene, scene.f.sam, connexion, id=lecture, psu=True)["replay"] is True
    assert reserve(scene, scene.f.lea, connexion, id=lecture) == {"status": "identifiant_pris"}


def test_une_lecture_en_cours_en_refuse_une_autre_et_une_oubliee_est_close(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    premiere = reserve(scene, scene.f.sam, connexion)
    assert reserve(scene, scene.f.sam, connexion) == {
        "status": "lecture_en_cours",
        "read_id": premiere["read_id"],
    }
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)", ((MAINTENANT + timedelta(minutes=3)).isoformat(),)
    )
    assert reserve(scene, scene.f.sam, connexion)["status"] == "ok"
    assert etat(scene, UUID(premiere["read_id"]))[0] == "failed"


# ── La pause et le quota ────────────────────────────────────────────────────────────────────────────────
def test_la_pause_de_dix_minutes_suit_une_lecture_reussie(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    assert range_(scene, lecture, [du_compte(comptes[0], [])], personne=scene.f.sam)["status"] == "ok"
    refus = reserve(scene, scene.f.sam, connexion, psu=True)
    assert refus["status"] == "lecture_en_pause" and refus["retry_after_s"] == 630
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        ((MAINTENANT + timedelta(minutes=11)).isoformat(),),
    )
    assert reserve(scene, scene.f.sam, connexion, psu=True)["status"] == "ok"


def test_la_pause_est_par_compte(scene: Scene) -> None:
    connexion, _comptes = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0), compte(1)])
    un, deux = comptes_de(scene, connexion)
    lecture = UUID(reserve(scene, scene.f.sam, connexion, compte_id=un, psu=True)["read_id"])
    range_(scene, lecture, [du_compte(un, [])], personne=scene.f.sam)
    assert reserve(scene, scene.f.sam, connexion, compte_id=un, psu=True)["status"] == "lecture_en_pause"
    assert reserve(scene, scene.f.sam, connexion, compte_id=deux, psu=True)["status"] == "ok"
    assert reserve(scene, scene.f.sam, connexion, compte_id=uuid4(), psu=True) == {"status": "introuvable"}


def lis_deux_requetes(
    scene: Scene, connexion: UUID, comptes: list[UUID], apres: int, *, psu: bool = False
) -> None:
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        ((MAINTENANT + timedelta(seconds=apres)).isoformat(),),
    )
    lecture = UUID(reserve(scene, scene.f.sam, connexion, psu=psu)["read_id"])
    range_(
        scene,
        lecture,
        [du_compte(comptes[0], [])],
        personne=scene.f.sam,
        apres=apres + 5,
        requetes=2,
        psu=psu,
    )


def test_le_quota_se_compte_par_consentement_en_requetes(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lis_deux_requetes(scene, connexion, comptes, 0)
    lis_deux_requetes(scene, connexion, comptes, 700)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        ((MAINTENANT + timedelta(seconds=1500)).isoformat(),),
    )
    refus = reserve(scene, scene.f.sam, connexion)
    assert refus == {"status": "lecture_hors_quota", "used": 4}
    assert reserve(scene, scene.f.sam, connexion, psu=True)["status"] == "ok"


def test_une_lecture_avec_la_personne_ne_compte_pas_et_la_fenetre_glisse(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    for apres in (0, 700, 1400):
        lis_deux_requetes(scene, connexion, comptes, apres, psu=True)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        ((MAINTENANT + timedelta(seconds=2100)).isoformat(),),
    )
    assert reserve(scene, scene.f.sam, connexion)["status"] == "ok"


def test_le_quota_d_un_consentement_ne_prive_pas_un_autre(scene: Scene) -> None:
    joint, comptes = scene.branche(scene.f.sam)
    perso, _ = scene.branche(scene.f.lea, usage="personal", comptes=[compte(3)])
    lis_deux_requetes(scene, joint, comptes, 0)
    lis_deux_requetes(scene, joint, comptes, 700)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        ((MAINTENANT + timedelta(seconds=1500)).isoformat(),),
    )
    assert reserve(scene, scene.f.sam, joint)["status"] == "lecture_hors_quota"
    assert reserve(scene, scene.f.lea, perso)["status"] == "ok"


def test_le_tour_planifie_n_est_jamais_refuse_par_la_fenetre_mais_la_reprise_l_est(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lis_deux_requetes(scene, connexion, comptes, 0)
    lis_deux_requetes(scene, connexion, comptes, 700)
    assert service(scene, connexion, "retry", 1500)["status"] == "lecture_hors_quota"
    tour = service(scene, connexion, "evening", 1500)
    assert tour["status"] == "ok" and tour["with_psu"] is False


def test_le_service_refuse_un_genre_inconnu_ou_une_connexion_absente(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    assert service(scene, connexion, "user") == {"status": "parametre_invalide"}
    assert service(scene, uuid4(), "morning") == {"status": "banque_non_branchee"}


def test_la_rotation_commence_par_le_compte_le_plus_ancien(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0), compte(1), compte(2)])
    un, deux, trois = comptes_de(scene, connexion)
    lecture = UUID(reserve(scene, scene.f.sam, connexion, compte_id=un, psu=True)["read_id"])
    range_(scene, lecture, [du_compte(un, [])], personne=scene.f.sam, psu=True)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        ((MAINTENANT + timedelta(minutes=30)).isoformat(),),
    )
    tour = reserve(scene, scene.f.sam, connexion, psu=True)
    assert [c["id"] for c in tour["accounts"]] == [str(deux), str(trois), str(un)]


# ── Les secrets ───────────────────────────────────────────────────────────────────────────────────────
def test_la_session_se_rend_a_celui_qui_a_reserve_pendant_la_lecture(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    scene.en_tant_que("popote_api")
    ligne = scene.cx.execute(
        "select * from public.budget_secret_pour_lire(%s, %s)", (scene.f.sam, lecture)
    ).fetchall()
    assert [(r[0], r[1], r[2], r[3], r[4]) for r in ligne] == [(1, SESSION, connexion, comptes[0], "joint")]
    assert ligne[0][5] is not None and ligne[0][6] == 1
    assert len(ligne[0][7]) == 64 and ligne[0][8] is None
    for autre in (scene.f.lea, scene.f.eve, uuid4()):
        assert (
            scene.cx.execute(
                "select * from public.budget_secret_pour_lire(%s, %s)", (autre, lecture)
            ).fetchall()
            == []
        )
    assert (
        scene.cx.execute(
            "select * from public.budget_secret_pour_lire(%s, %s)", (scene.f.sam, uuid4())
        ).fetchall()
        == []
    )
    scene.en_tant_que("service_role")
    assert scene.cx.execute("select * from public.budget_secret_du_service(%s)", (lecture,)).fetchall() == []
    range_(scene, lecture, [du_compte(comptes[0], [])], personne=scene.f.sam)
    scene.en_tant_que("popote_api")
    assert (
        scene.cx.execute(
            "select * from public.budget_secret_pour_lire(%s, %s)", (scene.f.sam, lecture)
        ).fetchall()
        == []
    )


def test_la_session_d_un_tour_planifie_ne_se_rend_qu_au_service(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(service(scene, connexion, "morning")["read_id"])
    scene.en_tant_que("service_role")
    assert (
        len(scene.cx.execute("select * from public.budget_secret_du_service(%s)", (lecture,)).fetchall()) == 1
    )
    scene.en_tant_que("popote_api")
    assert (
        scene.cx.execute(
            "select * from public.budget_secret_pour_lire(%s, %s)", (scene.f.sam, lecture)
        ).fetchall()
        == []
    )
    assert comptes


def test_une_reservation_d_un_compte_ne_rend_que_ce_compte(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0), compte(1)])
    un, deux = comptes_de(scene, connexion)
    lecture = UUID(reserve(scene, scene.f.sam, connexion, compte_id=deux, psu=True)["read_id"])
    scene.en_tant_que("popote_api")
    lignes = scene.cx.execute(
        "select account_id from public.budget_secret_pour_lire(%s, %s)", (scene.f.sam, lecture)
    ).fetchall()
    assert lignes == [(deux,)] and un != deux


# ── Ranger ────────────────────────────────────────────────────────────────────────────────────────────
def test_ranger_ecrit_les_operations_le_solde_et_ferme_la_lecture(scene: Scene) -> None:
    suit_le_joint(scene)
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    resultat = range_(
        scene, lecture,
        [du_compte(
            comptes[0], [operation("2026-11-30"), operation("2026-12-01", -300)], pending=2, balance=solde()
        )],
        personne=scene.f.sam,
    )  # fmt: skip
    assert resultat["status"] == "ok" and len(resultat["new_operation_ids"]) == 2
    assert etat(scene, lecture) == ("ok", 2, 1, 2, 2)
    ligne = scene.un(
        "select balance_cents, pending_debit_cents, balance_kind from public.budget_balance"
        " where account_id = %s",
        comptes[0],
    )
    assert ligne == (123456, 500, "ITBD")
    ligne = scene.un(
        "select count(*), count(distinct scope), min(scope), bool_and(read_id = %s)"
        " from public.budget_operation where household_id = %s",
        lecture,
        scene.f.a,
    )
    assert ligne == (2, 1, "household", True)
    assert scene.etat(connexion) == ("connected", 3)


def test_avant_le_suivi_c_est_de_l_historique_apres_c_est_a_dire(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0)])
    debut = scene.un(
        "select ((created_at at time zone 'Europe/Paris')::date - (extract(day from created_at"
        " at time zone 'Europe/Paris')::int - 1))::text, ((created_at at time zone 'Europe/Paris')::date"
        " - (extract(day from created_at at time zone 'Europe/Paris')::int - 1) - 1)::text"
        " from public.budget_bank_connection where id = %s",
        connexion,
    )
    assert debut is not None
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    resultat = range_(
        scene,
        lecture,
        [du_compte(comptes[0], [operation(debut[1]), operation(debut[0])])],
        personne=scene.f.sam,
    )
    scene.cx.execute("reset role")
    # Le classement reçoit les deux ; « N nouvelles » ne compte que celle qui se montre.
    assert (len(resultat["new_operation_ids"]), resultat["new_count"]) == (2, 1)
    assert etat(scene, lecture)[3] == 1
    lignes = scene.cx.execute(
        "select op_date::text, state, scope, owner_person_id from public.budget_operation"
        " where household_id = %s order by op_date",
        (scene.f.a,),
    ).fetchall()
    # L'historique d'un perso ne sert qu'à tirer des règles : il est effacé dès la lecture rangée (D29, C15a).
    assert lignes == [(debut[0], "to_tell", "personal", scene.f.sam)]


def test_sans_suivi_pose_tout_est_de_l_historique(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(service(scene, connexion, "morning")["read_id"])
    resultat = range_(scene, lecture, [du_compte(comptes[0], [operation("2026-12-01")])], role="service_role")
    assert scene.un("select state from public.budget_operation where household_id = %s", scene.f.a) == (
        "history",
    )
    assert resultat["new_count"] == 0 and etat(scene, lecture)[3] == 0


def test_relire_ne_cree_aucun_doublon(scene: Scene) -> None:
    suit_le_joint(scene)
    connexion, comptes = scene.branche(scene.f.sam)
    page = [operation("2026-12-01", cle="aa" * 32), operation("2026-12-01", cle="bb" * 32)]
    premiere = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    range_(scene, premiere, [du_compte(comptes[0], page)], personne=scene.f.sam)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        ((MAINTENANT + timedelta(minutes=30)).isoformat(),),
    )
    seconde = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    resultat = range_(
        scene, seconde, [du_compte(comptes[0], [*page, operation("2026-12-02", cle="cc" * 32)])],
        personne=scene.f.sam, apres=2000,
    )  # fmt: skip
    assert len(resultat["new_operation_ids"]) == 1
    assert scene.un("select count(*) from public.budget_operation where household_id = %s", scene.f.a) == (3,)
    assert etat(scene, seconde)[3] == 1


def test_le_solde_se_remplace_et_n_existe_que_pour_le_joint(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    for apres, montant in ((0, 100), (2000, -4200)):
        scene.cx.execute("reset role")
        scene.cx.execute(
            "select set_config('popote.maintenant', %s, true)",
            ((MAINTENANT + timedelta(seconds=apres)).isoformat(),),
        )
        lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
        range_(
            scene,
            lecture,
            [du_compte(comptes[0], [], balance=solde(montant))],
            personne=scene.f.sam,
            apres=apres + 5,
        )
    assert scene.un(
        "select count(*), min(balance_cents) from public.budget_balance where account_id = %s", comptes[0]
    ) == (1, -4200)
    perso, ids = scene.branche(scene.f.lea, usage="personal", comptes=[compte(3)])
    lecture = UUID(reserve(scene, scene.f.lea, perso)["read_id"])
    refus = range_(scene, lecture, [du_compte(ids[0], [], balance=solde())], personne=scene.f.lea)
    assert refus == {"status": "parametre_invalide"} and etat(scene, lecture)[0] == "failed"


@pytest.mark.parametrize(
    "comptes",
    [
        None, "pas une liste", [1],
        [{"account_id": str(uuid4()), "operations": []}],
        [{"account_id": "n'importe quoi", "operations": []}],
        "OPERATION_MAL_FORMEE", "CLE_COURTE", "LIBELLE_LONG", "SANS_DATE",
    ],
)  # fmt: skip
def test_un_rangement_mal_forme_n_ecrit_rien(scene: Scene, comptes: Any) -> None:
    connexion, ids = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    mauvaises = {
        "OPERATION_MAL_FORMEE": [du_compte(ids[0], [{"label": "x"}])],
        "CLE_COURTE": [du_compte(ids[0], [operation("2026-12-01", cle="ab")])],
        "LIBELLE_LONG": [du_compte(ids[0], [operation("2026-12-01", libelle="x" * 141)])],
        "SANS_DATE": [du_compte(ids[0], [{**operation("2026-12-01"), "op_date": None}])],
    }
    scene.en_tant_que("popote_api")
    resultat = scene.appel(
        "select public.budget_range_une_lecture(%s, %s, %s, 1, 1, 1, 'ok', %s, false)",
        scene.f.sam,
        lecture,
        Jsonb(mauvaises[comptes] if isinstance(comptes, str) and comptes in mauvaises else comptes),
        MAINTENANT + timedelta(seconds=5),
    )
    assert resultat == {"status": "parametre_invalide"}
    assert etat(scene, lecture)[0] == "failed" and scene.un(
        "select count(*) from public.budget_operation where household_id = %s", scene.f.a
    ) == (0,)


def test_un_autre_ne_range_pas_la_lecture_et_une_lecture_finie_ne_se_rerange_pas(scene: Scene) -> None:
    connexion, ids = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    assert range_(scene, lecture, [], personne=scene.f.lea) == {"status": "introuvable"}
    assert range_(scene, lecture, [], personne=None) == {"status": "introuvable"}
    assert range_(scene, uuid4(), [], personne=scene.f.sam) == {"status": "introuvable"}
    assert range_(scene, lecture, [du_compte(ids[0], [])], personne=scene.f.sam)["status"] == "ok"
    assert range_(scene, lecture, [du_compte(ids[0], [])], personne=scene.f.sam) == {"status": "introuvable"}


@pytest.mark.parametrize(
    "issue, attendu",
    [
        ("unreachable", ("unreachable", True)),
        ("failed", ("reading", True)),
        ("rate_limited", ("reading", True)),
        ("lost_access", ("expired", True)),
    ],
)  # fmt: skip
def test_ce_que_la_lecture_dit_du_consentement(scene: Scene, issue: str, attendu: tuple[str, bool]) -> None:
    connexion, _ids = scene.branche(scene.f.sam)
    lecture = UUID(service(scene, connexion, "morning")["read_id"])
    assert range_(scene, lecture, [], issue=issue, role="service_role")["status"] == "ok"
    ligne = scene.un(
        "select state, last_error_at is not null, background_blocked_until, unreachable_since is not null"
        " from public.budget_bank_connection where id = %s",
        connexion,
    )
    assert ligne is not None and (ligne[0], ligne[1]) == attendu
    if issue == "rate_limited":
        assert ligne[2] == MAINTENANT + timedelta(seconds=30, hours=6)
    if issue == "unreachable":
        assert ligne[3] is True
    secrets = scene.un("select count(*) from public.budget_bank_secret where connection_id = %s", connexion)
    assert secrets == ((0,) if issue == "lost_access" else (1,))
    assert etat(scene, lecture)[0] == issue


def test_une_lecture_qui_reussit_apres_une_panne_remet_le_consentement_en_etat(scene: Scene) -> None:
    connexion, ids = scene.branche(scene.f.sam)
    lecture = UUID(service(scene, connexion, "morning")["read_id"])
    range_(scene, lecture, [], issue="unreachable", role="service_role")
    version = scene.etat(connexion)[1]
    suivante = UUID(service(scene, connexion, "retry", 4000)["read_id"])
    range_(scene, suivante, [du_compte(ids[0], [])], role="service_role", apres=4010)
    assert scene.etat(connexion) == ("connected", version + 1)
    ligne = scene.un(
        "select unreachable_since, last_error_at from public.budget_bank_connection where id = %s", connexion
    )
    assert ligne == (None, None)


def test_le_classement_recoit_les_nouvelles_operations(scene: Scene) -> None:
    connexion, ids = scene.branche(scene.f.sam)
    scene.cx.execute("reset role")
    scene.cx.execute("create table public.zz_vu (ids uuid[])")
    scene.cx.execute(CREE_LE_CLASSEMENT + " begin insert into public.zz_vu values (p_new_operations); end $$")  # noqa: S608
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    resultat = range_(scene, lecture, [du_compte(ids[0], [operation("2026-12-01")])], personne=scene.f.sam)
    vus = scene.un("select ids from public.zz_vu")
    assert vus is not None and [str(x) for x in vus[0]] == resultat["new_operation_ids"]


def test_un_echec_du_classement_ne_perd_pas_la_lecture(scene: Scene) -> None:
    connexion, ids = scene.branche(scene.f.sam)
    scene.cx.execute("reset role")
    scene.cx.execute(CREE_LE_CLASSEMENT + " begin raise exception 'classement en panne'; end $$")
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    resultat = range_(scene, lecture, [du_compte(ids[0], [operation("2026-12-01")])], personne=scene.f.sam)
    assert resultat["status"] == "ok"
    assert scene.un("select count(*) from public.budget_operation where household_id = %s", scene.f.a) == (1,)


# ── Ce que la revue a trouvé ──────────────────────────────────────────────────────────────────────────
def a_l_instant(scene: Scene, secondes: int) -> None:
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        ((MAINTENANT + timedelta(seconds=secondes)).isoformat(),),
    )


def test_la_reservation_compte_son_cout_estime_meme_si_l_application_se_dit_avec_la_personne(
    scene: Scene,
) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion, psu=True)["read_id"])
    assert scene.un("select with_psu, request_count from public.budget_bank_read where id = %s", lecture) == (
        False,
        2,
    )
    range_(scene, lecture, [], issue="failed", personne=scene.f.sam, requetes=1)
    assert scene.un("select with_psu, request_count from public.budget_bank_read where id = %s", lecture) == (
        False,
        1,
    )


def test_une_lecture_oubliee_garde_son_cout_dans_le_quota(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    reserve(scene, scene.f.sam, connexion)
    a_l_instant(scene, 200)
    reserve(scene, scene.f.sam, connexion)
    a_l_instant(scene, 400)
    assert reserve(scene, scene.f.sam, connexion)["status"] == "lecture_hors_quota"


def test_le_quota_survit_au_debranchement_et_au_nouveau_branchement(scene: Scene) -> None:
    ancienne, comptes = scene.branche(scene.f.sam)
    lis_deux_requetes(scene, ancienne, comptes, 0)
    lis_deux_requetes(scene, ancienne, comptes, 700)
    scene.moi(scene.f.sam)
    version = scene.etat(ancienne)[1]
    assert scene.appel("select public.budget_debranche(%s, %s)", ancienne, version)["status"] == "ok"
    nouvelle, _ = scene.branche(scene.f.sam, comptes=[compte(7)])
    a_l_instant(scene, 1500)
    assert reserve(scene, scene.f.sam, nouvelle)["status"] == "lecture_hors_quota"


def test_une_banque_qui_limite_le_debit_n_est_plus_lue_sans_la_personne(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(service(scene, connexion, "morning")["read_id"])
    range_(scene, lecture, [], issue="rate_limited", role="service_role")
    a_l_instant(scene, 1000)
    bloque = reserve(scene, scene.f.sam, connexion)
    assert bloque["status"] == "lecture_bloquee" and bloque["retry_after_s"] == 6 * 3600 - 970
    assert service(scene, connexion, "retry", 1000)["status"] == "lecture_bloquee"
    assert reserve(scene, scene.f.sam, connexion, psu=True)["status"] == "ok"
    assert comptes


def test_la_pause_n_attend_pas_les_tours_du_matin_et_du_soir(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion, psu=True)["read_id"])
    range_(scene, lecture, [du_compte(comptes[0], [])], personne=scene.f.sam, psu=True)
    assert reserve(scene, scene.f.sam, connexion, psu=True)["status"] == "lecture_en_pause"
    assert service(scene, connexion, "retry", 60)["status"] == "lecture_en_pause"
    assert service(scene, connexion, "morning", 60)["status"] == "ok"


@pytest.mark.parametrize(
    "solde_mal_forme",
    [
        {"balance_kind": "ITBD", "amount_cents": "abc", "pending_debit_cents": 0, "pending_charge_ids": []},
        {"balance_kind": "XXXX", "amount_cents": 1, "pending_debit_cents": 0, "pending_charge_ids": []},
        {"balance_kind": "ITBD", "amount_cents": 1, "pending_debit_cents": -5, "pending_charge_ids": []},
        {
            "balance_kind": "ITBD",
            "amount_cents": 1,
            "pending_debit_cents": 0,
            "pending_charge_ids": ["pas un uuid"],
        },
        {
            "balance_kind": "ITBD",
            "amount_cents": 1,
            "pending_debit_cents": 0,
            "pending_charge_ids": [str(uuid4())],
        },
        {"balance_kind": "ITBD", "amount_cents": 1, "pending_debit_cents": 0, "pending_charge_ids": "x"},
        "pas un objet",
    ],
)
def test_un_solde_mal_forme_ferme_la_lecture_en_echec_sans_rien_ecrire(
    scene: Scene, solde_mal_forme: Any
) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    resultat = range_(
        scene, lecture, [du_compte(comptes[0], [operation("2026-12-01")], balance=solde_mal_forme)],
        personne=scene.f.sam, requetes=2,
    )  # fmt: skip
    assert resultat == {"status": "parametre_invalide"}
    assert etat(scene, lecture)[:2] == ("failed", 2)
    assert scene.un("select count(*) from public.budget_operation where household_id = %s", scene.f.a) == (0,)
    assert scene.un("select count(*) from public.budget_balance where account_id = any(%s)", comptes) == (0,)


def test_un_nombre_d_en_attente_mal_forme_est_refuse(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    compte_lu = du_compte(comptes[0], [], pending="beaucoup")
    assert range_(scene, lecture, [compte_lu], personne=scene.f.sam) == {"status": "parametre_invalide"}


def test_un_tour_planifie_ne_se_repete_pas_dans_son_creneau(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    premier = UUID(service(scene, connexion, "morning")["read_id"])
    range_(scene, premier, [du_compte(comptes[0], [])], role="service_role")
    assert service(scene, connexion, "morning", 600) == {"status": "tour_deja_fait"}
    assert service(scene, connexion, "evening", 600)["status"] == "ok"
    assert service(scene, connexion, "morning", 6 * 3600)["status"] == "ok"


def test_le_quota_est_partage_entre_le_joint_et_le_perso_d_une_personne(scene: Scene) -> None:
    joint, comptes = scene.branche(scene.f.sam)
    perso, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(3)])
    lis_deux_requetes(scene, joint, comptes, 0)
    lis_deux_requetes(scene, joint, comptes, 700)
    a_l_instant(scene, 1500)
    assert reserve(scene, scene.f.sam, perso)["status"] == "lecture_hors_quota"


def test_le_blocage_d_une_banque_suit_un_nouveau_branchement(scene: Scene) -> None:
    ancienne, _ = scene.branche(scene.f.sam)
    lecture = UUID(service(scene, ancienne, "morning")["read_id"])
    range_(scene, lecture, [], issue="rate_limited", role="service_role")
    scene.moi(scene.f.sam)
    version = scene.etat(ancienne)[1]
    assert scene.appel("select public.budget_debranche(%s, %s)", ancienne, version)["status"] == "ok"
    nouvelle, _ = scene.branche(scene.f.sam, comptes=[compte(7)])
    a_l_instant(scene, 1000)
    assert reserve(scene, scene.f.sam, nouvelle)["status"] == "lecture_bloquee"
    assert service(scene, nouvelle, "evening", 1000)["status"] == "lecture_bloquee"


def test_un_identifiant_de_charge_en_majuscules_est_accepte_s_il_existe(scene: Scene) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    inconnu = str(uuid4()).upper()
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    solde_lu = {**solde(), "pending_charge_ids": [inconnu]}
    resultat = range_(scene, lecture, [du_compte(comptes[0], [], balance=solde_lu)], personne=scene.f.sam)
    assert resultat == {"status": "parametre_invalide"}


@pytest.mark.parametrize(
    "issue, requetes",
    [("inconnue", 2), ("ok", 5000), ("ok", -1)],
)
def test_un_parametre_mal_forme_ferme_la_lecture_en_echec(scene: Scene, issue: str, requetes: int) -> None:
    connexion, comptes = scene.branche(scene.f.sam)
    lecture = UUID(reserve(scene, scene.f.sam, connexion)["read_id"])
    resultat = range_(
        scene, lecture, [du_compte(comptes[0], [])], issue=issue, requetes=requetes, personne=scene.f.sam
    )
    assert resultat == {"status": "parametre_invalide"}
    assert etat(scene, lecture)[0] == "failed"
