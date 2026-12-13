"""Condition revérifiée à l'envoi, paramètres du texte, arrivée dans le foyer (G12, migration 0297).

Les cas qui inscrivent un type ou créent une fonction le font dans une transaction annulée à la fin :
la base de test est partagée.
"""

import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN, DSN_API, connecte
from _fabrique import Fabrique, Personne
from psycopg import errors

from popote_api.push.types import DEFINITIONS

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("inscrit des conditions au registre commun des pushs"),
]

LOT = "Z" * 87
AUTH = "A" * 22
ROLES = ("anon", "authenticated", "service_role", "popote_api", "popote_internal")
ARRIVEE = "household_member_joined"
CONDITION_DE_TEST = """
    create function private.push_condition_test(p_person uuid, p_dedupe_key text) returns boolean
    language sql stable set search_path = '' as $$ select p_dedupe_key = 'condition:' || p_person::text $$
"""


@pytest.fixture
def essai() -> Iterator[psycopg.Connection[Any]]:
    """Une connexion d'administration dont tout est annulé à la fin."""
    with connecte(DSN_ADMIN) as cx:
        yield cx
        cx.rollback()


def abonne(fabrique: Fabrique, personne: Personne) -> UUID:
    session = fabrique.session(personne.id)
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne.id), "role": "authenticated"}),),
        )
        ligne = cx.execute(
            "select id from public.enregistre_mon_abonnement_push(%s, %s, %s, %s)",
            (f"https://push.example.test/send/{uuid4().hex}", LOT, AUTH, session.id),
        ).fetchone()
        cx.commit()
    assert ligne is not None
    return UUID(str(ligne[0]))


def ligne_en_file(cx: psycopg.Connection[Any], kind: str, personne: Personne, cle: str | None) -> UUID:
    ligne = cx.execute(
        """
        insert into public.push_outbox (subscription_id, person_id, kind, dedupe_key, deadline_at)
        select id, person_id, %s, %s, now() + interval '1 hour'
          from public.push_subscription where person_id = %s
        returning id
        """,
        (kind, cle, personne.id),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def valeur(cx: psycopg.Connection[Any], texte: str, *parametres: Any) -> Any:
    """Rendue dans la transaction de l'essai, seule à voir ses inscriptions ; les droits ont leur test."""
    ligne = cx.execute(texte, parametres).fetchone()
    assert ligne is not None
    return ligne[0]


def arrivees(fabrique: Fabrique, personne: Personne) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select dedupe_key, state, deadline_at - send_at from public.push_outbox"
        " where person_id = %s and kind = %s",
        (personne.id, ARRIVEE),
    ).fetchall()


def test_le_registre_garde_le_nom_canonique_de_la_fonction(essai: psycopg.Connection[Any]) -> None:
    essai.execute(CONDITION_DE_TEST)
    essai.execute(
        "insert into private.push_registre_sql (kind, condition_fn)"
        " values ('essai_condition', 'PRIVATE.Push_Condition_Test')"
    )

    ligne = essai.execute(
        "select condition_fn from private.push_registre_sql where kind = 'essai_condition'"
    ).fetchone()

    assert ligne == ("private.push_condition_test",)


def test_le_registre_refuse_un_nom_sans_schema_meme_si_le_chemin_de_l_appelant_le_trouve(
    essai: psycopg.Connection[Any],
) -> None:
    essai.execute(CONDITION_DE_TEST)
    essai.execute("set local search_path = private, public")

    with pytest.raises(errors.InvalidParameterValue):
        essai.execute(
            "insert into private.push_registre_sql (kind, condition_fn)"
            " values ('essai_court', 'push_condition_test')"
        )


@pytest.mark.parametrize(
    "nom",
    [
        "private.push_condition_absente",
        "private.push_condition_test(null, null); select 1; --",
        "pg_catalog.texteq",
    ],
    ids=["absente", "injection", "mauvaise_signature"],
)
@pytest.mark.parametrize("colonne", ["condition_fn", "parametres_fn"])
def test_le_registre_refuse_un_nom_qui_ne_designe_pas_une_fonction_inscriptible(
    nom: str, colonne: str, essai: psycopg.Connection[Any]
) -> None:
    with pytest.raises(errors.InvalidParameterValue):
        essai.execute(
            f"insert into private.push_registre_sql (kind, {colonne}) values ('essai_refus', %s)",  # noqa: S608
            (nom,),
        )


def test_le_registre_refuse_une_fonction_publique_de_meme_signature(essai: psycopg.Connection[Any]) -> None:
    essai.execute(CONDITION_DE_TEST.replace("private.", "public."))

    with pytest.raises(errors.InvalidParameterValue):
        essai.execute(
            "insert into private.push_registre_sql (kind, condition_fn)"
            " values ('essai_public', 'public.push_condition_test')"
        )


def test_le_registre_refuse_une_condition_qui_ne_rend_pas_un_booleen(essai: psycopg.Connection[Any]) -> None:
    essai.execute(
        "create function private.push_condition_texte(uuid, text) returns text"
        " language sql as $$ select 'oui' $$"
    )

    with pytest.raises(errors.InvalidParameterValue):
        essai.execute(
            "insert into private.push_registre_sql (kind, condition_fn)"
            " values ('essai_texte', 'private.push_condition_texte')"
        )


def test_le_registre_refuse_des_parametres_hors_jsonb(essai: psycopg.Connection[Any]) -> None:
    essai.execute(CONDITION_DE_TEST)

    with pytest.raises(errors.InvalidParameterValue):
        essai.execute(
            "insert into private.push_registre_sql (kind, parametres_fn)"
            " values ('essai_bool', 'private.push_condition_test')"
        )


def test_le_registre_valide_aussi_une_modification(essai: psycopg.Connection[Any]) -> None:
    essai.execute(CONDITION_DE_TEST)
    essai.execute(
        "insert into private.push_registre_sql (kind, condition_fn)"
        " values ('essai_modif', 'private.push_condition_test')"
    )

    with pytest.raises(errors.InvalidParameterValue):
        essai.execute(
            "update private.push_registre_sql set condition_fn = 'private.absente' where kind = 'essai_modif'"
        )


def test_la_condition_rend_la_valeur_de_la_fonction_inscrite_avec_la_personne_et_la_cle(
    fabrique: Fabrique, essai: psycopg.Connection[Any]
) -> None:
    personne = fabrique.personne(fabrique.foyer())
    abonne(fabrique, personne)
    essai.execute(CONDITION_DE_TEST)
    essai.execute(
        "insert into private.push_registre_sql (kind, condition_fn)"
        " values ('essai_condition', 'private.push_condition_test')"
    )
    vraie = ligne_en_file(essai, "essai_condition", personne, f"condition:{personne.id}")
    fausse = ligne_en_file(essai, "essai_condition", personne, "condition:autre")
    nulle = ligne_en_file(essai, "essai_condition", personne, None)

    assert valeur(essai, "select public.push_condition_vraie(%s)", vraie) is True
    assert valeur(essai, "select public.push_condition_vraie(%s)", fausse) is False
    assert valeur(essai, "select public.push_condition_vraie(%s)", nulle) is False


def test_un_type_sans_condition_est_toujours_vrai(fabrique: Fabrique, essai: psycopg.Connection[Any]) -> None:
    personne = fabrique.personne(fabrique.foyer())
    abonne(fabrique, personne)
    essai.execute("insert into private.push_registre_sql (kind) values ('essai_sans_condition')")
    inscrit = ligne_en_file(essai, "essai_sans_condition", personne, None)
    hors_registre = ligne_en_file(essai, "essai_hors_registre", personne, None)

    assert valeur(essai, "select public.push_condition_vraie(%s)", inscrit) is True
    assert valeur(essai, "select public.push_condition_vraie(%s)", hors_registre) is True


def test_une_ligne_inconnue_n_a_pas_sa_condition(essai: psycopg.Connection[Any]) -> None:
    assert valeur(essai, "select public.push_condition_vraie(%s)", uuid4()) is False


def parametres(fabrique: Fabrique, essai: psycopg.Connection[Any], rendus: dict[str, Any]) -> Any:
    personne = fabrique.personne(fabrique.foyer())
    abonne(fabrique, personne)
    essai.execute(
        "create or replace function private.push_parametres_test(uuid, text) returns jsonb language sql"
        f" as $$ select '{json.dumps(rendus).replace(chr(39), chr(39) * 2)}'::jsonb $$"
    )
    essai.execute(
        "insert into private.push_registre_sql (kind, parametres_fn)"
        " values ('essai_parametres', 'private.push_parametres_test') on conflict (kind) do nothing"
    )
    return valeur(
        essai, "select public.push_parametres(%s)", ligne_en_file(essai, "essai_parametres", personne, None)
    )


def test_les_parametres_ne_gardent_que_prenom_plat_et_jours(
    fabrique: Fabrique, essai: psycopg.Connection[Any]
) -> None:
    rendus = {"prenom": "Sam", "plat": "Gratin", "jours": 3, "montant": "12,50 €", "banque": "Banque"}

    assert parametres(fabrique, essai, rendus) == {"prenom": "Sam", "plat": "Gratin", "jours": 3}


def test_le_prenom_est_le_premier_mot_borne_a_quarante_signes(
    fabrique: Fabrique, essai: psycopg.Connection[Any]
) -> None:
    assert parametres(fabrique, essai, {"prenom": "  Léa\u202e Martin  "}) == {"prenom": "Léa"}
    assert parametres(fabrique, essai, {"prenom": "A" * 60}) == {"prenom": "A" * 40}


def test_le_plat_perd_ses_controles_et_est_borne_a_quatre_vingts_signes(
    fabrique: Fabrique, essai: psycopg.Connection[Any]
) -> None:
    assert parametres(fabrique, essai, {"plat": "Gra\ntin\u200b de\x07 pâtes"}) == {"plat": "Gratin de pâtes"}
    assert parametres(fabrique, essai, {"plat": "p" * 100}) == {"plat": "p" * 80}


@pytest.mark.parametrize("jours", [0, 8, 2.5, "3", True, None, -1])
def test_des_jours_hors_d_un_entier_de_un_a_sept_sont_retires(
    jours: Any, fabrique: Fabrique, essai: psycopg.Connection[Any]
) -> None:
    assert parametres(fabrique, essai, {"jours": jours}) == {}


@pytest.mark.parametrize(
    "rendus",
    [{"prenom": "   "}, {"plat": "\u200b\n"}, {"prenom": 12}, {"plat": ["Gratin"]}, [1, 2]],
    ids=["prenom_blanc", "plat_vide", "prenom_nombre", "plat_liste", "pas_un_objet"],
)
def test_une_valeur_vide_ou_d_un_autre_type_est_retiree(
    rendus: Any, fabrique: Fabrique, essai: psycopg.Connection[Any]
) -> None:
    assert parametres(fabrique, essai, rendus) == {}


def test_un_type_sans_parametres_rend_un_objet_vide_et_une_ligne_inconnue_rien(
    fabrique: Fabrique, essai: psycopg.Connection[Any]
) -> None:
    personne = fabrique.personne(fabrique.foyer())
    abonne(fabrique, personne)
    sans = ligne_en_file(essai, "essai_sans_parametres", personne, None)

    assert valeur(essai, "select public.push_parametres(%s)", sans) == {}
    assert valeur(essai, "select public.push_parametres(%s)", uuid4()) is None


@pytest.mark.parametrize("fonction", ["public.push_condition_vraie(uuid)", "public.push_parametres(uuid)"])
@pytest.mark.parametrize("role", ROLES)
def test_seul_popote_api_lit_la_condition_et_les_parametres(
    fonction: str, role: str, fabrique: Fabrique
) -> None:
    ligne = fabrique.admin.execute(
        "select has_function_privilege(%s, %s::regprocedure, 'execute')", (role, fonction)
    ).fetchone()

    assert ligne == (role == "popote_api",)


def test_le_registre_n_est_lisible_ni_modifiable_par_aucun_role_applicatif(fabrique: Fabrique) -> None:
    for role in ROLES:
        for privilege in ("select", "insert", "update", "delete"):
            ligne = fabrique.admin.execute(
                "select has_table_privilege(%s, 'private.push_registre_sql', %s)", (role, privilege)
            ).fetchone()
            assert ligne == (False,), f"{role} a {privilege}"


# Les tables du Budget d'avant (`saisie`, `depense`…) et celles du chantier Budget (`budget_…`).
TABLES_DU_BUDGET_D_AVANT = (
    "saisie",
    "depense",
    "depense_part",
    "facture",
    "releve_annuel",
    "compte",
    "compte_a_supprimer",
    "charge",
    "charge_participant",
    "catalogue_charge",
    "revenu",
    "enveloppe",
    "poche_epargne",
    "poche_poste",
    "versement_epargne",
    "regle_partage",
    "cloture",
    "cloture_choix",
)


def citations_du_budget(cx: psycopg.Connection[Any]) -> dict[str, list[str]]:
    """Les tables du Budget que cite le corps de chaque fonction de paramètres inscrite, hors commentaires."""
    lignes = cx.execute(
        r"""
        select r.parametres_fn, t.relname::text
          from private.push_registre_sql r
          join pg_proc p on p.oid = to_regprocedure(r.parametres_fn || '(uuid,text)')
          join pg_class t on t.relkind in ('r', 'p', 'v', 'm')
          join pg_namespace n on n.oid = t.relnamespace and n.nspname in ('public', 'private')
         where (t.relname like 'budget\_%%' or t.relname = any(%s))
           and regexp_replace(p.prosrc, '--[^\n]*', '', 'g') ~* ('\m' || t.relname || '\M')
         order by 1, 2
        """,
        (list(TABLES_DU_BUDGET_D_AVANT),),
    ).fetchall()
    citations: dict[str, list[str]] = {}
    for fonction, table in lignes:
        citations.setdefault(fonction, []).append(table)
    return citations


def test_l_introspection_voit_une_fonction_de_parametres_qui_lit_le_budget(
    essai: psycopg.Connection[Any],
) -> None:
    essai.execute(
        """
        create function private.push_parametres_test(p_person uuid, p_dedupe_key text) returns jsonb
        language plpgsql stable set search_path = '' as $$
        begin
          -- on compte les jours, sans lire la charge ni le budget_plan
          return (select jsonb_build_object('plat', d.libelle) from public.depense d limit 1);
        end $$
        """
    )
    essai.execute(
        "insert into private.push_registre_sql (kind, parametres_fn)"
        " values ('essai_budget', 'private.push_parametres_test')"
    )

    assert citations_du_budget(essai) == {"private.push_parametres_test": ["depense"]}


def test_aucune_fonction_de_parametres_ne_lit_une_table_du_budget(fabrique: Fabrique) -> None:
    # Ni montant ni libellé de banque dans un texte : par construction, pas seulement par le garde-fou.
    assert citations_du_budget(fabrique.admin) == {}


def test_les_conditions_du_registre_python_sont_celles_inscrites_en_base(fabrique: Fabrique) -> None:
    # Déclarée sans inscription, une condition rend toujours vrai ; inscrite sans déclaration, la passe ne
    # la lit jamais : elle n'interroge la base que pour un type qui en déclare une.
    inscrites = dict(
        fabrique.admin.execute(
            "select kind, condition_fn from private.push_registre_sql where condition_fn is not null"
        ).fetchall()
    )
    declarees = {
        type_.value: f"private.push_condition_{definition.condition}"
        for type_, definition in DEFINITIONS.items()
        if definition.condition is not None
    }

    assert inscrites == declarees


def test_l_arrivee_notifie_les_autres_membres_et_pas_la_personne_arrivee(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    ailleurs = fabrique.personne(fabrique.foyer())
    # Abonnée avant d'arriver : son abonnement tient à son compte, pas à son foyer.
    arrivee = fabrique.personne(fabrique.foyer())
    for personne in (sam, lea, ailleurs, arrivee):
        abonne(fabrique, personne)
    fabrique.admin.execute("delete from public.user_profile where id = %s", (arrivee.id,))

    fabrique.admin.execute(
        "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Arrivée')",
        (arrivee.id, foyer),
    )

    attendu = [(f"arrivee:{arrivee.id}", "queued", timedelta(days=1))]
    assert arrivees(fabrique, sam) == attendu
    assert arrivees(fabrique, lea) == attendu
    assert arrivees(fabrique, arrivee) == []
    assert arrivees(fabrique, ailleurs) == []


def attend_un_verrou(pid: int) -> None:
    with connecte(DSN_ADMIN) as cx:
        cx.autocommit = True
        for _ in range(100):
            if cx.execute("select 1 from pg_locks where pid = %s and not granted", (pid,)).fetchone():
                return
            time.sleep(0.05)
    pytest.fail("la seconde arrivée n'attend pas la première")


def test_de_deux_arrivees_simultanees_la_seconde_notifie_la_premiere(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    fabrique.personne(foyer)
    premiere, seconde = fabrique.personne(fabrique.foyer()), fabrique.personne(fabrique.foyer())
    for personne in (premiere, seconde):
        abonne(fabrique, personne)
        fabrique.admin.execute("delete from public.user_profile where id = %s", (personne.id,))
    insertion = "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Arrivée')"

    with connecte(DSN_ADMIN) as cx_premiere, connecte(DSN_ADMIN) as cx_seconde, ThreadPoolExecutor(1) as fil:
        cx_premiere.execute(insertion, (premiere.id, foyer))
        attente = fil.submit(lambda: cx_seconde.execute(insertion, (seconde.id, foyer)))
        attend_un_verrou(cx_seconde.info.backend_pid)
        cx_premiere.commit()
        attente.result(timeout=10)
        cx_seconde.commit()

    assert [cle for cle, *_ in arrivees(fabrique, premiere)] == [f"arrivee:{seconde.id}"]
    assert arrivees(fabrique, seconde) == []


def test_le_premier_membre_d_un_foyer_neuf_ne_notifie_personne(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    premier = fabrique.personne(foyer)

    lignes = fabrique.admin.execute(
        "select count(*) from public.push_outbox where kind = %s and dedupe_key = %s",
        (ARRIVEE, f"arrivee:{premier.id}"),
    ).fetchone()

    assert lignes == (0,)


def test_une_seconde_arrivee_du_meme_profil_n_ecrit_rien_de_plus(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer)
    abonne(fabrique, sam)
    arrivee = fabrique.personne(foyer)
    fabrique.admin.execute("delete from public.user_profile where id = %s", (arrivee.id,))

    fabrique.admin.execute(
        "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Revenue')",
        (arrivee.id, foyer),
    )

    assert len(arrivees(fabrique, sam)) == 1


def test_une_mise_en_file_qui_echoue_laisse_entrer_la_personne_et_avertit_sans_valeur(
    fabrique: Fabrique, essai: psycopg.Connection[Any]
) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer)
    abonne(fabrique, sam)
    nouvelle = fabrique.compte()
    avertissements: list[str] = []
    essai.add_notice_handler(lambda notice: avertissements.append(notice.message_primary or ""))
    essai.execute("alter table public.push_outbox rename to push_outbox_ailleurs")

    essai.execute(
        "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Nouvelle')",
        (nouvelle, foyer),
    )

    assert essai.execute("select 1 from public.user_profile where id = %s", (nouvelle,)).fetchone() == (1,)
    assert avertissements == ["arrivee dans le foyer : mise en file impossible (sqlstate 42P01)"]
