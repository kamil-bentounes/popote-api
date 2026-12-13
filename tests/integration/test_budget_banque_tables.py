"""Les tables de la banque (0172) : lecture du foyer, aucun secret, écriture fermée, gardes, index."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_foyers import Ligne, comme
from _connexions import DSN_API, DSN_INTERNAL, connecte
from _fabrique import Fabrique
from psycopg import Connection, errors, sql

pytestmark = pytest.mark.integration

TABLES = ("connection", "account", "secret", "authorization", "closure")
SANS_DROIT = ("secret", "authorization", "closure")
EMPREINTE = b"\x01" * 32


@dataclass
class Monde:
    admin: Connection[Ligne]
    foyer: UUID
    autre_foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID


@pytest.fixture
def monde(fabrique: Fabrique) -> Monde:
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    return Monde(
        fabrique.admin,
        foyer,
        autre,
        fabrique.personne(foyer).id,
        fabrique.personne(foyer).id,
        fabrique.personne(autre).id,
    )


def connexion(
    monde: Monde, donneur: UUID | None, *, usage: str = "joint", etat: str = "connected", **colonnes: Any
) -> UUID:
    valeurs: dict[str, Any] = {
        "id": uuid4(), "household_id": monde.foyer, "granted_by": donneur, "account_use": usage,
        "aspsp_name": "Caisse d'exemple 01", "aspsp_country": "FR", "state": etat,
        "revoked_at": "2026-12-01T00:00:00Z" if etat == "revoked" else None,
    }  # fmt: skip
    valeurs.update(colonnes)
    texte = sql.SQL("insert into public.budget_bank_connection ({}) values ({})").format(
        sql.SQL(", ").join(sql.Identifier(nom) for nom in valeurs),
        sql.SQL(", ").join(sql.Placeholder() * len(valeurs)),
    )
    monde.admin.execute(texte, list(valeurs.values()))
    return UUID(str(valeurs["id"]))


def compte(
    monde: Monde,
    connexion_id: UUID,
    ordinal: int,
    *,
    usage: str = "joint",
    titulaire: UUID | None = None,
    **colonnes: Any,
) -> UUID:
    valeurs: dict[str, Any] = {
        "id": uuid4(), "connection_id": connexion_id, "account_use": usage, "owner_person_id": titulaire,
        "ordinal": ordinal, "last4": "0189", "identity_hmac": bytes([ordinal + 1]) * 32,
        "kind": "CACC", "chosen": False,
    }  # fmt: skip
    valeurs.update(colonnes)
    texte = sql.SQL("insert into public.budget_bank_account ({}) values ({})").format(
        sql.SQL(", ").join(sql.Identifier(nom) for nom in valeurs),
        sql.SQL(", ").join(sql.Placeholder() * len(valeurs)),
    )
    monde.admin.execute(texte, list(valeurs.values()))
    return UUID(str(valeurs["id"]))


def secret(monde: Monde, connexion_id: UUID) -> None:
    monde.admin.execute(
        "insert into public.budget_bank_secret (connection_id, key_id, session_enc) values (%s, 1, %s)",
        (connexion_id, b"chiffre"),
    )


# ── la lecture ────────────────────────────────────────────────────────────────────────────────────────


def test_lea_lit_la_connexion_de_sam_mais_ni_son_secret_ni_ses_comptes_proposes(monde: Monde) -> None:
    c = connexion(monde, monde.sam)
    choisi = compte(monde, c, 0, chosen=True, uid_enc=b"u", uid_key_id=1)
    propose = compte(monde, c, 1)
    secret(monde, c)
    with comme(monde.admin, monde.lea, role="authenticated") as curseur:
        lignes = curseur.execute(
            "select id, state, aspsp_name, valid_until from public.budget_bank_connection"
        ).fetchall()
        assert [ligne[0] for ligne in lignes] == [c]
        assert lignes[0][1:3] == ("connected", "Caisse d'exemple 01")
        assert {
            ligne[0] for ligne in curseur.execute("select id from public.budget_bank_account").fetchall()
        } == {choisi}
        with pytest.raises(errors.InsufficientPrivilege):
            curseur.execute("select 1 from public.budget_bank_secret")
    with comme(monde.admin, monde.sam, role="authenticated") as curseur:
        vus = {ligne[0] for ligne in curseur.execute("select id from public.budget_bank_account").fetchall()}
        assert vus == {choisi, propose}


def test_un_autre_foyer_ne_voit_rien(monde: Monde) -> None:
    c = connexion(monde, monde.sam)
    compte(monde, c, 0, chosen=True)
    with comme(monde.admin, monde.eve, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_bank_connection").fetchone() == (0,)
        assert curseur.execute("select count(*) from public.budget_bank_account").fetchone() == (0,)


def test_un_compte_propose_a_sam_n_est_vu_que_de_sam_meme_dans_son_foyer(monde: Monde) -> None:
    c = connexion(monde, monde.lea, usage="personal", etat="choosing_account")
    compte(monde, c, 0, usage="personal", titulaire=monde.lea)
    with comme(monde.admin, monde.sam, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_bank_account").fetchone() == (0,)
    with comme(monde.admin, monde.lea, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_bank_account").fetchone() == (1,)


def instructions_sur(table: str) -> list[sql.Composed]:
    nom = sql.Identifier(f"budget_bank_{table}")
    colonne, valeur = {
        "authorization": ("state", "'expired'"),
        "connection": ("aspsp_name", "'x'"),
        "account": ("last4", "'ZZZZ'"),
    }.get(table, ("key_id", "1"))
    return [
        sql.SQL("select 1 from public.{}").format(nom),
        sql.SQL("delete from public.{}").format(nom),
        sql.SQL("update public.{} set {} = " + valeur).format(nom, sql.Identifier(colonne)),  # noqa: S608
    ]


@pytest.mark.parametrize("table", ["secret", "authorization", "closure"])
@pytest.mark.parametrize("role", ["authenticated", "anon", "service_role"])
def test_les_trois_tables_sans_droit_ne_se_lisent_ni_ne_s_ecrivent_par_ces_roles(
    monde: Monde, table: str, role: str
) -> None:
    for instruction in instructions_sur(table):
        with pytest.raises(errors.InsufficientPrivilege), comme(monde.admin, monde.sam, role=role) as curseur:
            curseur.execute(instruction)


@pytest.mark.parametrize("table", ["secret", "authorization", "closure", "connection", "account"])
@pytest.mark.parametrize("dsn", [DSN_API, DSN_INTERNAL], ids=["popote_api", "popote_internal"])
def test_les_roles_de_l_application_n_ont_aucun_droit_sur_les_tables(dsn: str, table: str) -> None:
    for instruction in instructions_sur(table):
        with connecte(dsn) as cx, pytest.raises(errors.InsufficientPrivilege):
            cx.execute(instruction)


def test_les_droits_exacts_de_chaque_table(monde: Monde) -> None:
    lignes = monde.admin.execute(
        """select c.relname, r.rolname, p.privilege
             from pg_class c
             join pg_namespace n on n.oid = c.relnamespace and n.nspname = 'public'
             cross join (select rolname from pg_roles
                          where rolname in ('anon', 'authenticated', 'service_role',
                                            'popote_api', 'popote_internal')) r
             cross join (values ('select'), ('insert'), ('update'), ('delete'), ('truncate'), ('references'),
                                ('trigger')) p(privilege)
            where c.relname like 'budget\\_bank\\_%%' and c.relkind = 'r'
              and has_table_privilege(r.rolname, c.oid, p.privilege)"""
    ).fetchall()
    assert set(lignes) == {("budget_bank_connection", "authenticated", "select")}


COLONNES_LUES = {
    "id",
    "connection_id",
    "account_use",
    "owner_person_id",
    "ordinal",
    "last4",
    "kind",
    "chosen",
}


def test_un_membre_ne_lit_ni_l_identite_ni_l_uid_d_un_compte(monde: Monde) -> None:
    c = connexion(monde, monde.sam)
    compte(monde, c, 0, chosen=True, uid_enc=b"u", uid_key_id=1)
    colonnes = monde.admin.execute(
        "select a.attname from pg_attribute a where a.attrelid = 'public.budget_bank_account'::regclass"
        " and a.attnum > 0 and not a.attisdropped"
    ).fetchall()
    for (colonne,) in colonnes:
        droit = monde.admin.execute(
            "select has_column_privilege('authenticated', 'public.budget_bank_account', %s, 'select')",
            (colonne,),
        ).fetchone()
        assert droit == (colonne in COLONNES_LUES,), colonne
    for cachee in ("uid_enc", "identity_hmac", "uid_key_id"):
        with (
            pytest.raises(errors.InsufficientPrivilege),
            comme(monde.admin, monde.lea, role="authenticated") as curseur,
        ):
            curseur.execute(
                sql.SQL("select {} from public.budget_bank_account").format(sql.Identifier(cachee))
            )


def test_les_tables_ont_la_securite_de_ligne_activee_et_forcee(monde: Monde) -> None:
    lignes = monde.admin.execute(
        "select relname, relrowsecurity, relforcerowsecurity from pg_class"
        " where relname like 'budget\\_bank\\_%%' and relkind = 'r'"
    ).fetchall()
    assert {ligne[0] for ligne in lignes} == {f"budget_bank_{t}" for t in (*TABLES, "read")}
    assert all(ligne[1] and ligne[2] for ligne in lignes)


def test_aucune_politique_n_ecrit_et_les_autres_tables_n_en_ont_aucune(monde: Monde) -> None:
    lignes = monde.admin.execute(
        "select tablename, cmd from pg_policies where tablename like 'budget\\_bank\\_%%'"
    ).fetchall()
    assert set(lignes) == {
        ("budget_bank_connection", "SELECT"),
        ("budget_bank_account", "SELECT"),
        ("budget_bank_read", "SELECT"),
    }


@pytest.mark.parametrize(
    "ecriture",
    [
        "insert into public.budget_bank_connection"
        " (id, household_id, account_use, aspsp_name, aspsp_country, state)"
        " values (gen_random_uuid(), gen_random_uuid(), 'joint', 'x', 'FR', 'reading')",
        "update public.budget_bank_connection set aspsp_name = 'y'",
        "delete from public.budget_bank_connection",
        "update public.budget_bank_account set last4 = 'ZZZZ'",
        "delete from public.budget_bank_account",
    ],
)
def test_aucune_ecriture_directe_pour_un_membre_ni_pour_le_service(monde: Monde, ecriture: str) -> None:
    c = connexion(monde, monde.sam)
    compte(monde, c, 0, chosen=True)
    for role in ("authenticated", "service_role"):
        with pytest.raises(errors.InsufficientPrivilege), comme(monde.admin, monde.sam, role=role) as curseur:
            curseur.execute(ecriture)


# ── les gardes ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "colonne, valeur",
    [
        (
            "household_id",
            "(select id from public.household where id <> budget_bank_connection.household_id limit 1)",
        ),
        ("aspsp_name", "'Autre'"),
        ("aspsp_country", "'DE'"),
        ("account_use", "'personal'"),
        ("created_at", "now() + interval '1 day'"),
        ("id", "gen_random_uuid()"),
    ],
)
def test_ce_qui_ne_change_jamais_dans_une_connexion(monde: Monde, colonne: str, valeur: str) -> None:
    c = connexion(monde, monde.sam)
    with (
        pytest.raises(errors.CheckViolation, match="connexion_figee"),
        comme(monde.admin, None) as curseur,
    ):
        curseur.execute(
            sql.SQL("update public.budget_bank_connection set {} = " + valeur + " where id = %s").format(  # noqa: S608
                sql.Identifier(colonne)
            ),
            (c,),
        )


def test_le_donneur_ne_passe_qu_a_nul_et_la_version_ne_saute_pas(monde: Monde) -> None:
    c = connexion(monde, monde.sam)
    with pytest.raises(errors.CheckViolation), comme(monde.admin, None) as curseur:
        curseur.execute(
            "update public.budget_bank_connection set granted_by = %s where id = %s", (monde.lea, c)
        )
    with pytest.raises(errors.CheckViolation), comme(monde.admin, None) as curseur:
        curseur.execute("update public.budget_bank_connection set version = 3 where id = %s", (c,))
    with comme(monde.admin, None) as curseur:
        curseur.execute(
            "update public.budget_bank_connection set version = 2, granted_by = null where id = %s", (c,)
        )
        assert curseur.execute(
            "select version, granted_by from public.budget_bank_connection where id = %s", (c,)
        ).fetchone() == (2, None)


def test_un_depart_coupe_le_donneur_sans_toucher_la_version(monde: Monde, fabrique: Fabrique) -> None:
    c = connexion(monde, monde.lea)
    fabrique.admin.execute("delete from public.user_profile where id = %s", (monde.lea,))
    assert monde.admin.execute(
        "select granted_by, version from public.budget_bank_connection where id = %s", (c,)
    ).fetchone() == (None, 1)


@pytest.mark.parametrize(
    "depart, arrivee, permis",
    [
        ("choosing_account", "reading", True),
        ("choosing_account", "revoked", True),
        ("choosing_account", "expired", True),
        ("choosing_account", "connected", False),
        ("reading", "connected", True),
        ("reading", "unreachable", True),
        ("reading", "choosing_account", False),
        ("connected", "unreachable", True),
        ("unreachable", "connected", True),
        ("connected", "reading", False),
        ("connected", "revoked", True),
        ("unreachable", "expired", True),
        ("revoked", "connected", False),
        ("revoked", "reading", False),
        ("expired", "connected", False),
        ("expired", "revoked", True),
        ("revoked", "expired", False),
    ],
)
def test_les_transitions_d_etat_sont_les_seules_ecrites(
    monde: Monde, depart: str, arrivee: str, permis: bool
) -> None:
    c = connexion(monde, monde.sam, etat=depart)
    revocation = "now()" if arrivee == "revoked" else "null"
    texte = sql.SQL(
        "update public.budget_bank_connection set state = %s, revoked_at = "  # noqa: S608
        + revocation
        + " where id = %s"
    )
    if permis:
        with comme(monde.admin, None) as curseur:
            curseur.execute(texte, (arrivee, c))
    else:
        with pytest.raises(errors.CheckViolation), comme(monde.admin, None) as curseur:
            curseur.execute(texte, (arrivee, c))


def test_une_connexion_revoquee_a_une_date_et_une_autre_n_en_a_pas(monde: Monde) -> None:
    with pytest.raises(errors.CheckViolation), comme(monde.admin, None) as curseur:
        curseur.execute(
            "insert into public.budget_bank_connection"
            " (id, household_id, account_use, aspsp_name, aspsp_country, state)"
            " values (gen_random_uuid(), %s, 'joint', 'x', 'FR', 'revoked')",
            (monde.foyer,),
        )


# ── les index ─────────────────────────────────────────────────────────────────────────────────────────


def test_jamais_deux_joints_vivants_dans_un_foyer_mais_un_ancien_ne_gene_pas(monde: Monde) -> None:
    connexion(monde, monde.sam, etat="revoked")
    connexion(monde, monde.sam, etat="expired", revoked_at=None)
    vivante = connexion(monde, monde.sam, etat="reading")
    for etat in ("reading", "connected", "unreachable"):
        with pytest.raises(errors.UniqueViolation), comme(monde.admin, None):
            connexion(monde, monde.lea, etat=etat)
    assert vivante


def test_un_joint_dans_un_autre_foyer_ne_gene_pas(monde: Monde) -> None:
    connexion(monde, monde.sam)
    connexion(monde, monde.eve, household_id=monde.autre_foyer)


def test_le_perso_n_a_pas_de_plafond_par_foyer(monde: Monde) -> None:
    connexion(monde, monde.sam)
    for _ in range(3):
        connexion(monde, monde.sam, usage="personal")
    connexion(monde, monde.lea, usage="personal")


def test_une_candidate_par_personne_et_par_usage(monde: Monde) -> None:
    connexion(monde, monde.sam, etat="choosing_account")
    connexion(monde, monde.sam, usage="personal", etat="choosing_account")
    connexion(monde, monde.lea, etat="choosing_account")
    with pytest.raises(errors.UniqueViolation), comme(monde.admin, None):
        connexion(monde, monde.sam, etat="choosing_account")
    with pytest.raises(errors.UniqueViolation), comme(monde.admin, None):
        connexion(monde, monde.sam, usage="personal", etat="choosing_account")


def test_un_seul_compte_choisi_pour_un_joint_plusieurs_pour_un_perso(monde: Monde) -> None:
    joint = connexion(monde, monde.sam)
    compte(monde, joint, 0, chosen=True)
    compte(monde, joint, 1)
    with pytest.raises(errors.UniqueViolation), comme(monde.admin, None):
        compte(monde, joint, 2, chosen=True)
    perso = connexion(monde, monde.sam, usage="personal")
    for ordinal in range(3):
        compte(monde, perso, ordinal, usage="personal", titulaire=monde.sam, chosen=True)


def test_un_compte_prend_l_usage_de_sa_connexion_et_un_titulaire_si_perso(monde: Monde) -> None:
    joint = connexion(monde, monde.sam)
    perso = connexion(monde, monde.sam, usage="personal")
    with pytest.raises(errors.ForeignKeyViolation), comme(monde.admin, None):
        compte(monde, joint, 0, usage="personal", titulaire=monde.sam)
    with pytest.raises(errors.ForeignKeyViolation), comme(monde.admin, None):
        compte(monde, perso, 0, usage="joint")
    with pytest.raises(errors.CheckViolation), comme(monde.admin, None):
        compte(monde, perso, 0, usage="personal", titulaire=None)
    with pytest.raises(errors.CheckViolation), comme(monde.admin, None):
        compte(monde, joint, 0, titulaire=monde.sam)


def test_un_compte_ne_se_repete_ni_par_rang_ni_par_identite(monde: Monde) -> None:
    c = connexion(monde, monde.sam)
    compte(monde, c, 0)
    with pytest.raises(errors.UniqueViolation), comme(monde.admin, None):
        compte(monde, c, 0, identity_hmac=b"\x09" * 32)
    with pytest.raises(errors.UniqueViolation), comme(monde.admin, None):
        compte(monde, c, 1, identity_hmac=bytes([1]) * 32)


@pytest.mark.parametrize(
    "colonnes",
    [
        {"last4": "abc"},
        {"last4": "12345"},
        {"last4": "12 4"},
        {"identity_hmac": b"\x01" * 31},
        {"kind": "PRET"},
    ],
)
def test_les_formes_d_un_compte(monde: Monde, colonnes: dict[str, Any]) -> None:
    c = connexion(monde, monde.sam)
    with pytest.raises(errors.CheckViolation), comme(monde.admin, None):
        compte(monde, c, 0, **colonnes)


def test_un_uid_chiffre_va_avec_sa_cle_et_seulement_pour_un_compte_choisi(monde: Monde) -> None:
    c = connexion(monde, monde.sam)
    with pytest.raises(errors.CheckViolation), comme(monde.admin, None):
        compte(monde, c, 0, chosen=True, uid_enc=b"u")
    with pytest.raises(errors.CheckViolation), comme(monde.admin, None):
        compte(monde, c, 0, chosen=False, uid_enc=b"u", uid_key_id=1)
    compte(monde, c, 0, chosen=True, uid_enc=b"u", uid_key_id=1)


def test_un_compte_garde_son_identite_son_titulaire_et_son_choix(monde: Monde) -> None:
    perso = connexion(monde, monde.sam, usage="personal")
    a = compte(monde, perso, 0, usage="personal", titulaire=monde.sam, chosen=True)
    for modification in (
        "last4 = 'ZZZZ'", "kind = 'SVGS'", "identity_hmac = '\\x" + "00" * 32 + "'", "account_use = 'joint'",
        "owner_person_id = '" + str(monde.lea) + "'", "chosen = false",
    ):  # fmt: skip
        with (
            pytest.raises(errors.CheckViolation, match=r"compte_fige|titulaire_fige|compte_choisi_fige"),
            comme(monde.admin, None) as curseur,
        ):
            curseur.execute(
                sql.SQL("update public.budget_bank_account set " + modification + " where id = %s"),  # noqa: S608
                (a,),
            )


def test_un_compte_se_rattache_a_une_autre_connexion_du_meme_usage(monde: Monde) -> None:
    ancienne = connexion(monde, monde.sam, usage="personal", etat="revoked")
    nouvelle = connexion(monde, monde.sam, usage="personal", etat="reading")
    a = compte(monde, ancienne, 0, usage="personal", titulaire=monde.sam, chosen=True)
    with comme(monde.admin, None) as curseur:
        curseur.execute(
            "update public.budget_bank_account set connection_id = %s where id = %s", (nouvelle, a)
        )
    joint = connexion(monde, monde.sam, etat="expired", revoked_at=None)
    with pytest.raises(errors.ForeignKeyViolation), comme(monde.admin, None) as curseur:
        curseur.execute("update public.budget_bank_account set connection_id = %s where id = %s", (joint, a))


def test_un_compte_ne_se_rattache_pas_a_la_connexion_d_un_autre_foyer_ni_d_une_autre_personne(
    monde: Monde,
) -> None:
    perso = connexion(monde, monde.sam, usage="personal")
    a = compte(monde, perso, 0, usage="personal", titulaire=monde.sam, chosen=True)
    d_eve = UUID(
        str(monde.admin.execute("select gen_random_uuid()").fetchone()[0])  # type: ignore[index]
    )
    monde.admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state) values (%s, %s, %s, 'personal', 'Caisse', 'FR', 'reading')",
        (d_eve, monde.autre_foyer, monde.eve),
    )
    de_lea = connexion(monde, monde.lea, usage="personal")
    for cible in (d_eve, de_lea):
        with (
            pytest.raises(errors.CheckViolation, match="rattachement_interdit"),
            comme(monde.admin, None) as cx,
        ):
            cx.execute("update public.budget_bank_account set connection_id = %s where id = %s", (cible, a))


def test_les_personnes_d_une_ligne_sont_du_foyer_de_la_ligne(monde: Monde) -> None:
    with pytest.raises(errors.CheckViolation, match="donneur_hors_foyer"), comme(monde.admin, None):
        connexion(monde, monde.eve)
    with pytest.raises(errors.CheckViolation, match="personne_hors_foyer"), comme(monde.admin, None):
        demande(monde, monde.eve)
    perso = connexion(monde, monde.sam, usage="personal")
    with pytest.raises(errors.CheckViolation, match="titulaire_hors_connexion"), comme(monde.admin, None):
        compte(monde, perso, 0, usage="personal", titulaire=monde.eve)
    with pytest.raises(errors.CheckViolation, match="titulaire_hors_connexion"), comme(monde.admin, None):
        compte(monde, perso, 0, usage="personal", titulaire=monde.lea)


def test_la_date_de_revocation_ne_se_reecrit_pas(monde: Monde) -> None:
    c = connexion(monde, monde.sam, etat="revoked")
    with pytest.raises(errors.CheckViolation, match="revocation_figee"), comme(monde.admin, None) as curseur:
        curseur.execute(
            "update public.budget_bank_connection set revoked_at = '2000-01-01' where id = %s", (c,)
        )


# ── les cascades ──────────────────────────────────────────────────────────────────────────────────────


def test_le_depart_du_foyer_efface_tout_et_celui_d_un_titulaire_ses_comptes(
    monde: Monde, fabrique: Fabrique
) -> None:
    perso = connexion(monde, monde.lea, usage="personal")
    compte(monde, perso, 0, usage="personal", titulaire=monde.lea, chosen=True)
    secret(monde, perso)
    fabrique.admin.execute("delete from public.user_profile where id = %s", (monde.lea,))
    assert monde.admin.execute(
        "select count(*) from public.budget_bank_account where connection_id = %s", (perso,)
    ).fetchone() == (0,)
    assert monde.admin.execute(
        "select count(*) from public.budget_bank_secret where connection_id = %s", (perso,)
    ).fetchone() == (1,)
    monde.admin.execute("delete from public.household where id = %s", (monde.foyer,))
    assert monde.admin.execute(
        "select count(*) from public.budget_bank_connection where household_id = %s", (monde.foyer,)
    ).fetchone() == (0,)
    assert monde.admin.execute(
        "select count(*) from public.budget_bank_secret where connection_id = %s", (perso,)
    ).fetchone() == (0,)


def demande(
    monde: Monde, personne: UUID, *, usage: str = "joint", etat: str = "pending", **colonnes: Any
) -> UUID:
    valeurs: dict[str, Any] = {
        "id": uuid4(), "household_id": monde.foyer, "person_id": personne, "account_use": usage,
        "purpose": "new",
        "aspsp_name": "Caisse d'exemple 01", "aspsp_country": "FR", "secret_hash": EMPREINTE,
        "membership_at": "2026-01-01T00:00:00Z", "state": etat, "expires_at": "2026-12-02T00:15:00Z",
        "created_at": "2026-12-02T00:00:00Z",
        "consumed_at": "2026-12-02T00:01:00Z" if etat in ("consumed", "refused", "no_accounts") else None,
        "lease_until": "2026-12-02T00:01:00Z" if etat == "exchanging" else None,
    }  # fmt: skip
    valeurs.update(colonnes)
    texte = sql.SQL("insert into public.budget_bank_authorization ({}) values ({})").format(
        sql.SQL(", ").join(sql.Identifier(nom) for nom in valeurs),
        sql.SQL(", ").join(sql.Placeholder() * len(valeurs)),
    )
    monde.admin.execute(texte, list(valeurs.values()))
    return UUID(str(valeurs["id"]))


def test_jamais_deux_demandes_vivantes_pour_le_joint_une_par_personne_pour_le_perso(monde: Monde) -> None:
    demande(monde, monde.sam, etat="consumed")
    demande(monde, monde.sam, etat="refused")
    demande(monde, monde.sam)
    for etat in ("pending", "exchanging"):
        with pytest.raises(errors.UniqueViolation), comme(monde.admin, None):
            demande(monde, monde.lea, etat=etat)
    demande(monde, monde.sam, usage="personal")
    demande(monde, monde.lea, usage="personal")
    with pytest.raises(errors.UniqueViolation), comme(monde.admin, None):
        demande(monde, monde.sam, usage="personal", etat="exchanging")


@pytest.mark.parametrize(
    "colonnes",
    [
        {"usage": "personal", "purpose": "take_over"},
        {"secret_hash": b"\x01" * 31},
        {"purpose": "autre"},
        {"aspsp_country": "fr"},
        {"etat": "inconnu"},
        {"etat": "exchanging", "lease_until": None},
        {"etat": "pending", "lease_until": "2026-12-02T00:01:00Z"},
        {"etat": "consumed", "consumed_at": None},
        {"etat": "pending", "consumed_at": "2026-12-02T00:01:00Z"},
        {"expires_at": "2026-12-01T23:59:00Z"},
    ],
)
def test_les_formes_d_une_demande(monde: Monde, colonnes: dict[str, Any]) -> None:
    with pytest.raises((errors.CheckViolation, errors.NotNullViolation)), comme(monde.admin, None):
        demande(monde, monde.sam, **colonnes)


def test_l_export_de_la_personne_connait_les_consentements_sans_secret(monde: Monde) -> None:
    c = connexion(monde, monde.sam)
    compte(monde, c, 0, chosen=True, uid_enc=b"u", uid_key_id=1)
    secret(monde, c)
    demande(monde, monde.sam)
    with comme(monde.admin, monde.lea, role="authenticated") as curseur:
        ligne = curseur.execute("select public.export_my_data()").fetchone()
    assert ligne is not None
    export = ligne[0]
    assert [x["id"] for x in export["budget_bank_connections"]] == [str(c)]
    assert len(export["budget_bank_authorizations"]) == 1
    texte = str(export)
    assert "secret_hash" not in texte and "session_enc" not in texte and "uid_enc" not in texte
