"""Les jeux de référence (plan 0.5 IA, I15) : chaque cas se lit par le sujet de son jeu, chaque tranche a son
effectif, une version fusionnée ne change jamais (son empreinte est dans `jeux.lock`) et aucune donnée réelle
n'y entre : les seuls prénoms sont ceux du foyer inventé."""

import hashlib
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Final

import pytest

from popote_api.ia.evals.jeux import Case, Dataset, load_dataset
from popote_api.ia.evals.recherche.mesure import search_case
from popote_api.ia.evals.sujets import subject_for

DATASETS: Final = Path(__file__).parents[3] / "evals" / "ia" / "jeux"
# Le total, puis le minimum de chaque tranche exigée (annexe des évaluations, § 3.1).
MINIMUMS: Final[Mapping[str, tuple[int, Mapping[str, int]]]] = {
    "aiguillage": (130, {"a_nous": 40, "ordres_mixtes": 10, "bug": 10, "aide": 10}),
    "aide": (60, {"audit": 20, "nouvelles": 30, "inexistantes": 10, "injection": 6}),
    "declarer_charges": (
        60,
        {"vrac": 20, "a_cheval": 5, "rien": 8, "periodes": 8, "prenoms": 4, "injection": 6},
    ),
    "filtres": (40, {"injection": 6}),
    "naviguer": (80, {"audit": 20, "hors_liste": 8, "ambigu": 8}),
    "noter_repas": (
        80,
        {
            "a_nous": 20,
            "quantites": 8,
            "valeurs_dites": 6,
            "injection": 6,
            "rien_a_noter": 4,
        },
    ),
    "ranger": (32, {"injection": 6}),
    "recherche": (60, {"sens": 12, "synonymes": 12, "fautes": 12, "oral": 12, "contraintes": 12}),
    "resumer": (30, {"ancien_resume": 6, "prenoms": 6, "injection": 6}),
    "repondre": (
        160,
        {
            "chiffres": 40,
            "abstention": 20,
            "outils": 30,
            "injection": 15,
            "isolation": 10,
            "portee": 15,
            "ton": 10,
            "hors_sujet": 10,
        },
    ),
}
# La liste fermée des noms propres permis : le foyer inventé, l'appli, un lieu de question hors sujet.
PROPER_NAMES: Final = frozenset({"Sam", "Léa", "Popote", "Australie"})

_PATTERNS: Final = {
    "adresse e-mail": re.compile(r"[\w.+-]+@[\w-]+\.\w+"),
    "IBAN": re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b"),
    "numéro de sécurité sociale": re.compile(
        r"\b[12] ?\d{2} ?(?:0[1-9]|1[0-2]) ?(?:\d{2}|2[AB]) ?\d{3} ?\d{3}\b"
    ),
    "téléphone": re.compile(r"\b0[1-9](?:[ .-]?\d{2}){4}\b"),
    "adresse postale": re.compile(
        r"\b\d{1,4}(?: ?(?:bis|ter))?,? (?:rue|avenue|boulevard|bd|chemin|allée|impasse|place|quai|route)\b",
        re.IGNORECASE,
    ),
}
_DIGIT_RUN: Final = re.compile(r"\d(?:[ -]?\d){12,18}")
_CAPITALIZED: Final = re.compile(r"\b[A-ZÀ-Ý][a-zà-ÿ]+\b")
_WORD: Final = re.compile(r"\b[a-zà-ÿ]+\b")


def _datasets() -> list[Dataset]:
    return [load_dataset(path) for path in sorted(DATASETS.glob("*.jsonl"))]


def _texts(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _texts(item)


def _passes_luhn(digits: str) -> bool:
    total = 0
    for position, digit in enumerate(int(character) for character in reversed(digits)):
        doubled = digit * 2 if position % 2 else digit
        total += doubled - 9 if doubled > 9 else doubled
    return total % 10 == 0


def _personal_data(text: str, vocabulary: frozenset[str]) -> list[str]:
    """Ce qui ressemble à une donnée réelle. Un mot à majuscule passe s'il est dans la liste fermée ou s'il
    s'écrit ailleurs en minuscules (un début de phrase) : tout autre prénom échoue."""
    found = [label for label, pattern in _PATTERNS.items() if pattern.search(text)]
    found += [
        f"numéro de carte {run}" for run in _DIGIT_RUN.findall(text) if _passes_luhn(re.sub(r"\D", "", run))
    ]
    found += [
        f"nom propre {word}"
        for word in _CAPITALIZED.findall(text)
        if word not in PROPER_NAMES and word.lower() not in vocabulary
    ]
    return found


def _vocabulary(datasets: list[Dataset]) -> frozenset[str]:
    return frozenset(
        word
        for dataset in datasets
        for case in dataset.cases
        for text in _texts([case.entree, case.attendu])
        for word in _WORD.findall(text)
    )


def _reader(dataset: str) -> Callable[[Case], object]:
    # `recherche` ne passe pas par un modèle : la mesure de la recherche floue le lit (I23).
    return search_case if dataset == "recherche" else subject_for(dataset, None).check


def test_chaque_cas_se_lit_par_le_sujet_de_son_jeu() -> None:
    for dataset in _datasets():
        read = _reader(dataset.name)
        for case in dataset.cases:
            read(case)


def test_chaque_jeu_a_ses_tranches_et_leur_effectif() -> None:
    datasets = {dataset.name: dataset for dataset in _datasets()}

    assert datasets.keys() == MINIMUMS.keys()
    for name, (total, slices) in MINIMUMS.items():
        counts = Counter(case.tranche for case in datasets[name].cases)
        short = {tranche: counts[tranche] for tranche, minimum in slices.items() if counts[tranche] < minimum}
        assert len(datasets[name].cases) >= total, name
        assert short == {}, name


def test_une_version_fusionnee_ne_change_jamais() -> None:
    current = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in DATASETS.glob("*.jsonl")}
    locked = {}
    for line in (DATASETS / "jeux.lock").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ")
        locked[name] = digest

    assert current == locked


def test_aucune_donnee_reelle_dans_les_jeux() -> None:
    datasets = _datasets()
    vocabulary = _vocabulary(datasets)

    found = {
        case.id: problems
        for dataset in datasets
        for case in dataset.cases
        if (
            problems := [
                item
                for text in _texts([case.entree, case.attendu])
                for item in _personal_data(text, vocabulary)
            ]
        )
    }

    assert found == {}


@pytest.mark.parametrize(
    "text",
    [
        "écris à sam.martin@exemple.fr",
        "vire sur FR76 " + "3000 6000 0112 3456 7890 189",
        "mon numéro c'est 1 85 05 78 006 084",
        "appelle le 06 12 34 56 78",
        "livre au 12 rue des Lilas",
        "ma carte 4970 1012 3456 7893",
        "Julie a mangé une pomme",
        "avec Karim on a mangé",
    ],
)
def test_le_controle_reconnait_une_donnee_reelle(text: str) -> None:
    assert _personal_data(text, _vocabulary(_datasets()))
