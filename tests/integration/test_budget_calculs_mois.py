"""Pour finir le mois, virement, point, effort, préparation et reste contre l'oracle (Hypothesis)."""

from datetime import date, timedelta
from typing import Any

import oracle_budget as oracle
import psycopg
import pytest
from _calculs_budget import (
    REGLAGES,
    appelle,
    centimes_signes,
    jours,
    meme_chose_que_l_oracle,
    montants,
    periodes,
    poids_valides,
    totaux,
    valeur,
)
from hypothesis import example, given
from hypothesis import strategies as st

pytestmark = pytest.mark.integration

# ── pour finir le mois, sans banque, au point ─────────────────────────────────────────────────────

FINIR = "select * from public.budget_finir_le_mois(%s::bigint, %s::bigint, %s::bigint, %s::bigint, %s::bigint, %s)"  # noqa: E501


@REGLAGES
@given(*[st.integers(-1_000_000_000, 1_000_000_000)] * 5, st.integers(1, 31))
@example(37_930, 0, 8_000, 0, 0, 18)
@example(37_930, 3_000, 8_000, 60, 0, 18)
@example(37_930, 0, 8_000, 60, 6_000, 18)
@example(-4_150, 0, 0, 0, 0, 10)
def test_pour_finir_le_mois_vaut_l_oracle_et_se_range_sous_le_calcul_exact(
    connexion: psycopg.Connection[Any],
    solde: int,
    attente: int,
    reservee: int,
    coussin: int,
    mis_de_cote: int,
    restants: int,
) -> None:
    parametres = (solde, attente, reservee, coussin, mis_de_cote, restants)
    montant, par_jour = meme_chose_que_l_oracle(
        connexion, FINIR, parametres, lambda: oracle.finir_le_mois(*parametres)
    )
    exact = solde - attente - reservee - coussin - mis_de_cote
    assert montant <= exact < montant + 100
    assert (par_jour is None) == (montant < 0)
    assert par_jour is None or par_jour * restants <= montant


@REGLAGES
@given(st.integers(0, 1_000_000_000))
def test_le_dernier_jour_le_par_jour_est_tout_le_montant(
    connexion: psycopg.Connection[Any], solde: int
) -> None:
    montant, par_jour = appelle(connexion, FINIR, solde, 0, 0, 0, 0, 1)
    assert par_jour == montant


def test_les_jours_restants_sont_justes_pour_chaque_jour_de_2026_a_2028_dont_le_29_fevrier(
    connexion: psycopg.Connection[Any],
) -> None:
    lignes = connexion.execute(
        "select d::date, public.budget_jours_restants(d::date)"
        " from generate_series('2026-01-01'::date, '2028-12-31'::date, '1 day') as d"
    ).fetchall()
    assert len(lignes) == 1096
    assert all(restants == oracle.jours_restants(jour) for jour, restants in lignes)
    assert dict(lignes)[date(2028, 2, 29)] == 1
    assert dict(lignes)[date(2027, 2, 28)] == 1


@REGLAGES
@given(*[centimes_signes] * 4)
def test_sans_banque_le_solde_est_la_somme_signee(
    connexion: psycopg.Connection[Any], annonces: int, garde: int, coussin: int, depenses: int
) -> None:
    meme_chose_que_l_oracle(
        connexion,
        "select public.budget_solde_sans_banque(%s::bigint, %s::bigint, %s::bigint, %s::bigint)",
        (annonces, garde, coussin, depenses),
        lambda: oracle.solde_sans_banque(annonces, garde, coussin, depenses),
    )


def test_sans_banque_la_spec_donne_58060_puis_50000(connexion: psycopg.Connection[Any]) -> None:
    assert valeur(connexion, "select public.budget_solde_sans_banque(50000, 8000, 60, 0)") == 58_060
    assert appelle(connexion, FINIR, 58_060, 0, 8_000, 60, 0, 21) == (50_000, 2_300)


@REGLAGES
@given(montants, periodes, montants)
def test_au_point_une_charge_non_mensuelle_compte_pour_sa_mensualite(
    connexion: psycopg.Connection[Any], montant: int, periode: str, debit: int
) -> None:
    compte = meme_chose_que_l_oracle(
        connexion,
        "select public.budget_compte_au_point(%s::bigint, %s, %s::bigint)",
        (montant, periode, debit),
        lambda: oracle.compte_au_point(montant, periode, debit),
    )
    assert compte == (debit if periode == "month" else oracle.mensualise(montant, periode))


# ── le virement, le point, l'effort, la préparation ───────────────────────────────────────────────

VIREMENT = "select * from public.budget_virement(%s::bigint, %s::bigint, %s::bigint, %s::bigint, %s::bigint)"


@REGLAGES
@given(*[st.integers(0, 10_000_000)] * 3, *[st.integers(0, 10_000_000)] * 2)
@example(69_100, 0, 0, 10_240, 0)
@example(69_100, 0, 0, 80_000, 0)
def test_le_virement_ne_descend_pas_sous_zero_et_le_report_n_est_jamais_perdu(
    connexion: psycopg.Connection[Any], part: int, ajustement: int, manque: int, avances: int, report: int
) -> None:
    parametres = (part, -ajustement, manque, avances, report)
    verse, reporte = meme_chose_que_l_oracle(
        connexion, VIREMENT, parametres, lambda: oracle.virement(*parametres)
    )
    assert verse >= 0 and reporte >= 0
    assert verse == 0 or reporte == 0
    assert verse - reporte == part - ajustement + manque - avances - report


POINT = "select * from public.budget_point(%s::bigint, %s::bigint)"


@REGLAGES
@given(montants, montants)
@example(12_000, 6_000)
@example(10_000, 14_800)
@example(10_000, 14_801)
def test_le_point_ne_rend_qu_un_reste_ou_un_manque_arrondis_de_cote_du_compte_joint(
    connexion: psycopg.Connection[Any], prevu: int, depense: int
) -> None:
    reste, manque = meme_chose_que_l_oracle(
        connexion, POINT, (prevu, depense), lambda: oracle.point(prevu, depense)
    )
    assert reste == 0 or manque == 0
    assert reste % 100 == 0 and manque % 100 == 0
    assert reste <= max(0, prevu - depense) < reste + 100
    assert manque >= max(0, depense - prevu) > manque - 100


@REGLAGES
@given(centimes_signes, centimes_signes)
@example(69_100, 260_000)
@example(53_200, 140_000)
@example(1, 200)
@example(3, 200)
def test_l_effort_vaut_l_oracle_et_n_existe_que_pour_un_revenu_positif(
    connexion: psycopg.Connection[Any], part: int, revenu: int
) -> None:
    effort = meme_chose_que_l_oracle(
        connexion,
        "select public.budget_effort_percent(%s::bigint, %s::bigint)",
        (part, revenu),
        lambda: oracle.effort(part, revenu),
    )
    assert (effort is None) == (revenu <= 0 or part < 0)


@REGLAGES
@given(jours)
def test_le_jour_de_preparation_est_le_29_ou_le_dernier_jour(
    connexion: psycopg.Connection[Any], jour: date
) -> None:
    prepare = valeur(connexion, "select public.budget_jour_de_preparation(%s::date)", jour)
    assert prepare == oracle.jour_de_preparation(jour)
    assert prepare.month == jour.month
    assert prepare.day == 29 or (prepare + timedelta(days=1)).month != prepare.month


@pytest.mark.parametrize(
    ("mois_i", "attendu"),
    [(date(2026, 11, 1), 29), (date(2027, 2, 1), 28), (date(2028, 2, 1), 29), (date(2100, 2, 1), 28)],
)
def test_fevrier_est_prepare_le_28_sauf_les_annees_bissextiles(
    connexion: psycopg.Connection[Any], mois_i: date, attendu: int
) -> None:
    assert valeur(connexion, "select public.budget_jour_de_preparation(%s::date)", mois_i).day == attendu


PARTS_DU_RESTE = "select * from public.budget_parts_du_reste(%s::bigint, %s::bigint[], 'bas')"


@REGLAGES
@given(totaux, poids_valides)
@example(6_100, [65, 35])
@example(99, [65, 35])
@example(150, [1, 0])
def test_le_reste_se_rend_a_l_euro_inferieur_et_l_ecart_va_au_coussin(
    connexion: psycopg.Connection[Any], reste: int, poids: list[int]
) -> None:
    repartition, ecart = appelle(connexion, PARTS_DU_RESTE, reste, poids)
    assert (list(repartition), ecart) == oracle.parts_du_reste(reste, poids, "bas")
    assert sum(repartition) + ecart == reste
    assert all(part % 100 == 0 and part <= reste for part in repartition)
    assert ecart >= 0
    question = valeur(connexion, "select public.budget_a_une_question(%s::bigint[])", repartition)
    assert question == oracle.a_une_question(repartition) == (max(repartition) >= 100)


def test_les_vecteurs_du_reste_de_la_spec(connexion: psycopg.Connection[Any]) -> None:
    assert appelle(connexion, PARTS_DU_RESTE, 6_000, [65, 35]) == ([3_900, 2_100], 0)
    assert appelle(connexion, PARTS_DU_RESTE, 6_100, [65, 35]) == ([3_900, 2_100], 100)
    assert valeur(connexion, "select public.budget_a_une_question(array[0, 0])") is False
    assert valeur(connexion, "select public.budget_a_une_question(array[100, 0])") is True
    assert valeur(connexion, "select public.budget_a_une_question(null)") is False
