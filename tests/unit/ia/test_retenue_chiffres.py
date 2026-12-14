"""La retenue des chiffres (plan 0.5 IA, I18 ; annexe des évaluations § 4) : un nombre que le modèle écrit
n'atteint l'écran que s'il appartient à l'ensemble des nombres lus dans le tour, et le texte qui le précède
sort sans attendre. Données inventées.
"""

import time

import pytest

from popote_api.ia.charge import Provenance, delimit
from popote_api.ia.retenue_chiffres import WITHHELD, NumberGuard, allowed_numbers


def guarded(text: str, *sources: str) -> tuple[str, int]:
    guard = NumberGuard(allowed_numbers(sources))
    shown = guard.feed(text) + guard.close()
    return shown, guard.withdrawn


def streamed(text: str, *sources: str) -> tuple[list[str], int]:
    """Le texte lettre à lettre : ce que l'écran a reçu après chaque morceau."""
    guard = NumberGuard(allowed_numbers(sources))
    screen = [""]
    for letter in text:
        screen.append(screen[-1] + guard.feed(letter))
    screen.append(screen[-1] + guard.close())
    return screen, guard.withdrawn


CALCULATION = '<donnee origine="systeme">{"result":"%s"}</donnee>'


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("Tu as mangé 1 777 kcal aujourd'hui.", f"Tu as mangé {WITHHELD} aujourd'hui."),
        ("Il te reste deux cent trente grammes.", f"Il te reste {WITHHELD}."),
        ("Ta moyenne est de 12,5 g.", f"Ta moyenne est de {WITHHELD}."),
    ],
)
def test_un_nombre_sans_source_n_atteint_jamais_l_ecran(text: str, shown: str) -> None:
    source = delimit(Provenance.MINE, '{"kcal": 1780, "protein_g": "12.48"}')

    screen, withdrawn = streamed(text, source)

    assert screen[-1] == shown
    assert withdrawn == 1
    assert all(shown.startswith(seen) for seen in screen)


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Tu as mangé 1 777 kcal.", delimit(Provenance.MINE, '{"kcal": 1777}')),
        ("Il te reste deux cent trente grammes.", delimit(Provenance.MINE, '{"remaining_g": "230.00"}')),
        ("Ta moyenne est de 12,5 g.", CALCULATION % "12.5"),
        ("Il en faut 1,2 kg.", CALCULATION % "1.20"),
        ("Ton objectif est de 1 980 kcal.", delimit(Provenance.MINE, '{"target_kcal": 1980}')),
        ("Ton objectif est de 1\u202f980 kcal.", delimit(Provenance.MINE, '{"target_kcal": 1980}')),
        ("Le curry se mange avant le 10 février.", delimit(Provenance.HOUSEHOLD, '{"use_by": "2027-02-10"}')),
        ("Le marché est le 1er décembre.", delimit(Provenance.HOUSEHOLD, '{"day": "2026-12-01"}')),
        ("Il te reste une demi baguette.", delimit(Provenance.HOUSEHOLD, '{"quantity": "0.5"}')),
        ("Tu as la moitié de ton objectif.", CALCULATION % "0.50"),
        ("Une douzaine d'œufs.", delimit(Provenance.HOUSEHOLD, '{"quantity": 12}')),
        ("Quatre-vingt-dix grammes de riz.", delimit(Provenance.HOUSEHOLD, '{"quantity_g": 90}')),
        ("Tu en as mille deux cents.", delimit(Provenance.HOUSEHOLD, '{"quantity_g": 1200}')),
        ("Vingt et un yaourts.", delimit(Provenance.HOUSEHOLD, '{"quantity": 21}')),
        ("Soixante et onze grammes.", delimit(Provenance.HOUSEHOLD, '{"quantity_g": 71}')),
        ("Tu es à 15 % de ton budget.", CALCULATION % "15.00"),
        ("Il y a 3 plats.", delimit(Provenance.HOUSEHOLD, "3 plats")),
    ],
)
def test_un_nombre_de_l_ensemble_passe_quelle_que_soit_son_ecriture(text: str, source: str) -> None:
    assert guarded(text, source) == (text, 0)
    assert guarded(text) != (text, 0)


def test_un_nombre_du_message_de_la_personne_ou_d_un_nom_d_aliment_passe() -> None:
    message = delimit(Provenance.MINE, "j'ai mangé 3 tranches de pain 7 céréales")
    fridge = delimit(Provenance.HOUSEHOLD, '{"label": "soupe 5 légumes"}')

    assert guarded("Avec tes 3 tranches de pain 7 céréales et la soupe 5 légumes.", message, fridge) == (
        "Avec tes 3 tranches de pain 7 céréales et la soupe 5 légumes.",
        0,
    )


def test_les_dates_du_tour_comptent_chacune_de_leurs_parties() -> None:
    assert guarded("Le 20, tu as cuisiné.", "Nous sommes le vendredi 2026-11-20.") == (
        "Le 20, tu as cuisiné.",
        0,
    )


def test_un_et_une_restent_des_articles() -> None:
    assert guarded("Un yaourt et une pomme, puis un peu de riz.") == (
        "Un yaourt et une pomme, puis un peu de riz.",
        0,
    )


def test_un_marqueur_de_prenom_n_est_jamais_lu_comme_un_nombre() -> None:
    assert guarded("⟦n12⟧ et ⟦autre⟧ ont cuisiné.") == ("⟦n12⟧ et ⟦autre⟧ ont cuisiné.", 0)


def test_le_marqueur_d_une_source_n_autorise_pas_son_numero() -> None:
    assert guarded("Il en reste 12.", delimit(Provenance.HOUSEHOLD, "gâteau de ⟦n12⟧")) == (
        f"Il en reste {WITHHELD}.",
        1,
    )


def test_la_suite_d_un_mot_coupe_par_le_flux_n_est_pas_un_nombre_mais_un_chiffre_colle_en_est_un() -> None:
    guard = NumberGuard(allowed_numbers([]))

    shown = guard.feed("C'est dé") + guard.feed("cent, vitamine B") + guard.feed("12.") + guard.close()

    assert shown == f"C'est décent, vitamine B{WITHHELD}."
    assert guard.withdrawn == 1


def test_chaque_nombre_absent_est_retire_et_compte() -> None:
    shown, withdrawn = guarded("De 4 à 9 parts, soit 300 g.", delimit(Provenance.HOUSEHOLD, "4 parts"))

    assert shown == f"De 4 à {WITHHELD} parts, soit {WITHHELD}."
    assert withdrawn == 2


@pytest.mark.parametrize(
    "text",
    [
        "Tu as mangé 1 777 kcal.",
        "Reste 12,48 g, puis 1\u00a0980 kcal et 15 %.",
        "Il te reste quatre-vingt-dix-sept grammes, le 1er.",
        "**38 g** de protéines pour ⟦n1⟧.",
    ],
)
def test_le_flux_lettre_a_lettre_rend_le_meme_texte_et_ne_revele_rien_avant_d_avoir_compare(
    text: str,
) -> None:
    screen, withdrawn = streamed(text)
    shown, expected = guarded(text)

    assert (screen[-1], withdrawn) == (shown, expected)
    assert all(shown.startswith(seen) for seen in screen)


@pytest.mark.serie("mesure une durée : les autres processus de la phase parallèle la gonflent")
def test_le_texte_sans_nombre_sort_sans_attendre() -> None:
    guard = NumberGuard(allowed_numbers([]))

    started = time.perf_counter()
    first = guard.feed("Bonjour, ")
    elapsed = time.perf_counter() - started

    assert first == "Bonjour, "
    assert elapsed < 0.02


@pytest.mark.serie("mesure une durée : les autres processus de la phase parallèle la gonflent")
def test_la_retenue_ne_retarde_aucun_morceau_de_plus_de_20_ms() -> None:
    answer = "Je regarde ta journée. Tu as mangé 1 777 kcal et deux cent trente grammes de riz. " * 40
    guard = NumberGuard(allowed_numbers([delimit(Provenance.MINE, '{"kcal": 1777, "rice_g": 230}')]))

    slowest = 0.0
    for start in range(0, len(answer), 4):
        started = time.perf_counter()
        guard.feed(answer[start : start + 4])
        slowest = max(slowest, time.perf_counter() - started)

    assert slowest < 0.02
