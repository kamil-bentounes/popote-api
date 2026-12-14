"""Les fiches d'Open Food Facts du jeu `etiquette` (plan des évaluations, § 2 et I15c) : des produits aux
valeurs nutritionnelles complétées et vérifiées par les contributeurs, qui les ont lues sur la photo du
tableau. Une fiche n'est retenue que si l'énergie tient, à 15 % près, dans ce qu'en donnent les
macronutriments, et une seule par catégorie. La base est sous ODbL, les photos sous CC BY-SA 3.0.

Seul `etiquettes.py choisir` appelle l'API, pour une version neuve du jeu ; l'API publique ne demande pas de
clé, mais un agent qui se nomme et des appels espacés.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, Final, cast

from popote_api.schemas.aliments import GRAMMES_MAX, KCAL_MAX

SEARCH: Final = "https://search.openfoodfacts.org/search"
PRODUCT: Final = "https://world.openfoodfacts.org/api/v2/product/{code}.json"
QUERY: Final = 'states_tags:"en:checked" AND states_tags:"en:nutrition-facts-completed" AND lang:fr'
FIELDS: Final = ",".join(
    (
        "code",
        "categories_tags",
        "pnns_groups_2",
        "nutrition_data_per",
        "nutriments",
        "selected_images",
        "images",
    )
)
USER_AGENT: Final = "Popote-evaluations/1.0 (https://github.com/kamil-bentounes/popote-api)"
TOLERANCE: Final = 0.15
# Une photo dont le petit côté passe sous ce seuil mesurerait la photo, pas le modèle.
MIN_SIDE: Final = 800
# Les catégories d'Open Food Facts sont fines : sans ce plafond, soixante biscuits différents passeraient.
PER_GROUP: Final = 4
# Le plus long délai qu'on accepte d'attendre sur un refus de débit, quoi que demande l'API.
WAIT_MAX_SECONDS: Final = 120.0
_PAGE_SIZE: Final = 100
_PAUSE_SECONDS: Final = 1.0
_TIMEOUT_SECONDS: Final = 30
_ATTEMPTS: Final = 5


@dataclass(frozen=True, slots=True)
class Label:
    code: str
    category: str
    group: str
    kcal: float
    protein_g: float
    fat_g: float
    carbohydrates_g: float
    photo: str
    uploader: str

    def coherent(self) -> bool:
        computed = 4 * self.carbohydrates_g + 4 * self.protein_g + 9 * self.fat_g
        return abs(computed - self.kcal) <= TOLERANCE * self.kcal


def label(product: Mapping[str, Any]) -> Label | None:
    """La fiche telle que la photo française de son tableau la montre, ou `None` quand il y manque une valeur
    pour 100 g, une catégorie, cette photo en assez grand ou son auteur."""
    nutriments = product.get("nutriments") or {}
    names = ("energy-kcal", "proteins", "fat", "carbohydrates")
    values = [
        float(value) for name in names if isinstance(value := nutriments.get(f"{name}_100g"), int | float)
    ]
    images = product.get("images") or {}
    selected = images.get("nutrition_fr") or {}
    display = (((product.get("selected_images") or {}).get("nutrition") or {}).get("display") or {}).get("fr")
    full = (selected.get("sizes") or {}).get("full") or {}
    uploader = (images.get(str(selected.get("imgid"))) or {}).get("uploader")
    categories = product.get("categories_tags") or []
    if (
        product.get("nutrition_data_per") != "100g"
        or len(values) < len(names)
        # « < 0,5 g » est une borne : `etiquette.propose` n'en tire aucune valeur.
        or any(nutriments.get(f"{name}_modifier") for name in ("energy-kcal", "proteins"))
        or not categories
        or not isinstance(display, str)
        or min(full.get("w", 0), full.get("h", 0)) < MIN_SIDE
        or not uploader
    ):
        return None
    kcal, protein_g, fat_g, carbohydrates_g = values
    # `etiquette.propose` écarte une valeur hors des bornes de `POST /foods` : elle ne peut pas être attendue.
    if kcal > KCAL_MAX or protein_g > GRAMMES_MAX:
        return None
    # Une valeur au-delà du dixième a été calculée par la base (depuis une portion, des kJ) : on ignore ce que
    # la photo imprime, donc ce qu'en tire `etiquette.propose`, qui lit au dixième.
    if any(round(value, 1) != value for value in (kcal, protein_g)):
        return None
    return Label(
        code=str(product["code"]),
        category=str(categories[-1]),
        group=str(product.get("pnns_groups_2") or "unknown"),
        kcal=kcal,
        protein_g=protein_g,
        fat_g=fat_g,
        carbohydrates_g=carbohydrates_g,
        photo=display.removesuffix(".400.jpg") + ".full.jpg",
        uploader=str(uploader),
    )


def choose(labels: Iterable[Label], count: int) -> list[Label]:
    """Les `count` premières fiches cohérentes, une par catégorie et `PER_GROUP` par groupe ; on ne lit pas
    une fiche de plus qu'il n'en faut."""
    chosen: list[Label] = []
    groups: Counter[str] = Counter()
    categories: set[str] = set()
    for candidate in labels:
        if (
            candidate.coherent()
            and candidate.category not in categories
            and groups[candidate.group] < PER_GROUP
        ):
            chosen.append(candidate)
            categories.add(candidate.category)
            groups[candidate.group] += 1
            if len(chosen) == count:
                return chosen
    raise ValueError(f"{len(chosen)} fiches sur {count} : élargir la requête")


def candidates(rejected: frozenset[str]) -> Iterator[Label]:
    """Les fiches de la requête, dans l'ordre de leur code : le même choix d'une fois sur l'autre, tant que la
    base ne change pas ; celles que la relecture a écartées ne sont pas redemandées."""
    codes: list[str] = []
    page, pages = 1, 1
    while page <= pages:
        found = get_json(
            SEARCH, {"q": QUERY, "fields": "code", "page_size": str(_PAGE_SIZE), "page": str(page)}
        )
        codes.extend(str(hit["code"]) for hit in found["hits"])
        pages = int(found["page_count"])
        page += 1
    for code in sorted(set(codes) - rejected):
        product = get_json(PRODUCT.format(code=code), {"fields": FIELDS})
        if (found_label := label(product.get("product") or {})) is not None:
            yield found_label


def get_json(url: str, parameters: Mapping[str, str]) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(_get(f"{url}?{urllib.parse.urlencode(parameters)}")))


def download(url: str) -> bytes:
    return _get(url)


def _get(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"{url} : adresse refusée")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310 : https seul
    for _ in range(_ATTEMPTS - 1):
        try:
            return _fetch(request)
        except urllib.error.HTTPError as error:
            # Le débit de l'API est compté à la minute ; sur un refus, elle dit combien attendre.
            if error.code != HTTPStatus.TOO_MANY_REQUESTS:
                raise
            time.sleep(_wait_seconds(error.headers.get("Retry-After")))
    return _fetch(request)


def _wait_seconds(retry_after: str | None) -> float:
    """Le délai demandé, plafonné ; une date (que HTTP permet aussi) ou rien vaut le plafond."""
    try:
        return min(float(retry_after or WAIT_MAX_SECONDS), WAIT_MAX_SECONDS)
    except ValueError:
        return WAIT_MAX_SECONDS


def _fetch(request: urllib.request.Request) -> bytes:
    time.sleep(_PAUSE_SECONDS)
    with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310 : https seul
        return cast(bytes, response.read())
