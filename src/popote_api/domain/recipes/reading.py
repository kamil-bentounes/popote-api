"""Une recette lue dans un texte, une dictée, une page ou des photos (spec Cuisiner § 8.2) : pur.

Le modèle ne recopie pas la recette, il la désigne : le texte part découpé en segments numérotés, et il
rend le numéro du segment de chaque ingrédient avec ses mots, et les segments de chaque étape. Le serveur ne
garde qu'un ingrédient dont les mots sont dans son segment, à des frontières de mots, et prend les étapes dans
la source : un modèle qui obéit à une consigne cachée dans la page n'y ajoute ni « 1 kg de caviar », ni une
quantité, ni une étape (critère 6). Une page qui publie sa recette (JSON-LD) se lit sans modèle. Une photo n'a
pas de texte à désigner : le modèle la recopie, et la personne relit le brouillon avant de le garder.

Quantités, unités, aliments, durées et appareils se lisent ensuite ici, comme pour une recette écrite à la
main (`ingredient_line`, `food_recognition`, `step_reading`) : le modèle n'en décide rien. Un mot que le foyer
a déjà rattaché à un aliment passe avant le référentiel : une ligne apprise n'est jamais redemandée.

Un texte qui contient plusieurs recettes (une tarte et sa pâte) en a des parties : le modèle ne désigne que le
segment où chacune commence, et le serveur y range les lignes et les étapes qu'il a retenues. Une partie ne
peut donc rien ajouter ; une réponse qui ne se range pas dans la source ne sépare rien.
"""

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from typing import Final

from popote_api.domain.recipes.durations import StepNature, TimeOrigin, rounded_minutes
from popote_api.domain.recipes.food_recognition import (
    Candidate,
    FoodIndex,
    Recognition,
    named_in_text,
    recognize,
)
from popote_api.domain.recipes.ingredient_line import LineShape, ParsedLine, heaviest_kilograms, read_line
from popote_api.domain.recipes.plausibility import MINIMUM_COOKING_MINUTES, CookedFood
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.domain.recipes.step_reading import ReadStep, StepReader
from popote_api.domain.recipes.web_page import WebRecipe

# Au-delà, une ligne collée est un paragraphe : ses phrases sont des segments, pour qu'une étape ou un
# ingrédient puisse en être un.
SEGMENT_MAX: Final = 300
PARTS_MAX: Final = 3
_SENTENCE_END: Final = re.compile(r"(?<=[.!?;])\s+")
# « 1. », « 2) » suivis d'une espace : « 1.5 kg » n'est pas un numéro de liste.
_LIST_NUMBER: Final = re.compile(r"(?<!\S)([0-9]{1,2})[.)](?=\s)")
_STEP_NUMBER: Final = re.compile(
    r"^(?:[ée]tape\s*[0-9]{1,2}\s*[:.)]?|[0-9]{1,2}[.)])(?:\s+|$)", re.IGNORECASE
)
_HEADING: Final = re.compile(r":\s*$")
_DECIMAL_POINT: Final = re.compile(r"(?<=[0-9])\.(?=[0-9])")
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SPACES: Final = re.compile(r"\s+")
_APOSTROPHES: Final = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'"})

# Une étape sur l'un d'eux peut laisser cru ce qu'elle cuit ; un blender ou un batteur ne cuit rien.
_HEATING: Final = frozenset({"four", "plaques", "micro_ondes", "air_fryer", "autocuiseur", "robot_cuiseur"})

_NUMBERS_IN_WORDS: Final = {
    1: "une?",
    2: "deux",
    3: "trois",
    4: "quatre",
    5: "cinq",
    6: "six",
    7: "sept",
    8: "huit",
    9: "neuf",
    10: "dix",
    11: "onze",
    12: "douze",
    13: "treize",
    14: "quatorze",
    15: "quinze",
    16: "seize",
    17: "dix[- ]sept",
    18: "dix[- ]huit",
    19: "dix[- ]neuf",
    20: "vingt",
}
# Ce qu'une étape cuit, pour la garde « pas assez cuit » ; lu sur des mots pliés (sans accents).
_COOKED_WORDS: Final = (
    (CookedFood.POULTRY, r"poulet|volaille|dinde|canard|pintade|chapon"),
    (CookedFood.PORK, r"porc|lardons?|saucisses?|chipolatas?|echine"),
    (CookedFood.GROUND_MEAT, r"hachee?s?|boulettes?"),
    (
        CookedFood.FISH,
        r"poissons?|saumon|cabillaud|thon|colin|merlu|truite|lieu|dorade|sardines?|maquereaux?",
    ),
    (CookedFood.EGG, r"oeufs?"),
)
_COOKS: Final = tuple(
    (food, re.compile(rf"\b(?:{words})\b"))
    for food, words in sorted(_COOKED_WORDS, key=lambda entry: -MINIMUM_COOKING_MINUTES[entry[0]])
)


class Failure(StrEnum):
    ILLEGIBLE = "illegible"
    TOO_LARGE = "too_large"


@dataclass(frozen=True, slots=True)
class Excerpt:
    segment: int  # à partir de 1
    text: str


@dataclass(frozen=True, slots=True)
class StepRange:
    first: int
    last: int


@dataclass(frozen=True, slots=True)
class PartStart:
    title: str
    first: int  # le segment où la partie commence


@dataclass(frozen=True, slots=True)
class Pointers:
    """Ce que le modèle désigne, ses prénoms déjà rendus."""

    title: str | None
    servings: int | None
    servings_segment: int | None
    ingredients: tuple[Excerpt, ...]
    steps: tuple[StepRange, ...]
    parts: tuple[PartStart, ...]


@dataclass(frozen=True, slots=True)
class Part:
    """Une des recettes d'un texte qui en contient plusieurs : ses lignes et ses étapes, par leur rang."""

    title: str
    lines: tuple[int, ...]
    steps: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Written:
    """Ce que la source écrit : le titre, les parts, le texte de chaque ingrédient et de chaque étape, et ses
    parties si elle contient plusieurs recettes."""

    title: str | None
    servings: int | None
    servings_written: bool
    lines: tuple[str, ...]
    steps: tuple[str, ...]
    parts: tuple[Part, ...] = ()


@dataclass(frozen=True, slots=True)
class ReadLine:
    text: str
    quantity: Decimal | None
    unit: str | None
    name: str | None
    recognition: Recognition | None


@dataclass(frozen=True, slots=True)
class ReadRecipeStep:
    text: str
    verb: str | None  # celui du référentiel
    nature: StepNature | None
    minutes: int | None
    time_origin: TimeOrigin | None
    appliance: str | None  # un code de `appliance_catalog`
    temperature_c: int | None
    cooks: CookedFood | None
    hands_minutes: int | None  # les gestes d'une étape sans toi, avant son attente


@dataclass(frozen=True, slots=True)
class Reading:
    title: str | None
    servings: int | None
    servings_origin: ServingsOrigin
    lines: tuple[ReadLine, ...]
    steps: tuple[ReadRecipeStep, ...]
    parts: tuple[Part, ...] = ()  # deux au moins, chacune avec une ligne ou une étape ; aucune sinon


def segments(text: str) -> tuple[str, ...]:
    """Les lignes non vides du texte, une liste numérotée écrite sur une ligne coupée avant chaque numéro, une
    ligne trop longue coupée en phrases."""
    found: list[str] = []
    for line in unicodedata.normalize("NFKC", text).splitlines():
        for item in _list_items(_clean(line)):
            if len(item) > SEGMENT_MAX:
                found.extend(sentence for sentence in _SENTENCE_END.split(item) if sentence)
            else:
                found.append(item)
    return tuple(found)


def without_step_number(text: str) -> str:
    """L'étape sans le numéro qui l'ouvre (« 1. », « 2) », « Étape 3 : ») : l'ordre des étapes le dit déjà."""
    return _STEP_NUMBER.sub("", text)


def written_by_pointers(source: Sequence[str], pointers: Pointers) -> Written:
    """Ce que les pointeurs désignent dans la source ; un pointeur qui n'y mène pas ne donne rien."""
    lines = [
        (excerpt, segment)
        for excerpt, segment in ((_clean(pointer.text), pointer.segment) for pointer in pointers.ingredients)
        if excerpt and _contains(_segment(source, segment), excerpt)
    ]
    steps = _steps(source, pointers.steps)
    return Written(
        title=_clean(pointers.title or "") or None,
        servings=pointers.servings,
        servings_written=pointers.servings is not None
        and _writes_number(_segment(source, pointers.servings_segment), pointers.servings),
        lines=tuple(excerpt for excerpt, _ in lines),
        steps=tuple(
            " ".join(filter(None, map(without_step_number, source[step.first - 1 : step.last])))
            for step in steps
        ),
        parts=_parts(
            pointers.parts,
            [segment for _, segment in lines],
            [step.first for step in steps],
            len(source),
        ),
    )


def written_by_web_recipe(recipe: WebRecipe) -> Written:
    return Written(
        title=_clean(recipe.title or "") or None,
        servings=recipe.servings,
        servings_written=recipe.servings is not None,
        lines=_cleaned_all(recipe.ingredients),
        steps=_cleaned_steps(recipe.steps),
    )


def written_by_model(title: str, servings: int | None, lines: Iterable[str], steps: Iterable[str]) -> Written:
    """Une recette que le modèle écrit lui-même (une invention, une correction), pour des parts que le
    serveur connaît et ne lui laisse pas changer ; `None` : des parts que personne n'a dites. Ses nombres
    décimaux prennent la virgule : la personne les lit en français."""
    return Written(
        title=_clean(title) or None,
        servings=servings,
        servings_written=servings is not None,
        lines=tuple(_DECIMAL_POINT.sub(",", line) for line in _cleaned_all(lines)),
        steps=tuple(_DECIMAL_POINT.sub(",", step) for step in _cleaned_steps(steps)),
    )


def written_by_transcription(
    title: str | None, servings: int | None, lines: Iterable[str], steps: Iterable[str]
) -> Written:
    """Une recette recopiée de photos par le modèle ; `servings` : le nombre de parts écrit, sinon `None`."""
    return Written(
        title=_clean(title or "") or None,
        servings=servings,
        servings_written=servings is not None,
        lines=_cleaned_all(lines),
        steps=_cleaned_steps(steps),
    )


def ingredient_names(written: Written) -> tuple[str, ...]:
    """Le nom de chaque ligne, tel que le foyer a pu l'apprendre."""
    return tuple(name for name in (read_line(text).name for text in written.lines) if name)


def named_foods(written: Written, foods: FoodIndex) -> tuple[Candidate, ...]:
    """Les aliments que le titre ou les étapes nomment sans les reprendre d'une ligne : une étape peut ajouter
    ce qu'aucune ligne ne dit (« Arrosez de lait »)."""
    text = "\n".join((written.title or "", *written.steps))
    return named_in_text(text, foods, covered=ingredient_names(written))


def read_recipe(
    written: Written, foods: FoodIndex, steps: StepReader, learned: Mapping[str, Candidate]
) -> Reading | Failure:
    """Les quantités, les aliments et les durées de ce que la source écrit ; rien de lisible : illisible.

    `learned` : l'aliment que le foyer a choisi pour un nom de ligne (`ingredient_names`).
    """
    lines = {
        rank: line
        for rank, line in enumerate(read_ingredient(text, foods, learned) for text in written.lines)
        if line is not None
    }
    recipe_steps = {
        rank: step
        for rank, step in enumerate(read_steps(written.steps, steps, written.servings, written.lines))
        if step is not None
    }
    if not lines and not recipe_steps:
        return Failure.ILLEGIBLE
    return Reading(
        title=written.title,
        servings=written.servings,
        servings_origin=ServingsOrigin.WRITTEN if written.servings_written else ServingsOrigin.ASSUMED,
        lines=tuple(lines.values()),
        steps=tuple(recipe_steps.values()),
        parts=_read_parts(written.parts, list(lines), list(recipe_steps)),
    )


def _clean(text: str) -> str:
    return _SPACES.sub(" ", _CONTROL.sub(" ", text)).strip()


def _cleaned_all(texts: Iterable[str]) -> tuple[str, ...]:
    return tuple(cleaned for cleaned in map(_clean, texts) if cleaned)


def _cleaned_steps(texts: Iterable[str]) -> tuple[str, ...]:
    return tuple(step for step in (without_step_number(_clean(text)) for text in texts) if step)


def _list_items(line: str) -> list[str]:
    """« Étapes : 1. Couper. 2. Cuire. » coupée avant chaque numéro d'une liste qui compte depuis 1, s'il y
    en a deux au moins ; la ligne entière sinon."""
    starts: list[int] = []
    for number in _LIST_NUMBER.finditer(line):
        if int(number.group(1)) == len(starts) + 1:
            starts.append(number.start())
    if len(starts) < 2:
        return [line] if line else []
    return [item for start, end in pairwise([0, *starts, len(line)]) if (item := line[start:end].strip())]


def _segment(source: Sequence[str], number: int | None) -> str:
    return source[number - 1] if number is not None and 1 <= number <= len(source) else ""


def _comparable(text: str) -> str:
    return _SPACES.sub(" ", unicodedata.normalize("NFKC", text).translate(_APOSTROPHES).casefold()).strip()


def _contains(segment: str, excerpt: str) -> bool:
    words = re.escape(_comparable(excerpt))
    return re.search(rf"(?<!\w){words}(?!\w)", _comparable(segment)) is not None


def _writes_number(segment: str, number: int) -> bool:
    folded = _unaccented(segment.casefold())
    in_words = _NUMBERS_IN_WORDS.get(number)
    return re.search(rf"(?<!\d){number}(?!\d)", folded) is not None or (
        in_words is not None and re.search(rf"\b(?:{in_words})\b", folded) is not None
    )


def _steps(source: Sequence[str], ranges: Iterable[StepRange]) -> list[StepRange]:
    """Chaque étape suit la précédente : une étape à l'envers, hors de la source ou qui reprend un segment
    déjà pris ne donne rien."""
    found: list[StepRange] = []
    taken = 0
    for step in ranges:
        if taken < step.first <= step.last <= len(source):
            found.append(step)
            taken = step.last
    return found


def _parts(
    starts: Sequence[PartStart],
    line_segments: Sequence[int],
    step_segments: Sequence[int],
    source_length: int,
) -> tuple[Part, ...]:
    """Chaque partie va de son premier segment au premier de la suivante ; ce qui précède la première lui
    revient. Des parties en désordre, hors de la source, sans titre ou trop nombreuses ne séparent rien."""
    titles = [_clean(start.title) for start in starts]
    firsts = [start.first for start in starts]
    if (
        not 2 <= len(starts) <= PARTS_MAX
        or not all(titles)
        or not 1 <= firsts[0]
        or firsts[-1] > source_length
        or any(first >= following for first, following in pairwise(firsts))
    ):
        return ()
    line_parts = [max(bisect_right(firsts, segment) - 1, 0) for segment in line_segments]
    step_parts = [max(bisect_right(firsts, segment) - 1, 0) for segment in step_segments]
    return tuple(
        Part(
            title,
            lines=tuple(rank for rank, part in enumerate(line_parts) if part == index),
            steps=tuple(rank for rank, part in enumerate(step_parts) if part == index),
        )
        for index, title in enumerate(titles)
    )


def _read_parts(
    parts: Iterable[Part], read_lines: Sequence[int], read_steps: Sequence[int]
) -> tuple[Part, ...]:
    """Les parties d'une lecture, aux rangs des lignes et des étapes lues ; une partie dont rien ne se lit
    est retirée, et il en faut deux pour séparer."""
    line_ranks = {written: read for read, written in enumerate(read_lines)}
    step_ranks = {written: read for read, written in enumerate(read_steps)}
    read = [
        Part(
            part.title,
            lines=tuple(line_ranks[rank] for rank in part.lines if rank in line_ranks),
            steps=tuple(step_ranks[rank] for rank in part.steps if rank in step_ranks),
        )
        for part in parts
    ]
    kept = tuple(part for part in read if part.lines or part.steps)
    return kept if len(kept) >= 2 else ()


def read_ingredient(text: str, foods: FoodIndex, learned: Mapping[str, Candidate]) -> ReadLine | None:
    """Une ligne d'ingrédient : sa quantité, son nom et l'aliment reconnu ; `None` pour un titre de partie."""
    parsed = read_line(text)
    if parsed.shape is LineShape.SECTION:
        return None
    return ReadLine(
        text=text,
        quantity=parsed.quantity,
        unit=parsed.unit,
        name=parsed.name or None,
        recognition=_recognition(parsed, foods, learned),
    )


def _recognition(
    parsed: ParsedLine, foods: FoodIndex, learned: Mapping[str, Candidate]
) -> Recognition | None:
    if not parsed.name:
        return None
    if (chosen := learned.get(parsed.name)) is not None:
        return Recognition((chosen,))
    return recognize(parsed.name, foods, parsed.forms)


def read_steps(
    texts: Sequence[str], reader: StepReader, servings: int | None, lines: Iterable[str]
) -> tuple[ReadRecipeStep | None, ...]:
    """Les étapes d'une recette, chacune lue après celles qui la précèdent (`StepReader.read_in_order`) :
    `None` pour un titre ou une phrase sans geste (« Bon appétit ! ») ; `servings` compte les crêpes d'une
    durée écrite par crêpe, la ligne pesée la plus lourde des `lines` pèse la pièce d'une durée par kilo."""
    readings = reader.read_in_order(texts, servings, kilograms=heaviest_kilograms(lines))
    return tuple(_recipe_step(text, read, reader) for text, read in zip(texts, readings, strict=True))


def _recipe_step(text: str, read: ReadStep, reader: StepReader) -> ReadRecipeStep | None:
    if not read.is_action:
        if reader.says_no_gesture(text) or _HEADING.search(text):
            return None
        # Un geste que le référentiel ne connaît pas (« Monter les blancs en neige ») reste une étape, aux
        # mains comme un tel geste dont la durée est écrite ; le brouillon demandera sa durée.
        return ReadRecipeStep(text, None, StepNature.HANDS, None, None, None, read.temperature_c, None, None)
    cooks = _cooks(text) if read.appliance in _HEATING else None
    minutes = None if read.minutes is None else rounded_minutes(read.minutes)
    # Une durée estimée ne se met pas elle-même « à vérifier » : elle tient la cuisson minimale de ce qu'elle
    # cuit. Une durée écrite trop courte reste telle quelle, et à vérifier.
    if minutes is not None and cooks is not None and read.time_origin is TimeOrigin.ESTIMATED:
        minutes = max(minutes, int(MINIMUM_COOKING_MINUTES[cooks]))
    return ReadRecipeStep(
        text=text,
        verb=read.verb,
        nature=read.nature,
        minutes=minutes,
        time_origin=read.time_origin,
        appliance=read.appliance,
        temperature_c=read.temperature_c,
        cooks=cooks,
        hands_minutes=None if read.hands_minutes is None else rounded_minutes(read.hands_minutes),
    )


def _cooks(text: str) -> CookedFood | None:
    """Le plus exigeant de ce que l'étape nomme : du poulet dans un steak haché se cuit comme du poulet."""
    folded = _unaccented(text.casefold())
    return next((food for food, pattern in _COOKS if pattern.search(folded)), None)


def _unaccented(text: str) -> str:
    return "".join(
        character
        for character in unicodedata.normalize("NFD", text.replace("œ", "oe"))
        if not unicodedata.combining(character)
    )
