"""Opérations, soldes et lectures de la banque (0176) : droits, périmètre, gardes, débranchement, export."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_banque import ROLES, Scene, compte
from psycopg import errors, sql

pytestmark = pytest.mark.integration

CLE = b"\x05" * 32
TABLES = ("budget_bank_read", "budget_operation", "budget_balance")
COLONNES_CACHEES = {
    "budget_bank_read": {"cursor_enc", "cursor_expires_at"},
    "budget_operation": {"dedupe_key", "household_advance_id", "model_asked_at", "model_charge_id"},
}


def operation(scene: Scene, foyer: UUID, **colonnes: Any) -> UUID:
    valeurs: dict[str, Any] = {
        "id": uuid4(), "household_id": foyer, "op_date": "2026-12-01", "amount_cents": -1250,
        "label": "CARTE CAFE", "dedupe_key": uuid4().bytes * 2, "state": "proposed",
    }  # fmt: skip
    valeurs.update(colonnes)
    scene.cx.execute("reset role")
    scene.cx.execute(
        sql.SQL("insert into public.budget_operation ({}) values ({})").format(
            sql.SQL(", ").join(sql.Identifier(nom) for nom in valeurs),
            sql.SQL(", ").join(sql.Placeholder() * len(valeurs)),
        ),
        list(valeurs.values()),
    )
    return UUID(str(valeurs["id"]))


def lecture(scene: Scene, connexion: UUID, **colonnes: Any) -> UUID:
    valeurs: dict[str, Any] = {
        "id": uuid4(), "connection_id": connexion, "kind": "morning", "with_psu": False, "outcome": "ok",
        "finished_at": "2026-12-02T08:00:00Z",
    }  # fmt: skip
    valeurs.update(colonnes)
    scene.cx.execute("reset role")
    scene.cx.execute(
        sql.SQL("insert into public.budget_bank_read ({}) values ({})").format(
            sql.SQL(", ").join(sql.Identifier(nom) for nom in valeurs),
            sql.SQL(", ").join(sql.Placeholder() * len(valeurs)),
        ),
        list(valeurs.values()),
    )
    return UUID(str(valeurs["id"]))


def solde(scene: Scene, compte_id: UUID, **colonnes: Any) -> None:
    valeurs: dict[str, Any] = {"account_id": compte_id, "balance_cents": 123456, "balance_kind": "ITBD",
                               "read_at": "2026-12-02T08:00:00Z"}  # fmt: skip
    valeurs.update(colonnes)
    scene.cx.execute("reset role")
    scene.cx.execute(
        sql.SQL("insert into public.budget_balance ({}) values ({})").format(
            sql.SQL(", ").join(sql.Identifier(nom) for nom in valeurs),
            sql.SQL(", ").join(sql.Placeholder() * len(valeurs)),
        ),
        list(valeurs.values()),
    )


def compte_unique(scene: Scene, connexion: UUID) -> UUID:
    ligne = scene.un("select id from public.budget_bank_account where connection_id = %s", connexion)
    assert ligne is not None
    return UUID(str(ligne[0]))


def nombre(scene: Scene, requete: str, *parametres: Any) -> int:
    ligne = scene.un(requete, *parametres)
    assert ligne is not None
    return int(ligne[0])


# ── Les droits ────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("table", TABLES)
def test_seul_le_select_par_colonnes_de_authenticated(scene: Scene, table: str) -> None:
    for role in ROLES:
        for droit in ("insert", "update", "delete", "truncate", "references", "trigger"):
            assert scene.un("select has_table_privilege(%s, %s, %s)", role, f"public.{table}", droit) == (
                False,
            )
        if role != "authenticated":
            assert scene.un("select has_table_privilege(%s, %s, 'select')", role, f"public.{table}") == (
                False,
            )
            assert scene.un(
                "select has_any_column_privilege(%s, %s, 'select, insert, update')", role, f"public.{table}"
            ) == (False,)
    assert scene.un(
        "select has_any_column_privilege('authenticated', %s, 'insert, update')", f"public.{table}"
    ) == (False,)


@pytest.mark.parametrize("table", ["budget_bank_read", "budget_operation"])
def test_la_cle_de_dedoublonnage_et_le_curseur_ne_se_lisent_pas(scene: Scene, table: str) -> None:
    colonnes = scene.cx.execute(
        "select attname from pg_attribute where attrelid = %s::regclass and attnum > 0 and not attisdropped",
        (f"public.{table}",),
    ).fetchall()
    for (colonne,) in colonnes:
        droit = scene.un(
            "select has_column_privilege('authenticated', %s, %s, 'select')", f"public.{table}", colonne
        )
        assert droit == (colonne not in COLONNES_CACHEES[table],), colonne


@pytest.mark.parametrize("table", TABLES)
def test_la_securite_de_ligne_est_activee_et_forcee(scene: Scene, table: str) -> None:
    assert scene.un(
        "select relrowsecurity, relforcerowsecurity from pg_class where oid = %s::regclass", f"public.{table}"
    ) == (True, True)


# ── La lecture par le foyer ─────────────────────────────────────────────────────────────────────────────
def test_le_foyer_lit_les_operations_rangees_jamais_l_historique(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    compte_id = compte_unique(scene, connexion)
    rangee = operation(scene, scene.f.a, account_id=compte_id, state="proposed")
    operation(scene, scene.f.a, account_id=compte_id, state="history")
    d_un_autre_foyer = operation(scene, scene.f.b)
    scene.moi(scene.f.lea)
    ids = {ligne[0] for ligne in scene.cx.execute("select id from public.budget_operation").fetchall()}
    assert ids == {rangee} and d_un_autre_foyer not in ids
    scene.moi(scene.f.eve)
    assert {ligne[0] for ligne in scene.cx.execute("select id from public.budget_operation").fetchall()} == {
        d_un_autre_foyer
    }


def test_lea_lit_l_operation_perso_de_sam_et_eve_ne_voit_rien(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0)])
    perso = operation(
        scene,
        scene.f.a,
        account_id=compte_unique(scene, connexion),
        scope="personal",
        owner_person_id=scene.f.sam,
    )
    scene.moi(scene.f.lea)
    assert scene.cx.execute("select id, owner_person_id from public.budget_operation").fetchall() == [
        (perso, scene.f.sam)
    ]
    scene.moi(scene.f.eve)
    assert scene.cx.execute("select id from public.budget_operation").fetchall() == []


def test_le_solde_et_les_lectures_se_lisent_dans_le_foyer(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    solde(scene, compte_unique(scene, connexion))
    lu = lecture(scene, connexion)
    scene.moi(scene.f.lea)
    assert scene.cx.execute("select balance_cents from public.budget_balance").fetchall() == [(123456,)]
    assert scene.cx.execute("select id from public.budget_bank_read").fetchall() == [(lu,)]
    scene.moi(scene.f.eve)
    assert scene.cx.execute("select count(*) from public.budget_balance").fetchone() == (0,)
    assert scene.cx.execute("select count(*) from public.budget_bank_read").fetchone() == (0,)


@pytest.mark.parametrize(
    "ecriture",
    [
        "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key)"
        " values (gen_random_uuid(), '2026-12-01', 1, 'x', '\\x" + "00" * 32 + "')",
        "update public.budget_operation set label = 'x'",
        "delete from public.budget_operation",
        "delete from public.budget_balance",
        "update public.budget_bank_read set pages = 3",
    ],
)  # fmt: skip
def test_aucune_ecriture_directe(scene: Scene, ecriture: str) -> None:
    for role in ("authenticated", "anon", "service_role"):
        with pytest.raises(errors.InsufficientPrivilege), scene.cx.connection.transaction():
            scene.moi(scene.f.sam).en_tant_que(role)
            scene.cx.execute(ecriture)  # type: ignore[call-overload]


# ── Les gardes ────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "colonne, valeur",
    [
        (
            "household_id",
            "(select id from public.household where id <> budget_operation.household_id limit 1)",
        ),
        ("scope", "'personal'"),
        ("dedupe_key", "'\\x" + "ff" * 32 + "'"),
        ("id", "gen_random_uuid()"),
    ],
)
def test_ce_qui_ne_change_jamais_dans_une_operation(scene: Scene, colonne: str, valeur: str) -> None:
    op = operation(scene, scene.f.a)
    with pytest.raises(errors.CheckViolation, match="operation_figee"):
        scene.cx.execute(
            sql.SQL("update public.budget_operation set {} = " + valeur + " where id = %s").format(  # noqa: S608
                sql.Identifier(colonne)
            ),
            (op,),
        )


def test_le_titulaire_d_une_operation_perso_ne_change_pas(scene: Scene) -> None:
    op = operation(scene, scene.f.a, scope="personal", owner_person_id=scene.f.sam)
    with pytest.raises(errors.CheckViolation, match="operation_figee"):
        scene.cx.execute(
            "update public.budget_operation set owner_person_id = %s where id = %s", (scene.f.lea, op)
        )


def test_l_etat_et_la_date_se_corrigent_le_compte_ne_va_qu_a_nul(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    compte_id = compte_unique(scene, connexion)
    op = operation(scene, scene.f.a, account_id=compte_id, undated=True)
    scene.cx.execute(
        "update public.budget_operation set state = 'validated', op_date = '2026-11-30', undated = false"
        " where id = %s",
        (op,),
    )
    with pytest.raises(errors.CheckViolation, match="compte_fige"):
        scene.cx.execute("update public.budget_operation set account_id = %s where id = %s", (uuid4(), op))


def test_une_operation_a_le_perimetre_de_son_compte(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    perso, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(2)])
    compte_joint, compte_perso = compte_unique(scene, joint), compte_unique(scene, perso)
    operation(scene, scene.f.a, account_id=compte_joint)
    operation(scene, scene.f.a, account_id=compte_perso, scope="personal", owner_person_id=scene.f.sam)
    mauvais = [
        {"account_id": compte_joint, "scope": "personal", "owner_person_id": scene.f.sam},
        {"account_id": compte_perso},
        {"account_id": compte_perso, "scope": "personal", "owner_person_id": scene.f.lea},
        {"account_id": compte_joint, "household_id": scene.f.b},
    ]
    for colonnes in mauvais:
        with (
            pytest.raises((errors.CheckViolation, errors.ForeignKeyViolation)),
            scene.cx.connection.transaction(),
        ):
            operation(scene, colonnes.pop("household_id", scene.f.a), **colonnes)


@pytest.mark.parametrize(
    "colonnes",
    [
        {"scope": "personal"},
        {"owner_person_id": "sam"},
        {"label": "x" * 141},
        {"state": "autre"},
        {"scope": "autre"},
        {"dedupe_key": b"court"},
    ],
)
def test_les_formes_d_une_operation(scene: Scene, colonnes: dict[str, Any]) -> None:
    if colonnes.get("owner_person_id") == "sam":
        colonnes = {"owner_person_id": scene.f.sam}
    with pytest.raises(errors.CheckViolation):
        operation(scene, scene.f.a, **colonnes)


def test_une_cle_ne_se_repete_pas_chez_un_titulaire(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0), compte(1)])
    un, deux = [
        ligne[0]
        for ligne in scene.cx.execute(
            "select id from public.budget_bank_account where connection_id = %s order by ordinal",
            (connexion,),
        ).fetchall()
    ]
    operation(scene, scene.f.a, account_id=un, scope="personal", owner_person_id=scene.f.sam, dedupe_key=CLE)
    for compte_id in (un, deux):
        scene.cx.execute("savepoint avant")
        with pytest.raises(errors.UniqueViolation):
            operation(
                scene, scene.f.a, account_id=compte_id, scope="personal", owner_person_id=scene.f.sam,
                dedupe_key=CLE,
            )  # fmt: skip
        scene.cx.execute("rollback to savepoint avant")


def test_seul_le_joint_a_un_solde(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    perso, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(2)])
    solde(scene, compte_unique(scene, joint))
    with pytest.raises(errors.CheckViolation, match="solde_hors_joint"):
        solde(scene, compte_unique(scene, perso))


def test_les_formes_d_un_solde(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    with pytest.raises(errors.CheckViolation):
        solde(scene, compte_unique(scene, joint), balance_kind="XPCD")


def test_une_seule_lecture_en_cours_par_consentement(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    lecture(scene, connexion, outcome="running", finished_at=None)
    with pytest.raises(errors.UniqueViolation):
        lecture(scene, connexion, outcome="running", finished_at=None)


@pytest.mark.parametrize(
    "colonnes",
    [
        {"outcome": "running"},
        {"outcome": "ok", "finished_at": None},
        {"kind": "autre"},
        {"outcome": "inconnu"},
        {"request_count": -1},
        {"cursor_enc": b"x"},
    ],
)
def test_les_formes_d_une_lecture(scene: Scene, colonnes: dict[str, Any]) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    with pytest.raises(errors.CheckViolation):
        lecture(scene, connexion, **colonnes)


# ── Débrancher efface ce qui a été lu ───────────────────────────────────────────────────────────────────
def debranche(scene: Scene, qui: UUID, connexion: UUID, *, perso: bool = False) -> dict[str, Any]:
    scene.moi(qui)
    version = scene.etat(connexion)[1]
    fonction = "budget_debranche_un_perso" if perso else "budget_debranche"
    return scene.appel(f"select public.{fonction}(%s, %s)", connexion, version)


def test_debrancher_le_joint_garde_les_operations_validees_sans_compte(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    compte_id = compte_unique(scene, connexion)
    lu = lecture(scene, connexion)
    validee = operation(scene, scene.f.a, account_id=compte_id, state="validated", read_id=lu)
    for etat in ("history", "proposed", "to_tell"):
        operation(scene, scene.f.a, account_id=compte_id, state=etat)
    solde(scene, compte_id)
    assert debranche(scene, scene.f.sam, connexion)["status"] == "ok"
    assert scene.cx.execute(
        "select id, account_id, read_id from public.budget_operation where household_id = %s", (scene.f.a,)
    ).fetchall() == [(validee, None, lu)]
    assert nombre(scene, "select count(*) from public.budget_balance where account_id = %s", compte_id) == 0
    assert (
        nombre(scene, "select count(*) from public.budget_bank_read where connection_id = %s", connexion) == 1
    )


def test_debrancher_un_perso_efface_tout_sans_toucher_le_joint(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    perso, _ = scene.branche(scene.f.lea, usage="personal", comptes=[compte(2)])
    sur_joint = operation(scene, scene.f.a, account_id=compte_unique(scene, joint), state="validated")
    for etat in ("history", "proposed", "validated"):
        operation(
            scene, scene.f.a, account_id=compte_unique(scene, perso), scope="personal",
            owner_person_id=scene.f.lea, state=etat,
        )  # fmt: skip
    compte_joint = compte_unique(scene, joint)
    solde(scene, compte_joint)
    lecture(scene, perso, account_id=compte_unique(scene, perso), new_count=42, pending_count=7)
    assert debranche(scene, scene.f.lea, perso, perso=True)["status"] == "ok"
    restantes = scene.cx.execute(
        "select id from public.budget_operation where household_id = %s", (scene.f.a,)
    ).fetchall()
    assert restantes == [(sur_joint,)]
    assert (
        nombre(scene, "select count(*) from public.budget_balance where account_id = %s", compte_joint) == 1
    )
    assert nombre(scene, "select count(*) from public.budget_bank_read where connection_id = %s", perso) == 1
    ligne = scene.un(
        "select account_id, new_count, pending_count, request_count from public.budget_bank_read"
        " where connection_id = %s",
        perso,
    )
    assert ligne == (None, 0, 0, 0)


def test_le_depart_d_un_titulaire_emporte_ses_operations_perso(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.lea, usage="personal", comptes=[compte(2)])
    perso = operation(
        scene,
        scene.f.a,
        account_id=compte_unique(scene, connexion),
        scope="personal",
        owner_person_id=scene.f.lea,
    )
    du_foyer = operation(scene, scene.f.a)
    scene.cx.execute("delete from public.user_profile where id = %s", (scene.f.lea,))
    restantes = {
        ligne[0]
        for ligne in scene.cx.execute(
            "select id from public.budget_operation where household_id = %s", (scene.f.a,)
        ).fetchall()
    }
    assert restantes == {du_foyer} and perso not in restantes


# ── L'export, les crochets ─────────────────────────────────────────────────────────────────────────────
def test_l_export_donne_les_operations_du_foyer_et_les_siennes_sans_cle(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    perso_sam, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(2)])
    perso_lea, _ = scene.branche(scene.f.lea, usage="personal", comptes=[compte(3)])
    du_foyer = operation(scene, scene.f.a, account_id=compte_unique(scene, joint))
    a_sam = operation(
        scene,
        scene.f.a,
        account_id=compte_unique(scene, perso_sam),
        scope="personal",
        owner_person_id=scene.f.sam,
    )
    a_lea = operation(
        scene,
        scene.f.a,
        account_id=compte_unique(scene, perso_lea),
        scope="personal",
        owner_person_id=scene.f.lea,
    )
    operation(scene, scene.f.a, account_id=compte_unique(scene, joint), state="history")
    scene.moi(scene.f.sam)
    export = scene.appel("select public.export_my_data()")
    assert {x["id"] for x in export["budget_operations"]} == {str(du_foyer), str(a_sam)}
    assert str(a_lea) not in str(export) and "dedupe_key" not in str(export)


def test_le_crochet_de_la_lecture_ne_fait_rien_et_n_est_a_personne(scene: Scene) -> None:
    for role in ROLES:
        droit = scene.un(
            "select has_function_privilege(%s, 'private.budget_apres_une_lecture(uuid, uuid, uuid[])',"
            " 'execute')",
            role,
        )
        assert droit == (False,), role
    assert scene.un(
        "select private.budget_apres_une_lecture(%s, %s, %s::uuid[])", scene.f.a, uuid4(), [uuid4()]
    ) == ("",)


def test_debrancher_garde_les_lectures_sans_leur_curseur_pour_le_quota(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    lecture(scene, connexion, cursor_enc=b"x" * 40, cursor_expires_at="2026-12-02T08:10:00Z", request_count=2)
    assert debranche(scene, scene.f.sam, connexion)["status"] == "ok"
    ligne = scene.un(
        "select request_count, cursor_enc, cursor_expires_at from public.budget_bank_read"
        " where connection_id = %s",
        connexion,
    )
    assert ligne == (2, None, None)


# ── Le dédoublonnage survit au compte ──────────────────────────────────────────────────────────────────
def test_une_operation_validee_sans_compte_garde_sa_cle_contre_une_relecture(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    cle = b"\xab" * 32
    operation(scene, scene.f.a, account_id=compte_unique(scene, connexion), state="validated", dedupe_key=cle)
    assert debranche(scene, scene.f.sam, connexion)["status"] == "ok"
    nouvelle, _ = scene.branche(scene.f.lea, comptes=[compte(7)])
    with pytest.raises(errors.UniqueViolation):
        operation(
            scene, scene.f.a, account_id=compte_unique(scene, nouvelle), state="to_tell", dedupe_key=cle
        )


def test_la_cle_se_partage_entre_foyers_et_entre_perimetres_sans_collision(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    perso, _ = scene.branche(scene.f.lea, usage="personal", comptes=[compte(2)])
    cle = b"\xcd" * 32
    operation(scene, scene.f.a, account_id=compte_unique(scene, joint), dedupe_key=cle)
    operation(
        scene, scene.f.a, account_id=compte_unique(scene, perso), scope="personal",
        owner_person_id=scene.f.lea, dedupe_key=cle,
    )  # fmt: skip
    operation(scene, scene.f.b, dedupe_key=cle)
    with pytest.raises(errors.UniqueViolation):
        operation(
            scene, scene.f.a, account_id=compte_unique(scene, perso), scope="personal",
            owner_person_id=scene.f.lea, dedupe_key=cle,
        )  # fmt: skip


def test_un_solde_ne_change_pas_de_compte_vers_un_perso(scene: Scene) -> None:
    joint, _ = scene.branche(scene.f.sam)
    perso, _ = scene.branche(scene.f.lea, usage="personal", comptes=[compte(2)])
    solde(scene, compte_unique(scene, joint))
    with pytest.raises(errors.CheckViolation):
        scene.cx.execute("update public.budget_balance set account_id = %s", (compte_unique(scene, perso),))


# ── Renouveler : les comptes laissés ne gardent rien ──────────────────────────────────────────────────
def test_renouveler_un_perso_efface_ce_que_le_compte_laisse_avait_lu(scene: Scene) -> None:
    suivi, laisse = "aa" * 32, "bb" * 32
    ancienne, _ = scene.branche(
        scene.f.sam, usage="personal", comptes=[compte(0, empreinte=suivi), compte(1, empreinte=laisse)]
    )
    compte_laisse = [row[0] for row in scene.comptes_de(ancienne)][1]
    operation(
        scene, scene.f.a, account_id=compte_laisse, scope="personal", owner_person_id=scene.f.sam,
        state="proposed", label="EPARGNE",
    )  # fmt: skip
    _, nouvelle, candidats = scene.accorde(
        scene.f.sam, usage="personal", but="renew", remplace=ancienne, comptes=[compte(4, empreinte=suivi)]
    )
    assert scene.choisit(scene.f.sam, nouvelle, candidats, confirmation="confirm_personal")["status"] == "ok"
    assert (
        nombre(scene, "select count(*) from public.budget_operation where household_id = %s", scene.f.a) == 0
    )
    assert scene.comptes_de(ancienne) == []
    scene.moi(scene.f.lea)
    assert scene.cx.execute("select count(*) from public.budget_operation").fetchone() == (0,)


@pytest.mark.parametrize(
    ("but", "banque"), [("renew", "Caisse d'exemple 01"), ("change_bank", "Caisse d'exemple 02")]
)
def test_remplacer_un_joint_garde_les_validees_sans_compte_et_efface_le_reste(
    scene: Scene, but: str, banque: str
) -> None:
    ancienne, _ = scene.branche(scene.f.sam, comptes=[compte(0, empreinte="bb" * 32)])
    laisse = compte_unique(scene, ancienne)
    validee = operation(scene, scene.f.a, account_id=laisse, state="validated")
    operation(scene, scene.f.a, account_id=laisse, state="to_tell")
    solde(scene, laisse)
    _, nouvelle, candidats = scene.accorde(
        scene.f.sam, but=but, remplace=ancienne, banque=banque, comptes=[compte(4, empreinte="aa" * 32)]
    )
    assert scene.choisit(scene.f.sam, nouvelle, candidats)["status"] == "ok"
    assert scene.cx.execute("select id, account_id from public.budget_operation").fetchall() == [
        (validee, None)
    ]
    assert nombre(scene, "select count(*) from public.budget_balance where account_id = %s", laisse) == 0
    assert scene.comptes_de(ancienne) == []
