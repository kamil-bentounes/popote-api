"""Le registre de l'effacement des réglages (0290, GM0, E-A6). La surface de `private` : `test_surface.py`."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import psycopg
import pytest
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre
from psycopg import errors

pytestmark = [pytest.mark.integration, pytest.mark.serie("crée des tables et lit tout leur contenu")]

Admin = psycopg.Connection[tuple[object, ...]]


@contextmanager
def puis_annule(admin: Admin) -> Iterator[None]:
    """Une transaction défaite à la sortie : la table d'essai et son inscription ne survivent pas au test."""
    with admin.transaction(force_rollback=True):
        yield


def table_d_essai(admin: Admin) -> None:
    """Deux tables inscrites, dont une colonne de personne laissée hors du registre."""
    admin.execute("create table public.essai_reglage (person_id uuid, note text)")
    admin.execute("create table public.essai_geste (author_id uuid, witness_id uuid)")
    admin.execute("select private.inscrit_a_efface('public.essai_reglage', 'person_id')")
    admin.execute("select private.inscrit_a_efface('public.essai_geste', 'author_id')")


def lignes(admin: Admin) -> list[tuple[object, ...]]:
    return [
        *admin.execute("select 'reglage', person_id, null from public.essai_reglage").fetchall(),
        *admin.execute("select 'geste', author_id, witness_id from public.essai_geste").fetchall(),
    ]


def efface_mes_donnees(admin: Admin, personne: UUID) -> None:
    en_tant_que(admin, personne)
    admin.execute("select public.efface_mes_donnees()")
    admin.execute("reset role")


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


# ── Le registre ─────────────────────────────────────────────────────────────


def test_le_crochet_efface_la_personne_dans_chaque_table_inscrite_et_rien_d_autre(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    admin = fabrique.admin
    with puis_annule(admin):
        table_d_essai(admin)
        admin.execute(
            "insert into public.essai_reglage values (%(sam)s, 'a'), (%(sam)s, 'b'), (%(lea)s, 'c')",
            {"sam": sam.id, "lea": lea.id},
        )
        admin.execute(
            "insert into public.essai_geste values (%(sam)s, %(lea)s), (%(lea)s, %(sam)s)",
            {"sam": sam.id, "lea": lea.id},
        )
        admin.execute("select private.efface_les_donnees_reglages(%s)", (sam.id,))
        # Sam témoin d'un geste de Léa : la colonne n'est pas inscrite, la ligne est à Léa.
        assert sorted(lignes(admin), key=str) == sorted(
            [("reglage", lea.id, None), ("geste", lea.id, sam.id)], key=str
        )


def test_une_inscription_rejouee_ne_s_ajoute_pas(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    with puis_annule(admin):
        table_d_essai(admin)
        admin.execute("select private.inscrit_a_efface('public.essai_reglage', 'person_id')")
        assert (
            nombre(
                admin,
                "select count(*) from private.efface_registre where tab = %s::regclass",
                "public.essai_reglage",
            )
            == 1
        )


@pytest.mark.parametrize(
    ("objet", "colonne", "erreur"),
    [
        ("public.essai_reglage", "absente", errors.UndefinedColumn),
        ("public.essai_reglage", "note", errors.DatatypeMismatch),
        ("public.essai_vue", "person_id", errors.WrongObjectType),
    ],
)
def test_une_inscription_qui_ne_designe_pas_une_colonne_de_personne_est_refusee(
    fabrique: Fabrique, objet: str, colonne: str, erreur: type[psycopg.Error]
) -> None:
    admin = fabrique.admin
    with puis_annule(admin):
        admin.execute("create table public.essai_reglage (person_id uuid, note text)")
        admin.execute("create view public.essai_vue as select person_id from public.essai_reglage")
        with pytest.raises(erreur), admin.transaction():
            admin.execute("select private.inscrit_a_efface(%s::regclass, %s)", (objet, colonne))
        assert (
            nombre(admin, "select count(*) from private.efface_registre where tab = %s::regclass", objet) == 0
        )


def test_chaque_inscription_designe_une_colonne_uuid_qui_existe(fabrique: Fabrique) -> None:
    # Une colonne renommée ou une table retirée sans désinscription ferait échouer tout effacement de compte.
    assert (
        fabrique.admin.execute(
            "select r.tab::text, r.col from private.efface_registre r"
            " where not exists (select 1 from pg_attribute a where a.attrelid = r.tab and a.attname = r.col"
            "   and a.atttypid = 'uuid'::regtype and a.attnum > 0 and not a.attisdropped)"
        ).fetchall()
        == []
    )


# ── L'effacement du compte ──────────────────────────────────────────────────


def test_l_effacement_du_compte_vide_les_tables_inscrites_avant_celui_d_auth(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    admin = fabrique.admin
    with puis_annule(admin):
        table_d_essai(admin)
        admin.execute("insert into public.essai_reglage values (%s, 'a'), (%s, 'b')", (sam.id, lea.id))
        efface_mes_donnees(admin, sam.id)
        # Le compte Auth est encore là (sa suppression vient après, par l'API, et peut échouer) : la cascade
        # depuis `auth.users` n'a rien fait, le crochet a tout fait.
        assert nombre(admin, "select count(*) from auth.users where id = %s", sam.id) == 1
        assert lignes(admin) == [("reglage", lea.id, None)]


def test_l_effacement_du_compte_marche_sans_le_crochet(fabrique: Fabrique, sam: Personne) -> None:
    admin = fabrique.admin
    with puis_annule(admin):
        admin.execute("drop function private.efface_les_donnees_reglages(uuid)")
        efface_mes_donnees(admin, sam.id)
        assert (
            nombre(admin, "select count(*) from public.compte_a_supprimer where person_id = %s", sam.id) == 1
        )
