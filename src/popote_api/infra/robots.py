"""Les règles d'un `robots.txt` pour un robot donné, selon la RFC 9309.

`urllib.robotparser` n'est pas pris : il applique la première règle qui couvre le chemin, non la plus longue,
et lit `*` et `$` comme des lettres ; `Allow: /` suivi de `Disallow: /prive` y laisse lire `/prive`.
"""

import re
import string
from dataclasses import dataclass
from urllib.parse import quote

# Tout l'ASCII imprimable : seuls l'espace, les contrôles et ce qui n'est pas ASCII s'échappent.
PRINTABLE_ASCII = "".join(chr(code) for code in range(0x21, 0x7F))
UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")
ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
# Le jeton du robot, sans version ni commentaire : `PopoteLecture/1 (+https://…)` nomme `popotelecture`.
PRODUCT_TOKEN = re.compile(r"[A-Za-z_-]+")


@dataclass(frozen=True)
class Rule:
    allows: bool
    pattern: str


@dataclass(frozen=True)
class RobotsRules:
    rules: tuple[Rule, ...] = ()

    def allows(self, target: str) -> bool:
        """Le motif le plus long qui couvre la cible décide ; à longueur égale, `Allow` l'emporte."""
        # Dans la cible, `*` et `$` sont des lettres : échappés, ils ne rencontrent que `%2A` et `%24`.
        path = _canonical(target).replace("*", "%2A").replace("$", "%24")
        if path == "/robots.txt":
            return True
        matching = [rule for rule in self.rules if _matches(rule.pattern, path)]
        if not matching:
            return True
        return max(matching, key=lambda rule: (len(rule.pattern), rule.allows)).allows


def parse_robots(text: str, agent: str) -> RobotsRules:
    """Les règles des groupes qui nomment `agent`, ou à défaut des groupes `*`."""
    groups: list[tuple[set[str], list[Rule]]] = []
    agents: set[str] = set()
    rules: list[Rule] = []
    reading_agents = False
    for line in text.splitlines():
        key, separator, value = line.partition("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not separator:
            continue
        if key == "user-agent":
            if not reading_agents:
                agents, rules = set(), []
                groups.append((agents, rules))
                reading_agents = True
            agents.add(_product_token(value))
        elif key in {"allow", "disallow"}:
            reading_agents = False
            if value:
                rules.append(Rule(key == "allow", _pattern(value)))
    for name in (agent.lower(), "*"):
        selected = [group for names, group in groups if name in names]
        if selected:
            return RobotsRules(tuple(rule for group in selected for rule in group))
    return RobotsRules()


def _product_token(value: str) -> str:
    if value == "*":
        return value
    token = PRODUCT_TOKEN.match(value)
    return token.group().lower() if token else ""


def _pattern(value: str) -> str:
    """Seul un `$` final ancre ; ailleurs, c'est une lettre."""
    anchored = value.endswith("$")
    body = _canonical(value.removesuffix("$")).replace("$", "%24")
    return body + "$" if anchored else body


def _canonical(text: str) -> str:
    """La forme de la RFC 9309 § 2.2.2 : le non-ASCII échappé, un échappement non réservé décodé.

    Un réservé échappé le reste : `%2F` n'est pas `/`, `%2A` n'est pas l'étoile.
    """
    escaped = quote(text, safe=PRINTABLE_ASCII)
    return ESCAPE.sub(lambda match: _unescape(match.group(1)), escaped)


def _unescape(code: str) -> str:
    character = chr(int(code, 16))
    return character if character in UNRESERVED else f"%{code.upper()}"


def _matches(pattern: str, path: str) -> bool:
    """`*` couvre toute suite et un `$` final ancre la fin.

    Chaque morceau prend sa première place, sans retour arrière.
    """
    anchored = pattern.endswith("$")
    first, *rest = pattern.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    if not rest:
        return not anchored or path == first
    *middle, last = rest
    position = len(first)
    for piece in middle:
        found = path.find(piece, position)
        if found < 0:
            return False
        position = found + len(piece)
    if anchored:
        return path.endswith(last) and len(path) - len(last) >= position
    return path.find(last, position) >= 0
