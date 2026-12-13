"""Domaine des entrées, entrées nulles, droits et vitesse des fonctions pures `public.budget_*`."""

from typing import Any

import psycopg
import pytest
from _calculs_budget import (
    BORNE,
    NOMS_DES_FONCTIONS,
    appelle,
    sqlstate,
    valeur,
)

pytestmark = pytest.mark.integration

# ── le domaine, les entrées nulles, les droits, la vitesse ────────────────────────────────────────

APPELS_AVEC_UNE_ENTREE_EN_CENTIMES = [
    "select public.budget_mensualise(%s::bigint, 'month')",
    "select public.budget_garde_du_mois(%s::bigint, 'quarter', 1, 1)",
    "select public.budget_reserve(%s::bigint, 'quarter', 1, 1, false)",
    "select public.budget_manque_d_echeance(%s::bigint, 'quarter', '2026-11-01', '2027-01-01')",
    "select public.budget_surplus_d_arrondi(array[0]::bigint[], %s::bigint)",
    "select * from public.budget_finir_le_mois(%s::bigint, 0, 0, 0, 0, 1)",
    "select * from public.budget_finir_le_mois(0, %s::bigint, 0, 0, 0, 1)",
    "select * from public.budget_finir_le_mois(0, 0, %s::bigint, 0, 0, 1)",
    "select * from public.budget_finir_le_mois(0, 0, 0, %s::bigint, 0, 1)",
    "select * from public.budget_finir_le_mois(0, 0, 0, 0, %s::bigint, 1)",
    "select public.budget_solde_sans_banque(%s::bigint, 0, 0, 0)",
    "select public.budget_solde_sans_banque(0, 0, 0, %s::bigint)",
    "select public.budget_compte_au_point(%s::bigint, 'month', 0)",
    "select public.budget_compte_au_point(0, 'month', %s::bigint)",
    "select * from public.budget_virement(%s::bigint, 0, 0, 0, 0)",
    "select * from public.budget_virement(0, %s::bigint, 0, 0, 0)",
    "select * from public.budget_virement(0, 0, %s::bigint, 0, 0)",
    "select * from public.budget_virement(0, 0, 0, %s::bigint, 0)",
    "select * from public.budget_virement(0, 0, 0, 0, %s::bigint)",
    "select * from public.budget_point(%s::bigint, 0)",
    "select * from public.budget_point(0, %s::bigint)",
    "select public.budget_effort_percent(%s::bigint, 1)",
    "select public.budget_effort_percent(0, %s::bigint)",
    "select public.budget_repartit(%s::bigint, array[1]::bigint[], 'haut')",
    "select * from public.budget_parts_du_reste(%s::bigint, array[1]::bigint[], 'bas')",
]  # fmt: skip


@pytest.mark.parametrize("texte", APPELS_AVEC_UNE_ENTREE_EN_CENTIMES)
@pytest.mark.parametrize("hors_domaine", [BORNE + 1, -BORNE - 1, 2**62])
def test_une_entree_hors_domaine_leve_23514_avant_tout_calcul(
    connexion: psycopg.Connection[Any], texte: str, hors_domaine: int
) -> None:
    assert sqlstate(connexion, texte, hors_domaine) == "23514"


@pytest.mark.parametrize("texte", APPELS_AVEC_UNE_ENTREE_EN_CENTIMES)
@pytest.mark.parametrize("limite", [BORNE, -BORNE])
def test_la_frontiere_du_domaine_est_admise_sans_depassement(
    connexion: psycopg.Connection[Any], texte: str, limite: int
) -> None:
    """Admise : une réponse, ou le refus typé d'un montant négatif ou d'un total à répartir trop grand."""
    refus_types = ("budget_repartit", "budget_parts_du_reste", "budget_mensualise", "budget_garde_du_mois")
    refus_types += ("budget_reserve", "budget_manque_d_echeance")
    try:
        connexion.execute(texte, (limite,))
    except psycopg.Error as erreur:
        assert any(nom in texte for nom in refus_types)
        assert erreur.sqlstate in ("22003", "22023")


@pytest.mark.parametrize("periode", ["week", "", "MONTH"])
def test_une_periode_inconnue_est_refusee_par_le_domaine(
    connexion: psycopg.Connection[Any], periode: str
) -> None:
    assert sqlstate(connexion, "select public.budget_mensualise(100, %s)", periode) == "23514"


@pytest.mark.parametrize(
    ("texte", "etat"),
    [
        ("select public.budget_mensualise(-1, 'month')", "22023"),
        ("select public.budget_garde_du_mois(100, 'quarter', 0, 1)", "22023"),
        ("select public.budget_garde_du_mois(100, 'quarter', 1, 13)", "22023"),
    ],
)
def test_un_montant_negatif_ou_un_mois_hors_de_1_a_12_est_refuse(
    connexion: psycopg.Connection[Any], texte: str, etat: str
) -> None:
    assert sqlstate(connexion, texte) == etat


@pytest.mark.parametrize(
    "texte",
    [
        "select public.budget_mensualise(null, 'month')",
        "select public.budget_mensualise(100, null)",
        "select public.budget_reserve(100, 'month', 1, 1, null)",
        "select public.budget_jours_restants(null)",
        "select public.budget_plancher_euro(null)",
        "select public.budget_effort_percent(null, 100)",
        "select public.budget_jour_de_preparation(null)",
        "select public.budget_garde_du_mois(100, 'quarter', null, 1)",
        "select public.budget_manque_d_echeance(100, 'quarter', null, '2027-01-01')",
    ],
)
def test_une_entree_nulle_rend_null_jamais_un_chiffre_invente(
    connexion: psycopg.Connection[Any], texte: str
) -> None:
    assert valeur(connexion, texte) is None


@pytest.mark.parametrize(
    ("texte", "attendu"),
    [
        ("select * from public.budget_finir_le_mois(null, 0, 0, 0, 0, 5)", (None, None)),
        ("select * from public.budget_virement(null, 0, 0, 0, 0)", (None, None)),
    ],
)
def test_les_calculs_a_plusieurs_sorties_ne_remplacent_pas_une_entree_nulle_par_zero(
    connexion: psycopg.Connection[Any], texte: str, attendu: tuple[None, None]
) -> None:
    assert appelle(connexion, texte) == attendu


@pytest.mark.parametrize(
    ("texte", "attendu"),
    [
        ("select public.budget_reserve(24000, 'month', null, 11, false)", 24_000),
        ("select public.budget_reserve(24000, 'month', null, 11, true)", 0),
        ("select public.budget_garde_du_mois(24000, 'month', null, 11)", 0),
        ("select public.budget_manque_d_echeance(24000, 'month', '2026-11-01', null)", 0),
        ("select public.budget_compte_au_point(24000, 'month', 5000)", 5_000),
    ],
)
def test_une_charge_mensuelle_n_a_pas_de_mois_d_echeance(
    connexion: psycopg.Connection[Any], texte: str, attendu: int
) -> None:
    assert valeur(connexion, texte) == attendu


@pytest.mark.parametrize(
    "texte",
    [
        "select public.budget_jours_restants('infinity'::date)",
        "select public.budget_jour_de_preparation('-infinity'::date)",
        "select public.budget_manque_d_echeance(100, 'quarter', 'infinity'::date, '2026-01-01')",
    ],
)
def test_une_date_infinie_est_refusee(connexion: psycopg.Connection[Any], texte: str) -> None:
    assert sqlstate(connexion, texte) == "22023"


def test_le_plancher_va_vers_le_bas_y_compris_sous_zero(connexion: psycopg.Connection[Any]) -> None:
    resultats = [
        valeur(connexion, "select public.budget_plancher_euro(%s::bigint)", n)
        for n in (4_199, 4_200, -1, -100, -4_150)
    ]
    assert resultats == [4_100, 4_200, -100, -100, -4_200]


def test_la_seule_constante_d_arrondi_et_le_seuil_du_reste_valent_un_euro(
    connexion: psycopg.Connection[Any],
) -> None:
    assert appelle(connexion, "select public.budget_arrondi_des_parts(), public.budget_seuil_du_reste()") == (
        100,
        100,
    )


def test_les_droits_des_fonctions_pures(connexion: psycopg.Connection[Any]) -> None:
    lignes = connexion.execute(
        """select p.proname, r.rolname, has_function_privilege(r.oid, p.oid, 'execute')
             from pg_proc p join pg_namespace n on n.oid = p.pronamespace
             cross join pg_roles r
            where n.nspname = 'public' and p.proname = any(%s)
              and r.rolname in ('authenticated', 'service_role', 'popote_api', 'anon')""",
        (NOMS_DES_FONCTIONS,),
    ).fetchall()
    assert {nom for nom, _, _ in lignes} == set(NOMS_DES_FONCTIONS)
    droits = {(nom, role): execute for nom, role, execute in lignes}
    assert all(execute == (role != "anon") for (_, role), execute in droits.items())
    public_peut = connexion.execute(
        """select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace
            where n.nspname = 'public' and p.proname = any(%s)
              and has_function_privilege(0, p.oid, 'execute')""",
        (NOMS_DES_FONCTIONS,),
    ).fetchone()
    assert public_peut == (0,)


def test_aucune_fonction_pure_ne_lit_une_table_ni_l_horloge(connexion: psycopg.Connection[Any]) -> None:
    volatilites = connexion.execute(
        "select p.proname, p.provolatile, p.proparallel, p.prosecdef"
        " from pg_proc p join pg_namespace n on n.oid = p.pronamespace"
        " where n.nspname = 'public' and p.proname = any(%s)",
        (NOMS_DES_FONCTIONS,),
    ).fetchall()
    assert all(
        volatile == "i" and parallele == "s" and not definer
        for _, volatile, parallele, definer in volatilites
    )


@pytest.mark.serie("mesure une durée")
def test_cent_mille_repartitions_en_moins_de_deux_secondes(connexion: psycopg.Connection[Any]) -> None:
    import time

    debut = time.perf_counter()
    total = valeur(
        connexion,
        "select sum((public.budget_repartit(106240 + mod(g, 7), array[260000, 140000]::bigint[], 'haut'))[1])"
        " from generate_series(1, 100000) as g",
    )
    assert time.perf_counter() - debut < 2
    assert total > 0
