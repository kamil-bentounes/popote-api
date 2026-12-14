"""Le dosage d'une habitude : la règle déterministe, ses vecteurs d'or, ses propriétés et sa durée."""

import itertools
import json
import random
import time
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from popote_api.domain.dosage import ENERGIE_MAX, LigneHabitude, dose

VECTEURS = json.loads((Path(__file__).parent / "vecteurs_dosage.json").read_text())["vecteurs"]


def _ligne(numero: int, donnees: dict[str, str]) -> LigneHabitude:
    return LigneHabitude(
        food_id=UUID(int=numero + 1),
        name=donnees["name"],
        unit=donnees["unit"],
        mode="gram" if donnees["mode"] == "gram" else "unit",
        usual_quantity=Decimal(donnees["usual_quantity"]),
        unit_g=Decimal(donnees["unit_g"]),
        kcal_100g=Decimal(donnees["kcal_100g"]),
        protein_100g=Decimal(donnees["protein_100g"]),
    )


@pytest.mark.parametrize("vecteur", VECTEURS, ids=[v["cas"] for v in VECTEURS])
def test_vecteurs_d_or(vecteur: dict[str, Any]) -> None:
    lignes = [_ligne(numero, donnees) for numero, donnees in enumerate(vecteur["lines"])]
    dosage = dose(lignes, vecteur["remaining_energy"])
    attendu = vecteur["expected"]
    assert dosage.mode == attendu["mode"]
    assert dosage.fits is attendu["fits"]
    assert [item.line for item in dosage.items] == lignes
    assert [str(item.quantity) for item in dosage.items] == attendu["quantities"]
    assert [item.kcal for item in dosage.items] == attendu["kcal"]
    assert [str(item.protein_g) for item in dosage.items] == attendu["protein_g"]
    assert dosage.total_kcal == attendu["total_kcal"]
    assert str(dosage.total_protein) == attendu["total_protein"]


GRANOLA = _ligne(0, VECTEURS[0]["lines"][1])
FROMAGE_BLANC = _ligne(1, VECTEURS[0]["lines"][0])


def test_le_pas_est_de_5_g_au_gramme_et_d_une_piece_sinon() -> None:
    assert (GRANOLA.step, GRANOLA.usual_steps) == (Decimal(5), 8)
    assert (FROMAGE_BLANC.step, FROMAGE_BLANC.usual_steps) == (Decimal(1), 2)


@pytest.mark.parametrize(
    ("mode", "quantite"),
    [
        ("gram", "250"),  # au-delà de 200 g
        ("gram", "0"),
        ("gram", "7"),  # pas un multiple de 5 g
        ("gram", "2.5"),
        ("unit", "21"),  # au-delà de 20 pièces
        ("unit", "0"),
        ("unit", "1.5"),
    ],
)
def test_une_quantite_habituelle_hors_du_domaine_est_refusee(mode: str, quantite: str) -> None:
    modele = GRANOLA if mode == "gram" else FROMAGE_BLANC
    with pytest.raises(ValueError, match="quantité habituelle"):
        replace(modele, usual_quantity=Decimal(quantite))


@pytest.mark.parametrize("quantite", ["5", "200"])
def test_les_bornes_au_gramme_sont_acceptees(quantite: str) -> None:
    assert replace(GRANOLA, usual_quantity=Decimal(quantite)).usual_quantity == Decimal(quantite)


@pytest.mark.parametrize("quantite", ["1", "20"])
def test_les_bornes_en_pieces_sont_acceptees(quantite: str) -> None:
    assert replace(FROMAGE_BLANC, usual_quantity=Decimal(quantite)).usual_quantity == Decimal(quantite)


@pytest.mark.parametrize(
    "changement",
    [
        {"kcal_100g": Decimal(-1)},
        {"protein_100g": Decimal(-1)},
        {"unit_g": Decimal(0)},
    ],
)
def test_des_valeurs_negatives_ou_une_piece_sans_poids_sont_refusees(changement: dict[str, Decimal]) -> None:
    with pytest.raises(ValueError, match="valeurs"):
        replace(FROMAGE_BLANC, **changement)


@pytest.mark.parametrize("nombre", [0, 7])
def test_une_habitude_a_de_une_a_six_lignes(nombre: int) -> None:
    with pytest.raises(ValueError, match="lignes"):
        dose([GRANOLA] * nombre, 280)


@pytest.mark.parametrize(("kcal_100g", "accepte"), [("200", True), ("200.02", False)])
def test_une_habitude_de_plus_de_10_000_kcal_est_hors_du_domaine(kcal_100g: str, accepte: bool) -> None:
    # Deux plats de 2,5 kg : 10 000 kcal, puis 10 001 ; au-delà, le calcul n'a plus de durée bornée.
    gratin = replace(
        FROMAGE_BLANC, usual_quantity=Decimal(2), unit_g=Decimal(2500), kcal_100g=Decimal(kcal_100g)
    )
    if accepte:
        assert dose([gratin], 4999).mode == "minimum"
    else:
        with pytest.raises(ValueError, match="10 000 kcal"):
            dose([gratin], 4999)


def _energie(lignes: list[LigneHabitude], pas: tuple[int, ...]) -> int:
    return sum(ligne.valeurs(k)[0] for ligne, k in zip(lignes, pas, strict=True))


def _meilleur_par_force_brute(lignes: list[LigneHabitude], reste: int) -> tuple[int, ...]:
    """La règle écrite du plan, mot pour mot, sur toutes les combinaisons."""
    candidats = [
        pas
        for pas in itertools.product(*(range(1, ligne.usual_steps + 1) for ligne in lignes))
        if _energie(lignes, pas) <= reste
    ]

    def rang(pas: tuple[int, ...]) -> tuple[int, Decimal, Fraction, tuple[int, ...]]:
        proteines = sum((ligne.valeurs(k)[1] for ligne, k in zip(lignes, pas, strict=True)), Decimal(0))
        ecart = sum(
            (
                Fraction(ligne.usual_steps - k, ligne.usual_steps)
                for ligne, k in zip(lignes, pas, strict=True)
            ),
            Fraction(0),
        )
        return (_energie(lignes, pas), proteines, -ecart, pas)

    return max(candidats, key=rang)


def _ligne_au_hasard(tirage: random.Random, numero: int, pas_max: int) -> LigneHabitude:
    au_gramme = tirage.random() < 0.5
    pas = tirage.randint(1, pas_max if au_gramme else min(pas_max, 20))
    return LigneHabitude(
        food_id=UUID(int=numero + 1),
        name=f"Aliment {numero}",
        unit="g" if au_gramme else "pot",
        mode="gram" if au_gramme else "unit",
        usual_quantity=Decimal(5 * pas if au_gramme else pas),
        unit_g=Decimal(1) if au_gramme else Decimal(tirage.choice([15, 30, 100, 125, 250])),
        kcal_100g=Decimal(tirage.randint(0, 9000)) / 10,
        protein_100g=Decimal(tirage.randint(0, 300)) / 10,
    )


def _habitude_au_hasard(tirage: random.Random, pas_max: int, lignes_max: int) -> list[LigneHabitude]:
    """Une habitude que l'enregistrement accepterait : tirée de nouveau tant qu'elle passe 10 000 kcal."""
    while True:
        lignes = [
            _ligne_au_hasard(tirage, numero, pas_max) for numero in range(tirage.randint(1, lignes_max))
        ]
        if _energie(lignes, tuple(ligne.usual_steps for ligne in lignes)) <= ENERGIE_MAX:
            return lignes


def test_la_solution_est_celle_de_la_regle_ecrite_sur_des_tirages() -> None:
    tirage = random.Random(20261113)
    for _ in range(300):
        lignes = _habitude_au_hasard(tirage, pas_max=6, lignes_max=3)
        minimum = _energie(lignes, (1,) * len(lignes))
        habituel = _energie(lignes, tuple(ligne.usual_steps for ligne in lignes))
        if habituel <= minimum:
            continue
        reste = tirage.randint(minimum, habituel - 1)
        dosage = dose(lignes, reste)
        assert dosage.mode == "adjusted"
        assert tuple(
            int(item.quantity / item.line.step) for item in dosage.items
        ) == _meilleur_par_force_brute(lignes, reste)


def test_proprietes_sur_des_tirages() -> None:
    tirage = random.Random(13112026)
    for _ in range(200):
        lignes = _habitude_au_hasard(tirage, pas_max=40, lignes_max=6)
        reste = tirage.randint(-500, 3000)
        dosage = dose(lignes, reste)
        pas = [int(item.quantity / item.line.step) for item in dosage.items]
        assert all(1 <= k <= ligne.usual_steps for k, ligne in zip(pas, lignes, strict=True))
        assert dosage.total_kcal == sum(item.kcal for item in dosage.items)
        assert dosage.total_protein == sum((item.protein_g for item in dosage.items), Decimal(0))
        assert dosage.fits is (dosage.total_kcal <= reste)
        assert dose(lignes, reste) == dosage
        if dosage.mode == "adjusted":
            # Aucun pas de plus sur une ligne ne garde sous le reste avec plus d'énergie.
            for i, ligne in enumerate(lignes):
                if pas[i] < ligne.usual_steps:
                    voisin = (*pas[:i], pas[i] + 1, *pas[i + 1 :])
                    energie = _energie(lignes, voisin)
                    assert energie > reste or energie <= dosage.total_kcal


@pytest.mark.serie("mesure une durée : les autres processus de la phase parallèle la gonflent")
def test_six_lignes_de_quarante_pas_en_moins_de_100_ms() -> None:
    lignes = [
        LigneHabitude(
            food_id=UUID(int=numero + 1),
            name=f"Aliment {numero}",
            unit="g",
            mode="gram",
            usual_quantity=Decimal(200),
            unit_g=Decimal(1),
            kcal_100g=Decimal(7903 + 71 * numero) / 10,
            protein_100g=Decimal(10 + numero),
        )
        for numero in range(6)
    ]
    habituel = _energie(lignes, (40,) * 6)
    assert habituel <= 10_000
    for reste in (habituel - 1, habituel // 2, habituel // 4):
        debut = time.perf_counter()
        dosage = dose(lignes, reste)
        duree = time.perf_counter() - debut
        assert dosage.mode == "adjusted"
        assert duree < 0.1
