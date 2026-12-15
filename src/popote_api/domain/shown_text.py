"""Ce qu'un membre écrit et que l'autre lit : le nom du foyer, un article de la liste de courses."""

import re
from typing import Final

# Les contrôles C0 et C1, le trait d'union conditionnel, les marques bidi et les invisibles : la classe du
# domaine `public.nom_de_foyer` (0303), que `cuisiner_ajoute_un_article` reprend en filet (0830). Plus le NUL
# et les substituts isolés, qu'un `text` ne peut pas porter : sans eux, la base lèverait (500).
HIDDEN_CHARACTER: Final = re.compile(
    "[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u2060\u200b-\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff\ufeff]"
)
