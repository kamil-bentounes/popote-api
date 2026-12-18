"""La recette publiée par une page web : le bloc JSON-LD `schema.org/Recipe`, à défaut le texte de la page.

Portage de `worker/src/jsonld.ts`. Les sites publient ce bloc pour être lus par des machines : on le lit,
et l'on ne devine jamais une recette dans le HTML ; une page sans bloc ne rend que son texte, que la lecture
confie au modèle. Tout ce qui sort d'ici est une donnée. La photo n'est jamais lue ici : son adresse n'est
gardée que si un lien vers elle se lirait (`check_address`).

Les parcours du JSON sont itératifs : un bloc que `json.loads` accepte peut être assez imbriqué pour faire
déborder la pile d'un parcours récursif.
"""

import json
import math
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from itertools import chain, islice
from typing import NoReturn
from urllib.parse import quote, urljoin, urlsplit

from popote_api.domain.recipes.titles import clean_title
from popote_api.infra.link_reading import LinkRefused, Page, check_address

type JsonObject = dict[str, object]

JSON_LD = "application/ld+json"
MAX_SERVINGS = 50
SKIPPED_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})
BLOCK_TAGS = frozenset(
    {
        "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption", "figure", "footer",
        "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
        "table", "td", "th", "title", "tr", "ul",
    }
)  # fmt: skip
NAMED_ENTITIES = {
    "amp": "&", "quot": '"', "apos": "'", "lt": "<", "gt": ">", "nbsp": "\u00a0",
    "rsquo": "\u2019", "lsquo": "\u2018", "laquo": "«", "raquo": "»", "hellip": "…",
    "ndash": "\u2013", "mdash": "—",
    "eacute": "é", "egrave": "è", "ecirc": "ê", "euml": "ë", "agrave": "à", "acirc": "â",
    "ccedil": "ç", "icirc": "î", "iuml": "ï", "ocirc": "ô", "ucirc": "û", "ugrave": "ù",
    "oelig": "œ", "deg": "°",
}  # fmt: skip
ENTITY = re.compile(r"&(#x[0-9a-f]+|#[0-9]+|[a-z]+);", re.IGNORECASE)
ISO_DURATION = re.compile(r"P(?:([0-9]+)D)?T?(?:([0-9]+)H)?(?:([0-9]+)M)?", re.IGNORECASE)
# Prendre le premier nombre est faux sur « 1 tarte pour 8 personnes » : celui qui porte le mot passe d'abord.
SERVINGS_PATTERNS = (
    # Sans le regard arrière ni les quantificateurs possessifs, une longue suite de chiffres coûte un temps
    # quadratique.
    re.compile(
        r"(?<![0-9])([0-9]++)\s*+(?:à\s*+[0-9]++\s*+)?(?:personnes?|parts?|portions?|convives?)",
        re.IGNORECASE,
    ),
    re.compile(r"pour\s+([0-9]+)", re.IGNORECASE),
    re.compile(r"([0-9]+)"),
)
# Le HTML que des sites laissent dans une étape (HelloFresh : `<ul><li>…</li></ul>`) : un bloc finit une
# ligne, donc une étape, et les autres balises (`<strong>`) s'ôtent.
STEP_BLOCK_TAG = re.compile(r"</?(?:br|dd|div|dt|h[1-6]|li|ol|p|tr|ul)\b[^<>]*>", re.IGNORECASE)
STEP_TAG = re.compile(r"</?[a-z][a-z0-9]*\b[^<>]*>", re.IGNORECASE)
SPACES = re.compile(r"[^\S\n]+")
LINE_BREAKS = re.compile(r"\r?\n+")
NUMBERED_STEP = re.compile(r"(?=(?:^|\s)(?:Étape|Etape)\s*[0-9]+)", re.IGNORECASE)
STEP_PREFIX = re.compile(r"^\s*(?:Étape|Etape)\s*[0-9]+\s*[:.\u2013-]?\s*", re.IGNORECASE)
# Les rubriques de l'étiquette d'un produit emballé : HelloFresh publie ses produits « en extra » comme des
# recettes, l'étiquette pour étapes. Une recette peut dire comment se conserver, pas deux de ces rubriques.
LABEL_HEADINGS = tuple(
    re.compile(rf"^{heading}\b[^:]{{0,40}}:", re.IGNORECASE)
    for heading in (r"ingr[ée]dients", "conservation", r"service\s+consommateurs?")
)
MIN_LABEL_HEADINGS = 2
LOOKS_LIKE_AN_IMAGE = re.compile(r"\.(?:jpe?g|png|webp|avif|gif)(?:[?#]|$)", re.IGNORECASE)
MAX_IMAGE_DEPTH = 3
# Chaque adresse vérifiée coûte quelques microsecondes : une page de 2 Mo en aligne des centaines de milliers.
MAX_IMAGE_CANDIDATES = 10
# Les caractères qu'une adresse garde tels quels ; les autres (espace, non ASCII) sont encodés en `%XX`.
URL_CHARACTERS = "".join(chr(code) for code in range(0x21, 0x7F))
# Au-delà, un nombre ne sert à rien ici, et `int` refuse un texte de plus de 4 300 chiffres.
MAX_DIGITS = 8


@dataclass(frozen=True)
class WebRecipe:
    """Ce que le bloc publie. La source est le domaine : l'éditeur déclaré (« Anonyme », une URL de schéma) et
    l'auteur ne disent pas d'où vient la recette."""

    url: str
    title: str | None
    source_name: str
    servings: int | None
    total_minutes: int | None
    preparation_minutes: int | None
    cooking_minutes: int | None
    ingredients: tuple[str, ...]
    steps: tuple[str, ...]
    license: str | None


@dataclass(frozen=True)
class WebPage:
    recipe: WebRecipe | None
    text: str
    image_url: str | None


def read_web_page(page: Page) -> WebPage:
    """La recette de la page, son texte et sa photo. Calcul pur, borné par la taille d'une page lue (2 Mo)."""
    parser = _PageParser()
    parser.feed(page.html)
    parser.close()
    recipe, recipe_image = _first_recipe(parser.blocks, page.url) or (None, None)
    candidates = chain(
        islice(_image_candidates(recipe_image, _nodes(parser.blocks)), MAX_IMAGE_CANDIDATES),
        filter(None, [parser.og_image]),
    )
    checked = (_checked_image(candidate, page.url) for candidate in candidates)
    return WebPage(recipe, parser.text(), next(filter(None, checked), None))


def decode_entities(text: str) -> str:
    """Les entités HTML que le JSON-LD a gardées (« &amp; », « &#039; », « &eacute; »). Deux passes, pour
    l'échappement double ; une entité inconnue reste visible plutôt qu'un caractère inventé."""
    for _ in range(2):
        text = ENTITY.sub(_entity, text)
    return text


def _entity(match: re.Match[str]) -> str:
    code = match[1]
    if not code.startswith("#"):
        return NAMED_ENTITIES.get(code.lower(), match[0])
    point = _number(code[2:], 16) if code[1] in "xX" else _number(code[1:])
    # Une moitié de paire de substitution n'est pas un caractère : l'entité reste plutôt qu'un « � ».
    if point is None or not 0 < point < 0x110000 or 0xD800 <= point <= 0xDFFF:
        return match[0]
    return chr(point)


def _number(digits: str, base: int = 10) -> int | None:
    significant = digits.lstrip("0") or "0"
    return int(significant, base) if len(significant) <= MAX_DIGITS else None


class _PageParser(HTMLParser):
    """Un seul passage : les blocs JSON-LD, la photo `og:image` et le texte visible."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[object] = []
        self.og_image: str | None = None
        self._json: list[str] | None = None
        self._skipped_depth = 0
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and any(name == "type" and _is_json_ld(value) for name, value in attrs):
            self._json = []
        if tag in SKIPPED_TAGS:
            self._skipped_depth += 1
        elif tag == "meta":
            self.og_image = self.og_image or _og_image(dict(attrs))
        if tag in BLOCK_TAGS:
            self._text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIPPED_TAGS and self._skipped_depth:
            self._skipped_depth -= 1
        if tag == "script" and self._json is not None:
            self._add_block("".join(self._json))
            self._json = None
        if tag in BLOCK_TAGS:
            self._text.append("\n")

    def handle_data(self, data: str) -> None:
        if self._json is not None:
            self._json.append(data)
        elif not self._skipped_depth:
            self._text.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self._text).split("\n"))
        return "\n".join(line for line in lines if line)

    def _add_block(self, text: str) -> None:
        try:
            self.blocks.append(json.loads(text, parse_constant=_refuse_constant))
        except (ValueError, RecursionError):
            # Les sites publient des blocs cassés : les autres blocs de la page restent lisibles.
            return


def _is_json_ld(value: str | None) -> bool:
    return value is not None and value.split(";")[0].strip().lower() == JSON_LD


def _og_image(attrs: dict[str, str | None]) -> str | None:
    name = attrs.get("property") or attrs.get("name") or ""
    return attrs.get("content") if name.strip().lower() == "og:image" else None


def _refuse_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} n'est pas du JSON")


def _objects(value: object) -> Iterator[JsonObject]:
    """Chaque objet du JSON, dans l'ordre du document."""
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            yield current
            pending.extend(reversed(current.values()))
        elif isinstance(current, list):
            pending.extend(reversed(current))


def _nodes(blocks: list[object]) -> dict[str, JsonObject]:
    """Les objets nommés par un `@id`, dans tous les blocs de la page, pour suivre les renvois.

    Un objet qui ne porte que son `@id` est un renvoi, pas un nœud : dans un graphe Yoast, l'`Article` renvoie
    à la photo avant que l'`ImageObject` complet n'arrive."""
    nodes: dict[str, JsonObject] = {}
    for candidate in _objects(blocks):
        node_id = candidate.get("@id")
        if isinstance(node_id, str) and candidate.keys() != {"@id"}:
            nodes.setdefault(node_id, candidate)
    return nodes


def _first_recipe(blocks: list[object], url: str) -> tuple[WebRecipe, object] | None:
    """La première recette exploitable et la valeur de son `image`."""
    for candidate in _objects(blocks):
        kind = candidate.get("@type")
        if kind != "Recipe" and not (isinstance(kind, list) and "Recipe" in kind):
            continue
        steps = _steps(candidate.get("recipeInstructions"))
        ingredients = _ingredients(_first_present(candidate, "recipeIngredient", "ingredients"))
        # Un titre seul n'est pas une recette : mieux vaut lire le texte de la page.
        if steps and ingredients and not _is_a_label(steps):
            title = _text(candidate.get("name"))
            recipe = WebRecipe(
                url=url,
                title=None if title is None else clean_title(title),
                source_name=(urlsplit(url).hostname or "").removeprefix("www."),
                servings=_servings(candidate.get("recipeYield")),
                total_minutes=_minutes(candidate.get("totalTime")),
                preparation_minutes=_minutes(candidate.get("prepTime")),
                cooking_minutes=_minutes(candidate.get("cookTime")),
                ingredients=ingredients,
                steps=steps,
                license=_text(candidate.get("license")),
            )
            return recipe, candidate.get("image")
    return None


def _is_a_label(steps: tuple[str, ...]) -> bool:
    headings = sum(any(heading.match(step) for step in steps) for heading in LABEL_HEADINGS)
    return headings >= MIN_LABEL_HEADINGS


def _first_present(value: JsonObject, *keys: str) -> object:
    return next((value[key] for key in keys if value.get(key) is not None), None)


def _text(value: object) -> str | None:
    """Une chaîne, la première d'une liste, ou le `name`, l'`@id` ou le `text` d'un objet."""
    while True:
        if isinstance(value, str):
            return decode_entities(value).strip() or None
        if isinstance(value, list) and value:
            value = value[0]
        elif isinstance(value, dict):
            value = _first_present(value, "name", "@id", "text")
        else:
            return None


def _steps(value: object) -> tuple[str, ...]:
    """`recipeInstructions` : une chaîne, une liste de chaînes, des `HowToStep`, des `HowToSection`."""
    steps: list[str] = []
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            steps.extend(_split_steps(decode_entities(current)))
        elif isinstance(current, list):
            pending.extend(reversed(current))
        elif isinstance(current, dict):
            if current.get("itemListElement") is not None:
                pending.append(current["itemListElement"])
            else:
                steps.extend(_split_steps(_text(_first_present(current, "text", "name"))))
    return tuple(steps)


def _split_steps(text: str | None) -> Iterator[str]:
    """Le texte arrive décodé : le décoder encore ferait deux passes de plus à un `HowToStep` qu'à une chaîne.

    Une chaîne qui porte toute la recette se coupe aux lignes ou aux étapes numérotées, jamais au point
    (« 180 °C. »). Ses balises d'abord : un élément de liste ou un paragraphe est une ligne."""
    if not text:
        return
    text = SPACES.sub(" ", STEP_TAG.sub("", STEP_BLOCK_TAG.sub("\n", text)))
    pieces = LINE_BREAKS.split(text) if "\n" in text else NUMBERED_STEP.split(text)
    for piece in pieces:
        step = STEP_PREFIX.sub("", piece).strip()
        if len(step) > 2:
            yield step


def _ingredients(value: object) -> tuple[str, ...]:
    entries = value if isinstance(value, list) else [value]
    return tuple(text for entry in entries if (text := _text(entry)) and len(text) > 1)


def _minutes(value: object) -> int | None:
    """Des minutes, ou la durée ISO 8601 de schema.org (`PT1H30M`, `P0DT0H45M`)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return round(value) if math.isfinite(value) and value >= 0 else None
    if not isinstance(value, str) or (match := ISO_DURATION.search(value)) is None or not any(match.groups()):
        return None
    days, hours, minutes = (_number(group or "0") for group in match.groups())
    if days is None or hours is None or minutes is None:
        return None
    return days * 1440 + hours * 60 + minutes


def _servings(value: object) -> int | None:
    """`recipeYield` : « 4 », « 4 personnes », « pour 6 », « 1 tarte pour 8 personnes ». Au-delà de 50, c'est
    un poids ou un volume, pas un nombre de parts."""
    for entry in value if isinstance(value, list) else [value]:
        if isinstance(entry, bool):
            continue
        if isinstance(entry, int | float):
            counts: Iterable[int | None] = [round(entry) if math.isfinite(entry) else None]
        elif isinstance(entry, str):
            counts = (_number(match[1]) for pattern in SERVINGS_PATTERNS if (match := pattern.search(entry)))
        else:
            continue
        for count in counts:
            if count is not None and 1 <= count <= MAX_SERVINGS:
                return count
    return None


def _image_candidates(value: object, nodes: dict[str, JsonObject]) -> Iterator[str]:
    """Les adresses de la photo, dans l'ordre où le site les met en avant.

    `image` s'écrit en adresse, en liste, en `ImageObject` (`url` puis `contentUrl`, toutes deux candidates :
    un `url` vide ou en `data:` ne doit pas cacher un `contentUrl` valide), ou en renvoi `@id` vers le graphe.
    Un renvoi introuvable n'est gardé que s'il finit comme une image : sinon c'est l'ancre d'une page."""
    pending = [(value, 0)]
    while pending:
        current, depth = pending.pop()
        if depth > MAX_IMAGE_DEPTH:
            continue
        if isinstance(current, str):
            yield decode_entities(current)
        elif isinstance(current, list):
            pending.extend((item, depth + 1) for item in reversed(current))
        elif isinstance(current, dict):
            urls = (current.get("url"), current.get("contentUrl"))
            direct = [url for url in urls if isinstance(url, str) and url.strip()]
            node_id = current.get("@id")
            if direct:
                yield from map(decode_entities, direct)
            elif isinstance(node_id, str):
                node = nodes.get(node_id)
                if node is not None and node is not current:
                    pending.append((node, depth + 1))
                elif LOOKS_LIKE_AN_IMAGE.search(node_id):
                    yield decode_entities(node_id)


def _checked_image(candidate: str, page_url: str) -> str | None:
    """L'adresse absolue de la photo, en https, si un lien vers elle se lirait."""
    candidate = candidate.strip()
    if not candidate or not candidate.isprintable():
        return None
    try:
        parts = urlsplit(urljoin(page_url, candidate))
        # Le navigateur passerait en https de toute façon : l'appli est servie en https.
        url = parts._replace(scheme="https").geturl() if parts.scheme == "http" else parts.geturl()
        return check_address(quote(url, safe=URL_CHARACTERS)).url
    except (ValueError, LinkRefused):
        return None
