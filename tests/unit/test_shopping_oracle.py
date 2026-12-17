"""L'oracle de la liste de courses, seul (spec Cuisiner § 9.1 à § 9.5, § 12.4 ; critères 8, 11, 26, 27, 46).

Les vecteurs d'or (`shopping_vectors.json`) sont calculés à la main ; la fonction SQL de la liste (C2) les
rejoue aussi : si l'oracle ou la base dérive, l'autre échoue.
"""

import json
import random
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from _shopping_oracle import (
    STEPS,
    Line,
    Need,
    PantryItem,
    debit,
    ready_sessions,
    shopping_list,
    unchecked_removal,
)

VECTORS = json.loads((Path(__file__).parent / "shopping_vectors.json").read_text(encoding="utf-8"))


def _need(row: list[Any]) -> Need:
    session, rank, food, amount, unit = row
    return Need(session, rank, food, Fraction(str(amount)), unit)


def _pantry(row: list[Any]) -> PantryItem:
    food, amount, unit = row
    return PantryItem(food, None if amount is None else Fraction(str(amount)), unit)


def _run(case: dict[str, Any]) -> dict[str, Line]:
    return shopping_list(
        needs=[_need(row) for row in case.get("needs", [])],
        pantry=[_pantry(row) for row in case.get("pantry", [])],
        piece_grams={food: Fraction(str(grams)) for food, grams in case.get("piece_grams", {}).items()},
        overrides={(session, food): mode for session, food, mode in case.get("overrides", [])},
        extras=[_pantry(row) for row in case.get("extras", [])],
        taken=set(case.get("taken", [])),
    )


def _as_json(line: Line) -> dict[str, Any]:
    def amounts(quantities: dict[str, Fraction]) -> dict[str, int | float]:
        return {
            unit: int(value) if value.denominator == 1 else float(value) for unit, value in quantities.items()
        }

    return {
        "to_buy": amounts(line.to_buy),
        "at_home": amounts(line.at_home),
        "at_home_unknown": line.at_home_unknown,
        "covered": sorted(line.covered),
        "state": line.state,
    }


def test_critere_26_le_placard_sert_d_abord_la_session_en_cuisine() -> None:
    lines = shopping_list(
        needs=[Need("A", 0, "rice", Fraction(300), "g"), Need("B", 1, "rice", Fraction(300), "g")],
        pantry=[PantryItem("rice", Fraction(300), "g")],
    )
    assert lines["rice"].to_buy == {"g": 300}
    assert lines["rice"].covered == {"A"}


def test_l_arrondi_se_fait_sur_la_somme_par_aliment_pas_recette_par_recette() -> None:
    lines = shopping_list(
        needs=[Need("A", 1, "cream", Fraction(20), "g")] * 2 + [Need("B", 2, "cream", Fraction(20), "g")],
        pantry=[],
    )
    assert lines["cream"].to_buy == {"g": 100}


def test_le_debit_arrondit_les_pieces_vers_le_bas_sur_la_somme_de_la_session() -> None:
    assert debit([("onion", Fraction(3, 2), "piece"), ("onion", Fraction(3, 2), "piece")]) == {
        "onion": {"piece": 3}
    }


def test_critere_46_le_besoin_qui_monte_apres_l_achat_redemande_la_difference() -> None:
    lines = shopping_list(
        needs=[Need("A", 1, "rice", Fraction(500), "g")],
        pantry=[PantryItem("rice", Fraction(300), "g")],
        taken={"rice"},
    )
    rice = lines["rice"]
    assert rice.to_buy == {"g": Fraction(200)}
    assert rice.at_home == {"g": Fraction(300)}
    assert rice.state == "partly"


@pytest.mark.parametrize("case", VECTORS["lists"], ids=[case["name"] for case in VECTORS["lists"]])
def test_vecteur_d_or_de_la_liste(case: dict[str, Any]) -> None:
    lines = _run(case)
    assert {food: _as_json(line) for food, line in lines.items()} == case["expected"]["lines"]
    sessions = {row[0] for row in case.get("needs", [])} | {row[0] for row in case.get("overrides", [])}
    assert sorted(ready_sessions(lines, sessions)) == case["expected"]["ready"]


@pytest.mark.parametrize("case", VECTORS["debits"], ids=[case["name"] for case in VECTORS["debits"]])
def test_vecteur_d_or_du_debit(case: dict[str, Any]) -> None:
    consumptions = [(food, Fraction(str(amount)), unit) for food, amount, unit in case["consumptions"]]
    assert debit(consumptions) == case["expected"]


@pytest.mark.parametrize("case", VECTORS["unchecks"], ids=[case["name"] for case in VECTORS["unchecks"]])
def test_vecteur_d_or_du_decochage(case: dict[str, Any]) -> None:
    removed, kept = unchecked_removal(Fraction(str(case["taken"])), Fraction(str(case["pantry"])))
    assert {"removed": removed, "kept": kept} == case["expected"]


def test_les_vecteurs_couvrent_la_spec_et_les_criteres() -> None:
    names = [case["name"] for section in ("lists", "debits", "unchecks") for case in VECTORS[section]]
    sources = {case["source"] for section in ("lists", "debits", "unchecks") for case in VECTORS[section]}
    assert len(VECTORS["lists"]) >= 40
    assert len(names) == len(set(names))
    assert {
        "§ 9.1",
        "§ 9.2",
        "§ 9.5",
        "§ 12.4",
        "critère 8",
        "critère 26",
        "critère 27",
        "critère 46",
    } <= sources


@pytest.mark.parametrize(
    "need",
    [
        Need("A", 1, "rice", Fraction(0), "g"),
        Need("A", 1, "rice", Fraction(-5), "g"),
        Need("A", 1, "rice", Fraction(1), "kg"),
        Need("A", -1, "rice", Fraction(1), "g"),
    ],
)
def test_un_besoin_hors_domaine_est_refuse(need: Need) -> None:
    with pytest.raises(ValueError):
        shopping_list(needs=[need], pantry=[])


def test_une_session_a_un_seul_rang() -> None:
    with pytest.raises(ValueError):
        shopping_list(
            needs=[Need("A", 1, "rice", Fraction(1), "g"), Need("A", 2, "egg", Fraction(1), "piece")],
            pantry=[],
        )


def test_deux_sessions_ne_partagent_pas_un_rang() -> None:
    with pytest.raises(ValueError):
        shopping_list(
            needs=[Need("A", 1, "rice", Fraction(1), "g"), Need("B", 1, "egg", Fraction(1), "piece")],
            pantry=[],
        )


FOODS = ("rice", "onion", "milk", "zucchini")
UNITS = ("g", "cl", "piece", "pot")


def _draw(rng: random.Random) -> tuple[list[Need], list[PantryItem], dict[str, Fraction]]:
    sessions = rng.sample(range(5), rng.randint(1, 4))
    needs = [
        Need(
            f"S{rank}",
            rank,
            rng.choice(FOODS),
            Fraction(rng.randint(1, 1200), rng.choice((1, 2, 4))),
            rng.choice(UNITS),
        )
        for rank in sessions
        for _ in range(rng.randint(1, 4))
    ]
    pantry = [
        PantryItem(
            rng.choice(FOODS),
            None if rng.random() < 0.1 else Fraction(rng.randint(1, 900)),
            rng.choice((*UNITS, "boîte")),
        )
        for _ in range(rng.randint(0, 5))
    ]
    piece_grams = {food: Fraction(rng.randint(50, 300)) for food in FOODS if rng.random() < 0.5}
    return needs, pantry, piece_grams


def _in_unit(quantities: dict[str, Fraction], unit: str, piece_grams: Fraction | None) -> Fraction:
    """Une quantité dans l'unité `unit`, pièces et grammes réunis quand le poids d'une pièce est connu."""
    total = Fraction(0)
    for from_unit, amount in quantities.items():
        if from_unit == unit:
            total += amount
        elif piece_grams is not None and {from_unit, unit} == {"g", "piece"}:
            total += amount * piece_grams if from_unit == "piece" else amount / piece_grams
    return total


@pytest.mark.parametrize("seed", range(500))
def test_proprietes_de_la_liste(seed: int) -> None:
    rng = random.Random(seed)
    needs, pantry, piece_grams = _draw(rng)
    lines = shopping_list(needs=needs, pantry=pantry, piece_grams=piece_grams)

    assert (
        shopping_list(needs=list(reversed(needs)), pantry=list(reversed(pantry)), piece_grams=piece_grams)
        == lines
    )
    for food, line in lines.items():
        assert all(amount > 0 for amount in line.to_buy.values())
        assert all(amount % STEPS[unit] == 0 for unit, amount in line.to_buy.items())
        for unit, bought in line.to_buy.items():
            needed = sum(
                (
                    _in_unit({need.unit: need.amount}, unit, piece_grams.get(food))
                    for need in needs
                    if need.food == food
                ),
                Fraction(0),
            )
            assert bought + _in_unit(line.at_home, unit, piece_grams.get(food)) >= needed

    richer = [*pantry, PantryItem(rng.choice(FOODS), Fraction(rng.randint(1, 900)), rng.choice(UNITS))]
    richer_lines = shopping_list(needs=needs, pantry=richer, piece_grams=piece_grams)
    for food, line in lines.items():
        for unit, amount in richer_lines[food].to_buy.items():
            assert amount <= line.to_buy.get(unit, 0)
        assert line.covered <= richer_lines[food].covered
