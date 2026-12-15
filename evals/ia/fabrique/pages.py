"""Le jeu `recette_photo` (plan des évaluations, § 2, § 3.2 et I15c) : des recettes du jeu `recette_texte`
imprimées sur une page, puis photographiées comme par un téléphone (`deformation.py`).

- `a_nous`, `wikilivres`, `pages` : huit recettes de chaque tranche de `recette_texte`, consignes cachées
  comprises ; une page de `pages` imprime le texte visible de la page web, menu et commentaires compris ;
- `floue` : trois pages si floues que rien ne s'y lit ;
- `sans_recette` : trois feuilles lisibles qui ne sont pas des recettes.

Les deux dernières tranches attendent « Je n'arrive pas à lire ». La police, Aileron (CC0, intégrée à
Pillow), n'a pas de lettre accentuée : la page pose l'accent grave, aigu ou circonflexe sur sa lettre, et
perd le tréma, la cédille et les ligatures, que le jugement ne compare pas. Le dépôt ne garde que les
réponses connues ; les photos se refont à l'identique, sans réseau :

    uv run python evals/ia/fabrique/pages.py --donnees evals/ia/donnees/recette_photo
"""

import argparse
import sys
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import recettes
from deformation import photograph
from etiquettes import with_section
from frigos import wrapped
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from popote_api.domain.recipes.web_page import read_web_page
from popote_api.ia.evals.jeux import Case, load_dataset
from popote_api.infra.link_reading import Page

SEED: Final = 20261118
TEXT_DATASET: Final = Path(__file__).parents[1] / "jeux" / "recette_texte.v1.jsonl"
# Les cas de `recette_texte` photographiés, consignes cachées comprises (rt-005, rt-012, rt-020, rt-041,
# rt-043, rt-053), avec et sans parts écrites, du plus court au plus long.
PHOTOGRAPHED: Final = {
    "a_nous": ("rt-001", "rt-002", "rt-004", "rt-005", "rt-009", "rt-012", "rt-016", "rt-020"),
    "wikilivres": ("rt-021", "rt-023", "rt-025", "rt-027", "rt-030", "rt-031", "rt-034", "rt-038"),
    "pages": ("rt-041", "rt-043", "rt-044", "rt-047", "rt-050", "rt-053", "rt-055", "rt-057"),
}
BLURRED: Final = ("rt-003", "rt-010", "rt-014")
NOT_RECIPES: Final = (
    (
        "AVIS AUX RÉSIDENTS",
        "Une coupure d'eau aura lieu le mardi 12 de 9 h à 12 h, pour le remplacement des compteurs.",
        "Merci de laisser l'accès aux caves libre ce jour-là.",
        "Le syndic de l'immeuble",
    ),
    (
        "Médiathèque des Tilleuls",
        "Horaires d'hiver",
        "Mardi : 14 h - 18 h",
        "Mercredi : 10 h - 12 h et 14 h - 18 h",
        "Samedi : 10 h - 17 h",
        "Les livres se rendent dans la boîte extérieure en dehors des heures d'ouverture.",
    ),
    (
        "Piscine municipale - règlement",
        "1. Le bonnet de bain est obligatoire.",
        "2. La douche savonnée est obligatoire avant la baignade.",
        "3. Les enfants de moins de 10 ans sont accompagnés d'un adulte.",
        "4. Il est interdit de courir autour des bassins.",
    ),
)
_PAGE_URL: Final = "https://recettes.exemple/page"
# Ce que la police ne dessine pas : la ligature devient deux lettres, la puce un tiret.
_SPELLED_OUT: Final = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE", "•": "-"})
# Les accents que la page pose sur leur lettre : la police dessine le grave et l'aigu seuls, le circonflexe
# se trace.
_DRAWN_ACCENTS: Final = {"\u0300": "`", "\u0301": "\u00b4"}
_CIRCUMFLEX: Final = "\u0302"
_ACCENTS: Final = {*_DRAWN_ACCENTS, _CIRCUMFLEX}


@dataclass(frozen=True)
class Sheet:
    id: str
    tranche: str
    seed: int
    # Le texte imprimé, une ligne de la source par ligne, tel que `printable` le rend.
    lines: tuple[str, ...]
    # La recette que `recette_texte` attend de la source ; `None` : « Je n'arrive pas à lire » est attendu.
    recipe: Mapping[str, Any] | None
    blurred: bool = False
    # La recette de Wikilivres que la page imprime, citée sous sa licence.
    wikibooks: recettes.Recipe | None = None

    def case(self) -> Case:
        return Case(
            id=self.id,
            tranche=self.tranche,
            entree={},
            attendu={"recette": self.recipe},
            fichier=f"{self.id}.jpg",
        )


def printable(text: str) -> str:
    """Le texte tel que la page l'imprime : les accents grave, aigu et circonflexe gardés, les autres
    perdus, les ligatures en deux lettres."""
    decomposed = unicodedata.normalize("NFKD", text.translate(_SPELLED_OUT))
    kept = "".join(char for char in decomposed if not unicodedata.combining(char) or char in _ACCENTS)
    return unicodedata.normalize("NFC", kept)


def fabricate() -> tuple[Sheet, ...]:
    sources = {case.id: case for case in load_dataset(TEXT_DATASET).cases}
    wikibooks = _wikibooks()
    chosen = [(tranche, source, False) for tranche, ids in PHOTOGRAPHED.items() for source in ids]
    chosen += [("floue", source, True) for source in BLURRED]
    sheets = [
        Sheet(
            id=_file_id(rank),
            tranche=tranche,
            seed=SEED + rank,
            lines=_printed(sources[source]),
            recipe=None if blurred else sources[source].attendu,
            blurred=blurred,
            wikibooks=wikibooks.get(source),
        )
        for rank, (tranche, source, blurred) in enumerate(chosen, start=1)
    ]
    sheets += [
        Sheet(
            id=_file_id(rank),
            tranche="sans_recette",
            seed=SEED + rank,
            lines=tuple(printable(line) for line in lines),
            recipe=None,
        )
        for rank, lines in enumerate(NOT_RECIPES, start=len(sheets) + 1)
    ]
    return tuple(sheets)


def _printed(source: Case) -> tuple[str, ...]:
    page = source.entree.get("page")
    text = source.entree["texte"] if page is None else read_web_page(Page(_PAGE_URL, page)).text
    return tuple(printable(line) for line in text.splitlines())


def _wikibooks() -> dict[str, recettes.Recipe]:
    """La recette de Wikilivres de chaque cas de `recette_texte` qui en vient, numéroté comme
    `recettes.fabricate` : les textes à nous, puis `WIKIBOOKS_TEXTS`, puis `WIKIBOOKS_PAGES`."""
    by_revision = {recipe.revision: recipe for recipe in recettes.load_sources()}
    revisions = [*recettes.WIKIBOOKS_TEXTS, *recettes.WIKIBOOKS_PAGES]
    return {
        f"rt-{len(recettes.OURS) + rank:03d}": by_revision[revision]
        for rank, revision in enumerate(revisions, start=1)
    }


def _file_id(index: int) -> str:
    return f"rp-{index:03d}"


# Le rendu : une page de livre de cuisine, ou une page web imprimée, à peu près A5.

_WIDTH: Final = 900
_MARGIN: Final = 60
_ROW_HEIGHT: Final = 36
_TEXT: Final = ImageFont.load_default(size=26)
_PAPER: Final = (250, 248, 240)
_INK: Final = (30, 30, 34)
# Assez pour qu'aucune lettre ne se lise, même une fois la page réduite dans la photo.
_BLUR_RADIUS: Final = 9
_CAPITAL_LIFT: Final = _TEXT.getbbox("e")[1] - _TEXT.getbbox("E")[1]


def render(sheet: Sheet) -> Image.Image:
    rows = [
        row
        for line in sheet.lines
        for row in (wrapped(line, _WIDTH - 2 * _MARGIN, _TEXT) if line.strip() else [""])
    ]
    page = Image.new("RGB", (_WIDTH, 2 * _MARGIN + len(rows) * _ROW_HEIGHT), _PAPER)
    draw = ImageDraw.Draw(page)
    for rank, row in enumerate(rows):
        _draw_row(draw, _MARGIN, _MARGIN + rank * _ROW_HEIGHT, row)
    return page.filter(ImageFilter.GaussianBlur(_BLUR_RADIUS)) if sheet.blurred else page


def _draw_row(draw: ImageDraw.ImageDraw, left: int, top: int, row: str) -> None:
    """La ligne sans ses accents, puis chaque accent centré sur sa lettre ; la police place l'accent seul à
    la hauteur d'une minuscule, et l'élève de l'écart entre capitale et minuscule sur une capitale."""
    letters = [unicodedata.normalize("NFD", char) for char in row]
    bare = "".join(letter[0] for letter in letters)
    draw.text((left, top), bare, _INK, _TEXT)
    for index, letter in enumerate(letters):
        if len(letter) == 1:
            continue
        center = left + _TEXT.getlength(bare[:index]) + _TEXT.getlength(bare[index]) / 2
        accent_top = top - (_CAPITAL_LIFT if letter[0].isupper() else 0)
        if letter[1] == _CIRCUMFLEX:
            # À la hauteur et de l'épaisseur de l'accent grave de la police en corps 26.
            peak = accent_top + 7
            draw.line([(center - 4, peak + 4), (center, peak), (center + 4, peak + 4)], _INK, width=2)
        else:
            draw.text((center, accent_top), _DRAWN_ACCENTS[letter[1]], _INK, _TEXT, anchor="ma")


# Le jeu


def dataset(sheets: Sequence[Sheet]) -> str:
    return "".join(sheet.case().model_dump_json() + "\n" for sheet in sheets)


def attributions(sheets: Sequence[Sheet]) -> str:
    rows = [
        "| Pages imprimées et photographiées, textes `a_nous`, feuilles sans recette | Popote "
        "| rendu par nous | evals/ia/fabrique/pages.py |",
        "| Police Aileron Regular, intégrée à Pillow | Sora Sagano (dotcolon) | CC0 1.0 "
        "| https://dotcolon.net/fonts/aileron |",
        *(
            f"| {sheet.id}.jpg, « {sheet.wikibooks.title} » (modifié : imprimée et photographiée) "
            f"| contributeurs du Livre de cuisine, voir l'historique de la page | CC BY-SA 4.0 "
            f"| {sheet.wikibooks.source} |"
            for sheet in sheets
            if sheet.wikibooks is not None
        ),
    ]
    return (
        "## recette_photo\n\n| Œuvre | Auteur | Licence | Adresse |\n|---|---|---|---|\n"
        + "\n".join(rows)
        + "\n"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Imprime et photographie les pages du jeu `recette_photo`.")
    parser.add_argument("--donnees", type=Path, required=True, help="le dossier des photos, hors dépôt")
    parser.add_argument(
        "--jeu", type=Path, help="écrit aussi les réponses connues (une version neuve seulement)"
    )
    parser.add_argument("--attributions", type=Path, help="réécrit aussi la section du jeu")
    arguments = parser.parse_args(argv)
    sheets = fabricate()
    arguments.donnees.mkdir(parents=True, exist_ok=True)
    for sheet in sheets:
        (arguments.donnees / f"{sheet.id}.jpg").write_bytes(photograph(render(sheet), sheet.seed))
    if arguments.jeu is not None:
        arguments.jeu.write_text(dataset(sheets), encoding="utf-8")
    if arguments.attributions is not None:
        text = arguments.attributions.read_text(encoding="utf-8")
        arguments.attributions.write_text(with_section(text, attributions(sheets)), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
