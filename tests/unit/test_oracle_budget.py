"""L'oracle du Budget, seul, sur les nombres de la spec (Sam 2 600 €, Léa 1 400 €, 1 062,40 € à deux)."""

from datetime import date

import oracle_budget as oracle
import pytest

# Les revenus de Sam et de Léa, en centimes : les poids de la règle « selon les revenus ».
REVENUS = [260_000, 140_000]
TOTAL_A_DEUX = 106_240


def test_parts_selon_les_revenus_l_ecart_d_arrondi_va_au_coussin() -> None:
    repartition = oracle.parts(TOTAL_A_DEUX, REVENUS, "haut")
    assert repartition == [69_100, 37_200]
    assert oracle.surplus_d_arrondi(repartition, TOTAL_A_DEUX) == 60


def test_parts_moitie_moitie() -> None:
    repartition = oracle.parts(TOTAL_A_DEUX, [1, 1], "haut")
    assert repartition == [53_200, 53_200]
    assert oracle.surplus_d_arrondi(repartition, TOTAL_A_DEUX) == 160


def test_effort_selon_les_revenus_et_en_moitie_moitie() -> None:
    assert (oracle.effort(69_100, 260_000), oracle.effort(37_200, 140_000)) == (27, 27)
    assert (oracle.effort(53_200, 140_000), oracle.effort(53_200, 260_000)) == (38, 20)


@pytest.mark.parametrize(
    ("montant", "periode", "attendu"),
    [(24_000, "quarter", 8_000), (1_240, "month", 1_240), (90_000, "year", 7_500), (10_000, "year", 834)],
)
def test_mensualise_au_centime_superieur(montant: int, periode: str, attendu: int) -> None:
    assert oracle.mensualise(montant, periode) == attendu


def test_cent_euros_par_an_laissent_huit_centimes_au_coussin() -> None:
    assert oracle.mensualise(10_000, "year") * 12 - 10_000 == 8


@pytest.mark.parametrize(("mois", "attendu"), [(11, 8_000), (12, 16_000), (1, 24_000), (2, 8_000)])
def test_garde_de_la_copropriete_dont_l_echeance_est_en_janvier(mois: int, attendu: int) -> None:
    assert oracle.garde(24_000, "quarter", 1, mois) == attendu


def test_garde_ne_depasse_jamais_le_montant_d_une_charge_annuelle() -> None:
    assert [oracle.garde(10_000, "year", 6, mois) for mois in (6, 7, 5)] == [10_000, 834, 9_174]


def test_reserve_une_seule_par_charge() -> None:
    assert oracle.reserve(24_000, "month", 1, 11, passee=True) == 0
    assert oracle.reserve(6_000, "month", 1, 11, passee=False) == 6_000
    assert oracle.reserve(24_000, "quarter", 1, 11, passee=False) == 8_000
    assert oracle.reserve(24_000, "quarter", 1, 11, passee=True) == 0


def test_manque_d_une_charge_posee_en_decembre_pour_une_echeance_en_janvier() -> None:
    assert oracle.manque_d_echeance(24_000, "quarter", date(2026, 12, 1), date(2027, 1, 1)) == 8_000
    assert oracle.manque_d_echeance(24_000, "quarter", date(2026, 11, 1), date(2027, 1, 1)) == 0


@pytest.mark.parametrize(
    ("arguments", "attendu"),
    [
        ((37_930, 0, 8_000, 0, 0, 18), (29_900, 1_600)),
        ((37_930, 3_000, 8_000, 60, 0, 18), (26_800, 1_400)),
        ((37_930, 0, 8_000, 0, 0, 1), (29_900, 29_900)),
        ((-4_150, 0, 0, 0, 0, 10), (-4_200, None)),
        ((58_060, 0, 8_000, 60, 0, 21), (50_000, 2_300)),
        ((37_930, 0, 8_000, 60, 6_000, 18), (23_800, 1_300)),
    ],
)
def test_pour_finir_le_mois(arguments: tuple[int, ...], attendu: tuple[int, int | None]) -> None:
    assert oracle.finir_le_mois(*arguments) == attendu


def test_sans_banque_le_solde_est_estime() -> None:
    assert oracle.solde_sans_banque(50_000, 8_000, 60, 0) == 58_060


def test_au_point_une_charge_trimestrielle_compte_pour_sa_mensualite() -> None:
    assert oracle.compte_au_point(24_000, "quarter", 24_000) == 8_000
    assert oracle.compte_au_point(6_000, "month", 6_000) == 6_000


def test_virement_moins_les_avances_et_report_jamais_perdu() -> None:
    assert oracle.virement(69_100, 0, 0, 10_240, 0) == (58_860, 0)
    assert oracle.virement(69_100, 0, 0, 80_000, 0) == (0, 10_900)


def test_point_du_mois() -> None:
    assert oracle.point(12_000, 6_000) == (6_000, 0)
    assert oracle.point(10_000, 14_800) == (0, 4_800)
    assert oracle.point(10_000, 14_850) == (0, 4_900)
    assert oracle.point(10_050, 10_000) == (0, 0)


def test_reprendre_ou_deduire_le_reste_selon_65_35_se_rend_a_l_euro_inferieur() -> None:
    assert oracle.parts(6_000, [65, 35], "bas") == [3_900, 2_100]
    assert oracle.parts(4_800, [65, 35], "haut") == [3_200, 1_700]


def test_decembre_apres_le_reste_et_les_avances() -> None:
    assert oracle.parts(106_240, [65, 35], "haut") == [69_100, 37_200]
    assert oracle.virement(69_100, 0, 0, 3_900, 0)[0] == 65_200
    assert oracle.virement(37_200, 0, 0, 2_100, 0)[0] == 35_100


@pytest.mark.parametrize(
    ("reste", "poids", "parts_attendues", "ecart", "question"),
    [
        (6_000, [65, 35], [3_900, 2_100], 0, True),
        (6_100, [65, 35], [3_900, 2_100], 100, True),
        (99, [65, 35], [0, 0], 99, False),
        (150, [1, 0], [100, 0], 50, True),
    ],
)
def test_parts_du_reste(
    reste: int, poids: list[int], parts_attendues: list[int], ecart: int, question: bool
) -> None:
    repartition, ecart_au_coussin = oracle.parts_du_reste(reste, poids, "bas")
    assert (repartition, ecart_au_coussin) == (parts_attendues, ecart)
    assert oracle.a_une_question(repartition) is question


@pytest.mark.parametrize(
    ("mois", "attendu"),
    [(date(2026, 11, 1), 29), (date(2027, 2, 15), 28), (date(2028, 2, 1), 29), (date(2026, 12, 31), 29)],
)
def test_jour_de_preparation(mois: date, attendu: int) -> None:
    assert oracle.jour_de_preparation(mois) == date(mois.year, mois.month, attendu)


@pytest.mark.parametrize(
    ("jour", "attendu"),
    [(date(2026, 11, 13), 18), (date(2026, 11, 30), 1), (date(2028, 2, 1), 29), (date(2027, 2, 1), 28)],
)
def test_jours_restants_aujourd_hui_compris(jour: date, attendu: int) -> None:
    assert oracle.jours_restants(jour) == attendu


@pytest.mark.parametrize(
    ("appel", "sqlstate"),
    [
        (lambda: oracle.parts(-1, [1, 1], "haut"), "22003"),
        (lambda: oracle.parts(100_000_001, [1], "bas"), "22003"),
        (lambda: oracle.parts(100, [0, 0], "haut"), "22023"),
        (lambda: oracle.parts(100, [-1, 2], "haut"), "22023"),
        (lambda: oracle.parts(100, [1, 1, 1], "haut"), "22023"),
        (lambda: oracle.parts(100, [], "haut"), "22023"),
        (lambda: oracle.parts(100, [1], "milieu"), "22023"),
        (lambda: oracle.mensualise(10_000_000_001, "month"), "23514"),
        (lambda: oracle.garde(100, "quarter", 13, 1), "22023"),
    ],
)
def test_entree_hors_domaine_leve_l_erreur_typee(appel, sqlstate: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(oracle.ErreurDeCalcul) as erreur:
        appel()
    assert erreur.value.sqlstate == sqlstate
