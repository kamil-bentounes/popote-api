"""Parts, mensualité, gardé, réserve et manque contre l'oracle (Hypothesis) et les vecteurs de la spec."""

from datetime import date
from typing import Any

import oracle_budget as oracle
import psycopg
import pytest
from _calculs_budget import (
    REGLAGES,
    REPARTIT,
    meme_chose_que_l_oracle,
    mois,
    montants,
    periodes,
    poids_valides,
    premiers_de_mois,
    repartit,
    sens,
    sqlstate,
    totaux,
    valeur,
)
from hypothesis import example, given
from hypothesis import strategies as st

pytestmark = pytest.mark.integration

# ── la répartition des parts ──────────────────────────────────────────────────────────────────────


@REGLAGES
@given(totaux, poids_valides, sens)
@example(106_240, [260_000, 140_000], "haut")
@example(1, [1, 0], "haut")
@example(100_000_000, [100_000_000, 100_000_000], "bas")
def test_les_parts_valent_l_oracle_et_sont_des_euros_ronds(
    connexion: psycopg.Connection[Any], total: int, poids: list[int], sens_: str
) -> None:
    repartition = repartit(connexion, total, poids, sens_)
    assert repartition == oracle.parts(total, poids, sens_)
    assert all(part % 100 == 0 for part in repartition)


@REGLAGES
@given(totaux, poids_valides)
def test_arrondies_vers_le_haut_la_somme_couvre_le_total_sans_depasser_un_euro_par_part(
    connexion: psycopg.Connection[Any], total: int, poids: list[int]
) -> None:
    somme = sum(repartit(connexion, total, poids, "haut"))
    assert total <= somme < total + 100 * len(poids)


@REGLAGES
@given(totaux, poids_valides)
def test_arrondies_vers_le_bas_la_somme_ne_depasse_jamais_le_total(
    connexion: psycopg.Connection[Any], total: int, poids: list[int]
) -> None:
    somme = sum(repartit(connexion, total, poids, "bas"))
    assert total - 100 * len(poids) < somme <= total


@REGLAGES
@given(totaux, st.integers(1, 100_000_000), sens)
def test_un_poids_nul_laisse_sa_part_a_zero_et_l_autre_porte_tout(
    connexion: psycopg.Connection[Any], total: int, poids: int, sens_: str
) -> None:
    attendu = oracle.parts(total, [poids], sens_)[0]
    assert repartit(connexion, total, [0, poids], sens_) == [0, attendu]
    assert repartit(connexion, total, [poids, 0], sens_) == [attendu, 0]
    assert repartit(connexion, total, [poids], sens_) == [attendu]


@REGLAGES
@given(totaux, poids_valides, st.integers(1, 50), sens)
def test_multiplier_les_poids_ne_change_rien(
    connexion: psycopg.Connection[Any], total: int, poids: list[int], facteur: int, sens_: str
) -> None:
    multiplies = [poids_i * facteur for poids_i in poids]
    if max(multiplies) > 100_000_000:
        return
    assert repartit(connexion, total, multiplies, sens_) == repartit(connexion, total, poids, sens_)


@REGLAGES
@given(totaux, st.integers(0, 50_000_000), st.integers(1, 50_000_000), st.integers(1, 50_000_000), sens)
def test_plus_de_poids_jamais_moins_de_part(
    connexion: psycopg.Connection[Any], total: int, poids: int, de_plus: int, autre: int, sens_: str
) -> None:
    avant = repartit(connexion, total, [poids, autre], sens_)[0]
    apres = repartit(connexion, total, [poids + de_plus, autre], sens_)[0]
    assert apres >= avant


@REGLAGES
@given(poids_valides, sens)
def test_un_total_a_zero_ne_distribue_rien(
    connexion: psycopg.Connection[Any], poids: list[int], sens_: str
) -> None:
    assert repartit(connexion, 0, poids, sens_) == [0] * len(poids)


@pytest.mark.parametrize(
    ("total", "poids", "sens_", "etat"),
    [
        (100, [0, 0], "haut", "22023"),
        (100, [-1, 5], "haut", "22023"),
        (100, [1, 1, 1], "haut", "22023"),
        (100, [], "haut", "22023"),
        (100, [1], "milieu", "22023"),
        (100, [1], None, "22023"),
        (100, [None, 1], "bas", "22023"),
        (100, [100_000_001, 1], "bas", "22023"),
        (-1, [1, 1], "haut", "22003"),
        (100_000_001, [1, 1], "haut", "22003"),
        (None, [1, 1], "haut", "22003"),
    ],
)
def test_une_repartition_invalide_leve_l_erreur_typee_jamais_un_resultat(
    connexion: psycopg.Connection[Any],
    total: int | None,
    poids: list[int | None],
    sens_: str | None,
    etat: str,
) -> None:
    assert sqlstate(connexion, REPARTIT, total, poids, sens_) == etat


def test_une_repartition_sans_poids_leve_l_erreur_typee(connexion: psycopg.Connection[Any]) -> None:
    assert sqlstate(connexion, "select public.budget_repartit(100, null, 'haut')") == "22023"


# ── la mensualité, le gardé, la réserve, le manque ────────────────────────────────────────────────


@REGLAGES
@given(montants, periodes)
@example(10_000, "year")
@example(1, "year")
def test_la_mensualite_vaut_l_oracle_et_ne_lese_jamais_le_compte_joint(
    connexion: psycopg.Connection[Any], montant: int, periode: str
) -> None:
    mensualite = valeur(connexion, "select public.budget_mensualise(%s::bigint, %s)", montant, periode)
    assert mensualite == oracle.mensualise(montant, periode)
    nombre_de_mois = oracle.MOIS_PAR_PERIODE[periode]
    assert montant <= mensualite * nombre_de_mois < montant + nombre_de_mois


GARDE = "select public.budget_garde_du_mois(%s::bigint, %s, %s, %s)"


@REGLAGES
@given(montants, periodes, mois)
def test_le_garde_des_douze_mois_vaut_l_oracle_et_reste_borne(
    connexion: psycopg.Connection[Any], montant: int, periode: str, echeance: int
) -> None:
    gardes = [valeur(connexion, GARDE, montant, periode, echeance, mois_i) for mois_i in range(1, 13)]
    assert gardes == [oracle.garde(montant, periode, echeance, mois_i) for mois_i in range(1, 13)]
    assert all(0 <= garde <= montant for garde in gardes)


@REGLAGES
@given(st.integers(1, 9_999_900), st.sampled_from(["quarter", "year"]), mois)
def test_le_garde_monte_jusqu_a_l_echeance_puis_retombe(
    connexion: psycopg.Connection[Any], montant: int, periode: str, echeance: int
) -> None:
    cycle = oracle.MOIS_PAR_PERIODE[periode]
    apres_l_echeance = [(echeance - 1 + decalage) % 12 + 1 for decalage in range(1, cycle + 1)]
    gardes = [valeur(connexion, GARDE, montant, periode, echeance, mois_i) for mois_i in apres_l_echeance]
    assert gardes == sorted(gardes)
    assert gardes[-1] == montant
    suivant = valeur(connexion, GARDE, montant, periode, echeance, echeance % 12 + 1)
    assert suivant <= montant


@pytest.mark.parametrize(("mois_i", "attendu"), [(11, 8_000), (12, 16_000), (1, 24_000), (2, 8_000)])
def test_la_copropriete_garde_80_160_puis_240_euros(
    connexion: psycopg.Connection[Any], mois_i: int, attendu: int
) -> None:
    assert valeur(connexion, GARDE, 24_000, "quarter", 1, mois_i) == attendu


@REGLAGES
@given(montants, periodes, mois, mois, st.booleans())
def test_la_reserve_vaut_l_oracle_et_une_charge_passee_ne_reserve_rien(
    connexion: psycopg.Connection[Any], montant: int, periode: str, echeance: int, mois_i: int, passee: bool
) -> None:
    reserve = meme_chose_que_l_oracle(
        connexion,
        "select public.budget_reserve(%s::bigint, %s, %s, %s, %s)",
        (montant, periode, echeance, mois_i, passee),
        lambda: oracle.reserve(montant, periode, echeance, mois_i, passee),
    )
    assert not passee or reserve == 0


MANQUE = "select public.budget_manque_d_echeance(%s::bigint, %s, %s::date, %s::date)"


@REGLAGES
@given(montants, periodes, premiers_de_mois, premiers_de_mois)
def test_le_manque_vaut_l_oracle_il_est_borne_et_nul_quand_le_cycle_est_complet(
    connexion: psycopg.Connection[Any], montant: int, periode: str, premier: date, echeance: date
) -> None:
    manque = meme_chose_que_l_oracle(
        connexion,
        MANQUE,
        (montant, periode, premier, echeance),
        lambda: oracle.manque_d_echeance(montant, periode, premier, echeance),
    )
    assert 0 <= manque <= montant
    cycle = oracle.MOIS_PAR_PERIODE[periode]
    ecart_en_mois = (echeance.year - premier.year) * 12 + echeance.month - premier.month + 1
    if periode == "month" or ecart_en_mois >= cycle:
        assert manque == 0


@pytest.mark.parametrize(
    ("premier", "echeance", "attendu"),
    [
        (date(2026, 12, 1), date(2027, 1, 1), 8_000),
        (date(2026, 11, 1), date(2027, 1, 1), 0),
        (date(2027, 1, 1), date(2027, 1, 1), 16_000),
    ],
)
def test_une_charge_posee_en_cours_de_cycle_dit_ce_qui_manquera(
    connexion: psycopg.Connection[Any], premier: date, echeance: date, attendu: int
) -> None:
    assert valeur(connexion, MANQUE, 24_000, "quarter", premier, echeance) == attendu
