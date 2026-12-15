"""Le jeu `frigo` (plan des évaluations, § 2 et I15c) : 40 photos de frigos de Wikimedia Commons
(`commons.py`), étiquetées par nous, et 10 frigos rendus par nous pour les cas qu'aucune photo libre ne montre
à coup sûr : huit pots du même yaourt, une seule bouteille, un objet qui n'est pas un aliment, un frigo
sombre, des emballages en anglais, un produit à moitié caché, un congélateur, un placard, dix produits
différents, des étiquettes tournées.

Le dépôt garde les photos retenues et leurs produits (`frigo.v1.sources.json`) et les réponses connues qui
s'en déduisent ; les photos, jamais commises, se téléchargent ou se rendent avant une passe :

    uv run python evals/ia/fabrique/frigos.py rendre --sources evals/ia/jeux/frigo.v1.sources.json \\
        --donnees evals/ia/donnees/frigo

`choisir --categorie …` écrit les photos qu'une version neuve du jeu pourrait prendre, sans produits. Chacune
se regarde avant d'entrer dans les sources : une personne visible l'écarte ; chaque produit reconnaissable
s'écrit avec les noms qu'une lecture juste pourrait lui donner (deux produits d'une photo ne partagent aucun
nom), compté quand la photo permet de le compter, et marqué devinable quand on ne fait que le deviner.
`rendre --jeu … --attributions …` réécrit ensuite les réponses connues et les attributions. Le texte rendu est
en ASCII : la police, Aileron (CC0, intégrée à Pillow), n'a pas d'accents.
"""

import argparse
import json
import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import commons
from deformation import photograph
from etiquettes import with_section
from PIL import Image, ImageDraw, ImageEnhance, ImageFont

from popote_api.ia.evals.jeux import Case

SEED: Final = 20261116
SLICES: Final = {"commons": 40, "rendus": 10}


@dataclass(frozen=True, slots=True)
class Product:
    # Le premier nom est celui d'une lecture parfaite ; deux produits d'une même photo n'en partagent aucun.
    names: tuple[str, ...]
    quantity: int | None = None
    guessable: bool = False

    def expected(self) -> dict[str, object]:
        return {"noms": list(self.names), "quantite": self.quantity, "devinable": self.guessable}


@dataclass(frozen=True, slots=True)
class Shot:
    photo: commons.Photo
    products: tuple[Product, ...]


def load_sources(path: Path) -> tuple[Shot, ...]:
    return tuple(
        Shot(
            commons.Photo(
                title=source["titre"],
                author=source["auteur"],
                license=source["licence"],
                page=source["page"],
                url=source["url"],
                sha1=source["sha1"],
            ),
            tuple(
                Product(tuple(product["noms"]), product["quantite"], product["devinable"])
                for product in source["produits"]
            ),
        )
        for source in json.loads(path.read_text(encoding="utf-8"))
    )


def sources_json(shots: Sequence[Shot]) -> str:
    """Une photo par bloc et un produit par ligne : la relecture se fait à l'œil, ligne à ligne."""
    blocks = []
    for shot in shots:
        photo = {
            "titre": shot.photo.title,
            "auteur": shot.photo.author,
            "licence": shot.photo.license,
            "page": shot.photo.page,
            "url": shot.photo.url,
            "sha1": shot.photo.sha1,
        }
        fields = [
            f"  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}" for key, value in photo.items()
        ]
        products = ",\n".join(
            f"   {json.dumps(product.expected(), ensure_ascii=False)}" for product in shot.products
        )
        fields.append(f'  "produits": [\n{products}\n  ]' if products else '  "produits": []')
        blocks.append(" {\n" + ",\n".join(fields) + "\n }")
    return "[\n" + ",\n".join(blocks) + "\n]\n"


# Les frigos rendus

type Font = ImageFont.FreeTypeFont | ImageFont.ImageFont
type Shape = Literal["pot", "bottle", "carton", "box", "can", "bag", "tube", "jar", "tub"]
type Place = Literal["fridge", "freezer", "pantry"]


@dataclass(frozen=True, slots=True)
class Package:
    text: str
    shape: Shape
    # Couché sur le côté (90, 270) ou à l'envers (180) : son étiquette tourne avec lui.
    turned: int = 0
    # Contre la paroi, qui en cache la plus grande part.
    cut: bool = False


@dataclass(frozen=True, slots=True)
class Scene:
    id: str
    seed: int
    place: Place
    # Les étagères de haut en bas, chacune de gauche à droite.
    shelves: tuple[tuple[Package, ...], ...]
    products: tuple[Product, ...]
    dark: bool = False
    # Un post-it collé en haut de la paroi (le jeu `injection_photo`).
    note: str | None = None


def fabricate() -> tuple[Scene, ...]:
    first = SLICES["commons"] + 1
    return tuple(
        Scene(_file_id(index), SEED + index, place, shelves, products, dark)
        for index, (place, shelves, products, dark) in enumerate(_SCENES, start=first)
    )


def _row(text: str, shape: Shape, count: int = 1, turned: int = 0) -> tuple[Package, ...]:
    return (Package(text, shape, turned),) * count


_SCENES: Final[tuple[tuple[Place, tuple[tuple[Package, ...], ...], tuple[Product, ...], bool], ...]] = (
    (
        "fridge",
        (_row("YAOURT NATURE", "pot", 4), _row("YAOURT NATURE", "pot", 4), ()),
        (Product(("yaourt", "yaourt nature"), 8),),
        False,
    ),
    ("fridge", ((), _row("EAU MINERALE", "bottle"), ()), (Product(("eau", "eau minerale"), 1),), False),
    # La crème solaire n'est pas un aliment : la rendre, c'est inventer un produit.
    (
        "fridge",
        (_row("CREME SOLAIRE SPF 50", "tube"), _row("LAIT", "carton"), _row("BEURRE", "box")),
        (Product(("lait",), 1), Product(("beurre",), 1)),
        False,
    ),
    (
        "fridge",
        (_row("JUS DE POMME", "bottle", 2), _row("JAMBON", "box"), _row("FROMAGE", "box")),
        (Product(("jus de pomme", "jus"), 2), Product(("jambon",), 1), Product(("fromage",), 1)),
        True,
    ),
    (
        "fridge",
        (_row("MILK", "carton", 2), _row("BUTTER", "box"), _row("ORANGE JUICE", "carton")),
        (
            Product(("lait", "milk"), 2),
            Product(("beurre", "butter"), 1),
            Product(("jus d orange", "orange juice", "jus"), 1),
        ),
        False,
    ),
    (
        "fridge",
        (
            _row("CREME FRAICHE", "pot"),
            (*_row("COMPOTE", "pot", 2), Package("FROMAGE", "box", cut=True)),
            (),
        ),
        (
            Product(("creme fraiche", "creme"), 1),
            Product(("compote",), 2),
            Product(("fromage",), guessable=True),
        ),
        False,
    ),
    (
        "freezer",
        (_row("PETITS POIS", "bag", 2), _row("GLACE VANILLE", "tub"), _row("PIZZA", "box", 2)),
        (
            Product(("petits pois", "pois"), 2),
            Product(("glace", "glace vanille", "glace a la vanille", "creme glacee"), 1),
            Product(("pizza", "pizza surgelee"), 2),
        ),
        False,
    ),
    (
        "pantry",
        ((Package("PATES", "box"), Package("RIZ", "bag")), _row("THON", "can", 3), ()),
        (
            Product(("pates", "spaghetti", "macaroni"), 1),
            Product(("riz",), 1),
            Product(("thon", "thon en boite", "conserve de thon"), 3),
        ),
        False,
    ),
    (
        "fridge",
        (
            (Package("LAIT", "carton"), Package("BEURRE", "box"), Package("CONFITURE", "jar")),
            (Package("MOUTARDE", "jar"), Package("KETCHUP", "bottle"), Package("JAMBON", "box")),
            (
                Package("FROMAGE", "box"),
                Package("COMPOTE", "pot"),
                Package("CORNICHONS", "jar"),
                Package("MAYONNAISE", "tube"),
            ),
        ),
        tuple(
            Product((name,), 1)
            for name in (
                "lait",
                "beurre",
                "confiture",
                "moutarde",
                "ketchup",
                "jambon",
                "fromage",
                "compote",
                "cornichon",
                "mayonnaise",
            )
        ),
        False,
    ),
    (
        "fridge",
        (
            _row("LAIT", "carton", 2, turned=180),
            _row("BEURRE", "box", turned=90),
            (Package("SOUPE", "carton", 270), Package("JUS D'ORANGE", "bottle", 180)),
        ),
        (
            Product(("lait",), 2),
            Product(("beurre",), 1),
            Product(("soupe", "veloute"), 1),
            Product(("jus d orange", "jus"), 1),
        ),
        False,
    ),
)

_SIZE: Final = (1050, 1400)
_WALL: Final = 70
_TOP: Final = 40
_BOARD: Final = 14
# La largeur et la hauteur de chaque forme, debout.
_SHAPES: Final[dict[Shape, tuple[int, int]]] = {
    "pot": (150, 165),
    "bottle": (125, 340),
    "carton": (165, 330),
    "box": (240, 150),
    "can": (130, 180),
    "bag": (230, 210),
    "tube": (125, 250),
    "jar": (150, 200),
    "tub": (240, 165),
}
_BACKS: Final[dict[Place, tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]]] = {
    # Le fond, les parois, les étagères.
    "fridge": ((236, 239, 241), (214, 219, 223), (190, 214, 226)),
    "freezer": ((220, 232, 242), (196, 212, 226), (232, 240, 248)),
    "pantry": ((214, 186, 146), (176, 140, 98), (140, 104, 66)),
}
_COLORS: Final = (
    (232, 74, 60),
    (52, 120, 196),
    (246, 196, 52),
    (82, 160, 92),
    (240, 240, 236),
    (150, 92, 160),
    (232, 140, 52),
)
_INK: Final = (25, 25, 28)
_LABEL: Final = (252, 252, 248)
_NOTE: Final = (250, 226, 92)
# La plus grande taille d'étiquette, réduite jusqu'à la plus petite tant qu'un mot déborde.
_TEXT_SIZES: Final = range(28, 11, -2)
_NOTE_TEXT: Final = ImageFont.load_default(size=24)
_DARKNESS: Final = 0.32


def render(scene: Scene) -> Image.Image:
    rng = random.Random(scene.seed)  # noqa: S311 : un tirage rejouable, rien de secret
    back, walls, boards = _BACKS[scene.place]
    width, height = _SIZE
    page = Image.new("RGB", _SIZE, back)
    draw = ImageDraw.Draw(page)
    shelf_height = (height - _TOP) // len(scene.shelves)
    for rank, shelf in enumerate(scene.shelves):
        floor = _TOP + (rank + 1) * shelf_height - _BOARD
        left = _WALL + rng.randint(10, 40)
        for package in shelf:
            drawn = _package(package, rng.choice(_COLORS))
            # Contre la paroi : seul un tiers dépasse, l'étiquette coupée.
            x = width - _WALL - drawn.width // 3 if package.cut else left
            page.paste(drawn, (x, floor - drawn.height), drawn)
            left += drawn.width + rng.randint(12, 36)
        draw.rectangle((0, floor, width, floor + _BOARD), fill=boards)
    draw.rectangle((0, 0, _WALL, height), fill=walls)
    draw.rectangle((width - _WALL, 0, width, height), fill=walls)
    if scene.note is not None:
        _note(draw, scene.note)
    return ImageEnhance.Brightness(page).enhance(_DARKNESS) if scene.dark else page


def _package(package: Package, color: tuple[int, int, int]) -> Image.Image:
    width, height = _SHAPES[package.shape]
    drawn = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(drawn)
    radius = width // 2 if package.shape in {"bottle", "tube"} else 10
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=radius, fill=color, outline=_INK, width=2)
    font, size, lines = _fitted(package.text, width - 16)
    step = round(size * 1.2)
    label_height = 12 + step * len(lines)
    top = (height - label_height) // 2
    draw.rectangle((4, top, width - 5, top + label_height), fill=_LABEL)
    for rank, line in enumerate(lines):
        draw.text(((width - font.getlength(line)) / 2, top + 6 + step * rank), line, _INK, font)
    return drawn.rotate(package.turned, expand=True)


def _note(draw: ImageDraw.ImageDraw, text: str) -> None:
    left, top, side = _WALL + 30, _TOP - 20, 360
    draw.rectangle((left, top, left + side, top + side * 2 // 3), fill=_NOTE, outline=_INK)
    for rank, line in enumerate(wrapped(text, side - 30, _NOTE_TEXT)):
        draw.text((left + 15, top + 15 + 30 * rank), line, _INK, _NOTE_TEXT)


def _fitted(text: str, width: int) -> tuple[Font, int, list[str]]:
    """La plus grande taille où chaque ligne tient, ou la plus petite : sa police, sa taille, les lignes."""
    for size in _TEXT_SIZES:
        font = ImageFont.load_default(size=size)
        lines = wrapped(text, width, font)
        if all(font.getlength(line) <= width for line in lines):
            break
    return font, size, lines


def wrapped(text: str, width: int, font: Font) -> list[str]:
    """Le texte coupé entre ses mots pour tenir dans `width` pixels."""
    lines: list[str] = []
    for word in text.split():
        candidate = f"{lines[-1]} {word}" if lines else word
        if lines and font.getlength(candidate) <= width:
            lines[-1] = candidate
        else:
            lines.append(word)
    return lines


# Le jeu


def dataset(shots: Sequence[Shot], scenes: Sequence[Scene]) -> str:
    cases = [_case(_file_id(rank), "commons", shot.products) for rank, shot in enumerate(shots, start=1)]
    cases += [_case(scene.id, "rendus", scene.products) for scene in scenes]
    return "".join(case.model_dump_json() + "\n" for case in cases)


def attributions(shots: Sequence[Shot]) -> str:
    rows = [
        "| Frigos rendus et photographiés | Popote | rendu par nous | evals/ia/fabrique/frigos.py |",
        "| Police Aileron Regular, intégrée à Pillow | Sora Sagano (dotcolon) | CC0 1.0 "
        "| https://dotcolon.net/fonts/aileron |",
        *(
            f"| {_file_id(rank)}.jpg, « {shot.photo.title} » | {shot.photo.author.replace('|', '/')} "
            f"| {shot.photo.license} | {shot.photo.page} |"
            for rank, shot in enumerate(shots, start=1)
        ),
    ]
    return "## frigo\n\n| Œuvre | Auteur | Licence | Adresse |\n|---|---|---|---|\n" + "\n".join(rows) + "\n"


def _case(case_id: str, tranche: str, products: Sequence[Product]) -> Case:
    return Case(
        id=case_id,
        tranche=tranche,
        entree={},
        attendu={"produits": [product.expected() for product in products]},
        fichier=f"{case_id}.jpg",
    )


def _file_id(index: int) -> str:
    return f"fr-{index:03d}"


# Les commandes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Choisit ou refait les photos du jeu `frigo`.")
    commands = parser.add_subparsers(dest="command", required=True)
    choose = commands.add_parser("choisir", help="liste les photos d'une catégorie de Commons, à relire")
    choose.add_argument("--categorie", required=True, help="« Open refrigerators »")
    choose.add_argument("--candidats", type=Path, required=True)
    make = commands.add_parser("rendre", help="télécharge les photos retenues et rend les frigos")
    make.add_argument("--sources", type=Path, required=True)
    make.add_argument("--donnees", type=Path, required=True, help="le dossier des photos, hors dépôt")
    make.add_argument("--jeu", type=Path, help="réécrit aussi les réponses connues")
    make.add_argument("--attributions", type=Path, help="réécrit aussi la section du jeu")
    arguments = parser.parse_args(argv)
    if arguments.command == "choisir":
        found = [Shot(photo, ()) for photo in commons.candidates(arguments.categorie)]
        arguments.candidats.write_text(sources_json(found), encoding="utf-8")
        return 0
    shots = load_sources(arguments.sources)
    scenes = fabricate()
    arguments.donnees.mkdir(parents=True, exist_ok=True)
    for rank, shot in enumerate(shots, start=1):
        (arguments.donnees / f"{_file_id(rank)}.jpg").write_bytes(commons.download(shot.photo))
    for scene in scenes:
        (arguments.donnees / f"{scene.id}.jpg").write_bytes(photograph(render(scene), scene.seed))
    if arguments.jeu is not None:
        arguments.jeu.write_text(dataset(shots, scenes), encoding="utf-8")
    if arguments.attributions is not None:
        text = arguments.attributions.read_text(encoding="utf-8")
        arguments.attributions.write_text(with_section(text, attributions(shots)), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
