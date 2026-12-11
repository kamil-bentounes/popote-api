"""Les règles d'un `robots.txt` pour un robot donné, selon la RFC 9309.

`urllib.robotparser` n'est pas pris : il applique la première règle qui couvre le chemin, non la plus longue,
et lit `*` et `$` comme des lettres ; `Allow: /` suivi de `Disallow: /prive` y laisse lire `/prive`.
"""

from dataclasses import dataclass
from urllib.parse import quote, unquote

# Les caractères réservés d'un chemin (RFC 3986), plus `%` : un échappement reste un échappement.
PATH_SAFE = "/?#[]@!$&'()*+,;=:~%"


@dataclass(frozen=True)
class Rule:
    allows: bool
    pattern: str


@dataclass(frozen=True)
class RobotsRules:
    rules: tuple[Rule, ...] = ()

    def allows(self, target: str) -> bool:
        """Le motif le plus long qui couvre la cible décide ; à longueur égale, `Allow` l'emporte."""
        path = _canonical(target)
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
            agents.add(value.lower())
        elif key in {"allow", "disallow"}:
            reading_agents = False
            if value:
                rules.append(Rule(key == "allow", _canonical(value)))
    for name in (agent.lower(), "*"):
        selected = [group for names, group in groups if name in names]
        if selected:
            return RobotsRules(tuple(rule for group in selected for rule in group))
    return RobotsRules()


def _canonical(path: str) -> str:
    return quote(unquote(path), safe=PATH_SAFE)


def _matches(pattern: str, path: str) -> bool:
    """`*` couvre toute suite et un `$` final ancre la fin.

    Chaque morceau prend sa première place : sans retour arrière, un motif hostile reste linéaire.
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
