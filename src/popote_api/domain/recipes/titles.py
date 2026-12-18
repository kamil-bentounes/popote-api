"""Le titre d'une recette, sans ce que le site y a collé pour les moteurs de recherche : portage de
`titrePropre` (`worker/src/partage/texte.ts`), que l'ingestion du catalogue applique déjà. Les entités sont
décodées avant, à la lecture de la page.

Prudent : un titre qui ne ressemble à aucun motif passe tel quel, et un nettoyage qui ne laisserait pas trois
caractères rend le titre d'origine.
"""

import re
from typing import Final

# Ce qui sépare le nom du plat de ce que le site y a collé ; le tiret doit être entouré d'espaces
# (« Saint-Jacques » n'est pas un séparateur). Une fin ne franchit ni un séparateur ni un tel tiret : sans
# cela, la coupe démarrerait à la première virgule du nom du plat.
_SEPARATOR: Final = r"\s*(?:[:|\u2013\u2014,]|\s-)\s*"
_BODY: Final = r"(?:(?!\s-\s)[^:|\u2013\u2014,])*"
_BRAND: Final = (
    r"(?:cookeo|cook ?expert|thermomix|companion|monsieur cuisine|air ?fryer|marmiton|ptitchef|cuisineaz|jow"
    r"|digicook)"
)
# La marque du distributeur que jow.fr sème dans le plat (« Bouillon de légumes U façon ramen, oeufs U
# Bleu-Blanc-Cœur pochés ») : « U » seul en capitale, sauf une forme (« en U »), et le label de l'élevage.
RETAILER_BRAND: Final = re.compile(r"(?<!\b[Ee]n)\s(?:U|Bleu-Blanc-C(?:œ|oe)ur)(?=[\s,;.]|\Z)")

# La fiche dit déjà les parts : « | 4 portions », « 4 portions » ou « pour 6 personnes » en fin n'est pas
# le plat.
_SERVINGS_ENDING: Final = re.compile(
    rf"(?:{_SEPARATOR}|\s+)(?:pour\s+)?[0-9]+\s*(?:portions?|personnes?|parts?)\s*\Z", re.IGNORECASE
)
# « Recette inspirée de… » collé au plat sans séparateur (HelloFresh) ; avant `_RECIPE_ENDING`, que ce
# « recette » ferait couper dès la première virgule du titre.
_INSPIRED_ENDING: Final = re.compile(rf"\s+recettes?\s+inspir{_BODY}\Z", re.IGNORECASE)
_RECIPE_ENDING: Final = re.compile(rf"{_SEPARATOR}{_BODY}\brecettes?\b{_BODY}\Z", re.IGNORECASE)
_RECIPE_PARENTHESIS: Final = re.compile(r"\s*\([^()]*\brecettes?\b[^()]*\)\s*\Z", re.IGNORECASE)
_BRAND_ENDING: Final = re.compile(rf"{_SEPARATOR}{_BRAND}\s*\Z", re.IGNORECASE)
# Un slogan commence par un article ; pas après une virgule : « Saumon, la sauce à l'aneth » est le plat.
_SLOGAN_ENDING: Final = re.compile(
    rf"\s*(?:[:|\u2013\u2014]|\s-)\s*(?:l['’]|(?:la|le|les|un|une|des|mon|ma|mes|notre|nos)\s){_BODY}\Z",
    re.IGNORECASE,
)
_RECIPE_OPENING: Final = re.compile(
    r"\A(?:(?:la|ma|notre|une|les|mes|nos)\s+(?:(?:meilleures?|vraies?|véritables?|bonnes?)\s+)?)?recettes?\s*"
    r"(?:(?:express|faciles?|rapides?|simples?|inratables?|maison)\s+)?"
    r"(?::\s*|de\s+(?:la\s+|l['’]\s*)?|du\s+|des\s+|d['’]\s*)",
    re.IGNORECASE,
)
# Le pseudonyme collé après une précision entre parenthèses ; en minuscules, il n'est pas un lieu.
_NICKNAME_ENDING: Final = re.compile(r"\)\s+d(?:e\s+|['’])([^\W\d_][\w-]*)\Z")
_LOST_ACCENT: Final = re.compile(r"(\S) a (l['’]|la )")
_TRAILING: Final = re.compile(r"[\s.]+\Z")
_SPACES: Final = re.compile(r"\s+")
_SHORTEST: Final = 3
# Chaque passe retire au moins un caractère : le plafond ne sert qu'à ne jamais tourner dans le vide.
_MAX_PASSES: Final = 10


def clean_title(written: str) -> str:
    """Dans l'ordre, rejoué jusqu'à ce que le titre ne bouge plus : un nombre de portions en fin
    (« | 4 portions ») ; « Recette inspirée de… » en fin ; une fin qui contient « recette »
    (« : la meilleure recette ») ; une parenthèse finale qui en contient ; la marque du distributeur dans le
    plat (« légumes U ») ; une marque seule en fin (« - Cookeo ») ; un slogan en fin (« : la gourmandise
    caramélisée… ») ; « Recette de… » en tête ; un pseudonyme après une parenthèse ; l'accent que le clavier
    a perdu (« a l' » → « à l' »). Puis la majuscule."""
    spaced = _SPACES.sub(" ", written).strip()
    title = spaced
    for _ in range(_MAX_PASSES):
        cleaned = _one_pass(title)
        if cleaned == title:
            break
        title = cleaned
    if len(title) < _SHORTEST:
        return spaced
    return title[0].upper() + title[1:]


def _one_pass(title: str) -> str:
    title = _SERVINGS_ENDING.sub("", title)
    title = _INSPIRED_ENDING.sub("", title)
    title = _RECIPE_ENDING.sub("", title)
    title = _RECIPE_PARENTHESIS.sub("", title)
    title = RETAILER_BRAND.sub("", title)
    title = _BRAND_ENDING.sub("", title)
    title = _SLOGAN_ENDING.sub("", title)
    title = _RECIPE_OPENING.sub("", title)
    title = _NICKNAME_ENDING.sub(_without_nickname, title)
    title = _LOST_ACCENT.sub(r"\1 à \2", title)
    return _TRAILING.sub("", title).strip()


def _without_nickname(found: re.Match[str]) -> str:
    nickname = found[1]
    return ")" if nickname[0].islower() and all(c == "-" or c.islower() for c in nickname) else found[0]
