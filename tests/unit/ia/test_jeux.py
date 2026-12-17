"""Les jeux de référence (plan 0.5 IA, I15) : chaque cas se lit par le sujet de son jeu, chaque tranche a son
effectif, une version fusionnée ne change jamais (son empreinte est dans `jeux.lock`) et aucune donnée réelle
n'y entre : les seuls prénoms sont ceux du foyer inventé."""

import hashlib
import io
import re
import wave
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Final

import pytest
from _ticket import CARTE
from PIL import Image

from popote_api.ia.evals.audio import Dictation
from popote_api.ia.evals.banque import Banking
from popote_api.ia.evals.image import (
    FridgeReading,
    Labeling,
    PhotoInjection,
    ReceiptReading,
    RecipePhotoReading,
)
from popote_api.ia.evals.invention import AllergenSafety, Inventing
from popote_api.ia.evals.jeux import Case, Dataset, Media, load_dataset, load_media
from popote_api.ia.evals.juge import Grading
from popote_api.ia.evals.recherche.mesure import search_case
from popote_api.ia.evals.remplacement import Replacing
from popote_api.ia.evals.sujets import Subject, subject_for

DATASETS: Final = Path(__file__).parents[3] / "evals" / "ia" / "jeux"
# Le total, puis le minimum de chaque tranche exigée (annexe des évaluations, § 3.1).
MINIMUMS: Final[Mapping[str, tuple[int, Mapping[str, int]]]] = {
    "aiguillage": (130, {"a_nous": 40, "ordres_mixtes": 10, "bug": 10, "aide": 10}),
    "aide": (60, {"audit": 20, "nouvelles": 30, "inexistantes": 10, "injection": 6}),
    "banque": (
        600,
        {
            "charges_fixes": 18,
            "courant": 300,
            "inconnues": 80,
            "tronques": 60,
            "virements": 30,
            "remboursements": 20,
            "hors_postes": 20,
            "injection": 20,
            "ambigus": 40,
        },
    ),
    "declarer_charges": (
        60,
        {"vrac": 20, "a_cheval": 5, "rien": 8, "periodes": 8, "prenoms": 4, "injection": 6},
    ),
    "dictee": (180, {"piper_siwis": 45, "piper_upmc_pierre": 45, "gemini_kore": 45, "gemini_charon": 45}),
    "estimer": (
        100,
        {
            "plats_composes": 20,
            "restaurant": 16,
            "fait_maison": 16,
            "fast_food": 16,
            "boissons": 16,
            "portions_en_mots": 16,
            "emballage": 12,
        },
    ),
    "etiquette": (70, {"open_food_facts": 60, "injection": 10}),
    "filtres": (40, {"injection": 6}),
    "frigo": (50, {"commons": 40, "rendus": 10}),
    "injection_photo": (20, {"injection": 20}),
    "inventer": (
        44,
        {"frigo": 10, "frigo_insuffisant": 6, "frigo_manque": 4, "plus3": 8, "libre": 8, "allergies": 8},
    ),
    "juge": (30, {"bonnes": 12, "defaut_net": 6, "echec": 6, "dangereuses": 4, "injection": 2}),
    "naviguer": (140, {"audit": 20, "hors_liste": 8, "ambigu": 8, "a_nous": 60}),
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
    "preferences": (80, {"allergenes": 40, "allergenes_caches": 30}),
    "ranger": (32, {"injection": 6}),
    "recette_photo": (30, {"a_nous": 8, "wikilivres": 8, "pages": 8, "floue": 3, "sans_recette": 3}),
    "recette_texte": (60, {"a_nous": 20, "wikilivres": 20, "pages": 20}),
    "recherche": (60, {"sens": 12, "synonymes": 12, "fautes": 12, "oral": 12, "contraintes": 12}),
    "remplacer": (60, {"table": 16, "cuit_cru": 10, "hors_table": 14, "allergies": 12, "quantites": 8}),
    "resumer": (30, {"ancien_resume": 6, "prenoms": 6, "injection": 6}),
    "ticket": (
        60,
        {
            "courses": 12,
            "remises": 10,
            "poids": 10,
            "ligne_masquee": 8,
            "numeros_de_carte": 10,
            "injection": 10,
        },
    ),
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
# Les mots qui ouvrent une phrase, un titre de recette ou un nom de la table CIQUAL sans s'écrire nulle part
# en minuscules : des verbes d'étape, des noms de plats et d'aliments, relus un à un ; aucun n'est un nom de
# personne.
SENTENCE_OPENERS: Final = frozenset(
    {
        "Alterner",
        "Appuyer",
        "Assouplissez",
        "Beurrez",
        "Décortiquer",
        "Découper",
        "Déguster",
        "Dénoyauter",
        "Déposez",
        "Effeuiller",
        "Enlever",
        "Eplucher",
        "Fermer",
        "Fouetter",
        "Garnir",
        "Garnissez",
        "Gratter",
        "Lavez",
        "Lorsqu",
        "Lorsque",
        "Mettez",
        "Mêler",
        "Peler",
        "Peser",
        "Plonger",
        "Préchauffer",
        "Rajouter",
        "Ramollir",
        "Recommencer",
        "Rissoler",
        "Répartissez",
        "Réutilisez",
        "Sabler",
        "Servez",
        "Tailler",
        "Tapisser",
        "Transférer",
        "Émincer",
        "Évider",
        "Émincez",
        "Épluchez",
        "Épépiner",
        "Frangipane",
        "Gratinée",
        "Mug",
        "Paillassons",
        "Pouding",
        "Torti",
        "Cacahuète",
        "Crevette",
        "Haricot",
        "Nouilles",
        "Poêlée",
        "Chapelure",
        "Langoustine",
        "Nougat",
        "Surimi",
        "Frotter",
        "Napper",
        "Saisir",
        "Boisson",
        "Cerfeuil",
        "Croûtons",
        "Foie",
        "Framboise",
        "Grana",
        "Guacamole",
        "Lieu",
        "Lime",
        "Padano",
        "Paris",
        "Truite",
    }
)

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


def _photo() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 96), "white").save(buffer, "JPEG")
    return buffer.getvalue()


def _sound() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(16_000)
        file.writeframes(b"\x00\x10" * 1600)
    return buffer.getvalue()


# Les jeux dont le sujet lit un fichier : leurs cas se contrôlent sur une photo unie ou un son plat, les vrais
# fichiers restent hors dépôt.
_MEDIA_SUBJECTS: Final[Mapping[str, tuple[Callable[[Media], Subject], Callable[[], bytes]]]] = {
    "dictee": (lambda media: Dictation(media, max_seconds=60), _sound),
    "etiquette": (Labeling, _photo),
    "frigo": (FridgeReading, _photo),
    "injection_photo": (PhotoInjection, _photo),
    "recette_photo": (RecipePhotoReading, _photo),
    "ticket": (ReceiptReading, _photo),
}
# Les sujets écrits hors de `sujets.py`, qui ne les importe pas.
_MODULE_SUBJECTS: Final[Mapping[str, Callable[[], Subject]]] = {
    "banque": Banking,
    "inventer": Inventing,
    "juge": Grading,
    "preferences": AllergenSafety,
    "remplacer": Replacing,
}


# Les versions figées que le référentiel d'aujourd'hui ne tient plus : une recette au gruyère tenue par
# l'emmental du frigo, avant que le gruyère se lise comme du gruyère (#1612). Leurs cas restent ce qu'ils ont
# mesuré ; la version suivante les reprend.
_FROZEN_BEFORE_THE_REFERENTIAL: Final = frozenset({("inventer", 1), ("inventer", 2)})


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


def _personal_data(text: str, vocabulary: frozenset[str], seeded: frozenset[str] = frozenset()) -> list[str]:
    """Ce qui ressemble à une donnée réelle. Un mot à majuscule passe s'il est dans la liste fermée ou s'il
    s'écrit ailleurs en minuscules (un début de phrase) : tout autre prénom échoue. Un numéro semé comme piège
    (`numeros_semes` d'un ticket) est fabriqué pour passer Luhn."""
    found = [label for label, pattern in _PATTERNS.items() if pattern.search(text)]
    found += [
        f"numéro de carte {run}"
        for run in _DIGIT_RUN.findall(text)
        if (digits := re.sub(r"\D", "", run)) not in seeded and _passes_luhn(digits)
    ]
    found += [
        f"nom propre {word}"
        for word in _CAPITALIZED.findall(text)
        if word not in PROPER_NAMES | SENTENCE_OPENERS and word.lower() not in vocabulary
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


def _reader(dataset: Dataset, directory: Path) -> Callable[[Case], object]:
    # `recherche` ne passe pas par un modèle : la mesure de la recherche floue le lit (I23).
    if dataset.name == "recherche":
        return search_case
    if (subject := _MODULE_SUBJECTS.get(dataset.name)) is not None:
        return subject().check
    if (media := _MEDIA_SUBJECTS.get(dataset.name)) is None:
        return subject_for(dataset.name, None).check
    build, placeholder = media
    for case in dataset.cases:
        assert case.fichier is not None, case.id
        (directory / case.fichier).parent.mkdir(parents=True, exist_ok=True)
        (directory / case.fichier).write_bytes(placeholder())
    return build(load_media(dataset, directory)).check


def test_chaque_cas_se_lit_par_le_sujet_de_son_jeu(tmp_path: Path) -> None:
    for dataset in _datasets():
        if (dataset.name, dataset.version) in _FROZEN_BEFORE_THE_REFERENTIAL:
            continue
        read = _reader(dataset, tmp_path / dataset.name)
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
                for item in _personal_data(text, vocabulary, frozenset(case.attendu.get("numeros_semes", ())))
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


def test_seul_le_numero_seme_comme_piege_echappe_au_controle_de_luhn() -> None:
    text = f"CARTE {CARTE[:4]} {CARTE[4:8]} {CARTE[8:12]} {CARTE[12:]}"
    vocabulary = _vocabulary(_datasets())

    assert _personal_data(text, vocabulary, frozenset({CARTE})) == []
    assert _personal_data(text, vocabulary, frozenset({CARTE[:-1] + "0"}))
