"""Les chiffres et la phrase du bilan (spec Semaine § 7, arbitrage I4, D19)."""

import random

import pytest

from popote_api.domain.review import Goal, ReviewDay, ReviewPhrase, in_goals, review

SAM_GOAL = Goal(energy_kcal=2000, protein_g=120)


def day(energy: int, protein: int, *, goal: Goal | None = SAM_GOAL, complete: bool = True) -> ReviewDay:
    return ReviewDay(complete=complete, energy_kcal=energy, protein_g=protein, goal=goal)


def good(count: int) -> list[ReviewDay]:
    return [day(1900, 130) for _ in range(count)]


def incomplete(count: int) -> list[ReviewDay]:
    return [day(900, 40, complete=False) for _ in range(count)]


@pytest.mark.parametrize(
    ("days", "period_days", "phrase"),
    [
        (incomplete(7), 7, "no_complete_day"),
        (good(2) + incomplete(5), 7, "few_complete_days"),
        (good(3) + incomplete(4), 7, "great_week"),
        (good(13) + incomplete(15), 28, "few_complete_days"),
        (good(14) + incomplete(14), 28, "great_week"),
        ([*good(2), day(2300, 130)], 7, "energy_above"),
        ([*good(2), day(1900, 90)], 7, "protein_below"),
        ([*good(2), day(2200, 100)], 7, "great_week"),
        ([*good(2), day(2300, 100)], 7, "energy_above"),
    ],
)
def test_la_premiere_phrase_qui_convient(
    days: list[ReviewDay], period_days: int, phrase: ReviewPhrase
) -> None:
    assert review(days, period_days=period_days).phrase == phrase


def test_153_sur_160_g_n_est_pas_dans_les_objectifs() -> None:
    lea_goal = Goal(energy_kcal=2400, protein_g=160)
    assert review([day(2300, 153, goal=lea_goal)], period_days=7).days_in_goals == 0


def test_un_seul_seuil_l_objectif_atteint_juste_compte() -> None:
    result = review([day(2000, 120), day(2001, 120), day(2000, 119)], period_days=7)
    assert (result.judged_days, result.days_in_goals) == (3, 1)


def test_un_jour_complet_tout_petit_compte_tel_quel() -> None:
    rien_rien_et_un_yaourt = day(60, 4)
    result = review([*good(2), rien_rien_et_un_yaourt], period_days=7)
    assert (result.complete_days, result.average_energy_kcal) == (3, 1290)


def test_un_jour_incomplet_ne_compte_nulle_part() -> None:
    result = review([*good(3), day(5000, 10, complete=False)], period_days=7)
    assert (result.complete_days, result.judged_days, result.average_energy_kcal) == (3, 3, 1900)
    assert result.phrase == "great_week"


def test_un_jour_sans_objectif_sort_du_denominateur_mais_reste_dans_la_moyenne() -> None:
    result = review([*good(2), day(3000, 130, goal=None)], period_days=7)
    assert (result.complete_days, result.judged_days, result.days_in_goals) == (3, 2, 2)
    assert result.average_energy_kcal == 2270
    # Chaque jour jugé est sous l'objectif : la phrase suit les écarts, pas la moyenne.
    assert result.phrase == "great_week"


def test_un_objectif_regle_en_cours_de_periode_est_un_objectif_variable() -> None:
    """Essai du 15/12/2026 : un week-end complet sans objectif, puis lundi à 6 564 kcal pour 2 000. La moyenne
    des trois jours (2 190) s'affichait à côté de « objectif 2 000 » sous « Un peu au-dessus en énergie »."""
    result = review([day(0, 0, goal=None), day(0, 0, goal=None), day(6564, 130)], period_days=7)

    assert (result.average_energy_kcal, result.phrase) == (2190, "energy_above")
    assert (result.goal, result.variable_goal) == (None, True)


def test_des_objectifs_qui_changent_jugent_chaque_jour_contre_le_sien() -> None:
    raised = Goal(energy_kcal=2600, protein_g=120)
    below = review([day(2100, 130), day(2500, 130, goal=raised), day(2500, 130, goal=raised)], period_days=7)
    assert below.variable_goal
    assert below.phrase == "great_week"  # écarts +100, -100, -100
    above = review([day(2300, 130), day(2500, 130, goal=raised), day(2550, 130, goal=raised)], period_days=7)
    assert above.phrase == "energy_above"  # écarts +300, -100, -50


def test_un_objectif_constant_n_est_pas_variable() -> None:
    assert not review(good(3), period_days=7).variable_goal


def test_chaque_jour_se_juge_seul_contre_son_objectif() -> None:
    assert in_goals(day(2000, 120)) is True
    assert in_goals(day(2001, 120)) is False
    assert in_goals(day(1900, 119)) is False


def test_un_jour_incomplet_ou_sans_objectif_n_est_pas_juge() -> None:
    assert in_goals(day(1900, 130, complete=False)) is None
    assert in_goals(day(1900, 130, goal=None)) is None


def test_l_objectif_affiche_est_celui_des_jours_complets_tant_qu_il_ne_change_pas() -> None:
    assert review(good(3), period_days=7).goal == SAM_GOAL
    raised = Goal(energy_kcal=2600, protein_g=120)
    assert review([*good(2), day(2500, 130, goal=raised)], period_days=7).goal is None
    # L'objectif d'un jour incomplet ne s'affiche pas : il ne juge rien.
    assert review([*good(2), day(2500, 130, goal=raised, complete=False)], period_days=7).goal == SAM_GOAL
    assert review(incomplete(7), period_days=7).goal is None


def test_sans_aucun_objectif_seules_trois_phrases_sortent() -> None:
    without_goal = day(4000, 10, goal=None)
    assert review([without_goal] * 2, period_days=7).phrase == "few_complete_days"
    result = review([without_goal] * 3, period_days=7)
    assert result.phrase == "great_week"
    assert (result.judged_days, result.days_in_goals, result.variable_goal) == (0, 0, False)


def test_les_moyennes_s_arrondissent_a_la_moitie_vers_le_haut() -> None:
    result = review([day(2280, 152), day(2290, 153)], period_days=7)
    assert (result.average_energy_kcal, result.average_protein_g) == (2290, 153)


def test_sans_jour_complet_aucune_moyenne() -> None:
    result = review(incomplete(7), period_days=7)
    assert (result.average_energy_kcal, result.average_protein_g) == (None, None)


def test_proprietes() -> None:
    rng = random.Random(20261115)
    goals = [None, SAM_GOAL, Goal(energy_kcal=2400, protein_g=160)]
    for _ in range(1000):
        period_days = rng.choice([7, 28])
        days = [
            day(
                rng.randrange(0, 4000),
                rng.randrange(0, 250),
                goal=rng.choice(goals),
                complete=rng.random() < 0.7,
            )
            for _ in range(period_days)
        ]
        result = review(days, period_days=period_days)
        assert result.days_in_goals <= result.judged_days <= result.complete_days
        assert result.days_in_goals == sum(in_goals(d) is True for d in days)
        assert result.judged_days == sum(in_goals(d) is not None for d in days)
        assert (result.goal is None) == (result.variable_goal or result.judged_days == 0)
        energies = [d.energy_kcal for d in days if d.complete]
        if energies:
            assert result.average_energy_kcal is not None
            # L'arrondi à 10 kcal peut déborder de 5 kcal au plus.
            assert min(energies) - 5 <= result.average_energy_kcal <= max(energies) + 5
