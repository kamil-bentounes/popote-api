"""Ce qu'un membre écrit et que l'autre lit : le nom du foyer, un article de la liste de courses."""

import re
from typing import Final

# Les contrôles C0 et C1, le trait d'union conditionnel, les marques bidi et les invisibles : la classe du
# domaine `public.nom_de_foyer` (0303), que `cuisiner_ajoute_un_article` reprend en filet (0830). Plus le NUL
# et les substituts isolés, qu'un `text` ne peut pas porter : sans eux, la base lèverait (500).
HIDDEN_CHARACTER: Final = re.compile(
    "[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u2060\u200b-\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff\ufeff]"
)

# Le liant U+200D entre deux emojis (la cuisinière, le drapeau arc-en-ciel) : il compose un seul dessin et
# n'a rien de caché. Le nom du foyer le retire avant `HIDDEN_CHARACTER`, comme `public.nom_de_foyer` (0936) ;
# entre deux lettres ou en bout de texte, il reste invisible et refusé. Avant lui, un emoji ou le sélecteur
# U+FE0F (le cœur en feu) ; après, un emoji.
EMOJI_JOINER: Final = re.compile(
    "(?<=[\u2190-\u2bff\ufe0f\U0001f000-\U0001faff])\u200d(?=[\u2190-\u2bff\U0001f000-\U0001faff])"
)
