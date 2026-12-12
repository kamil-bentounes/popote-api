"""Le curseur de la liste des recettes (§ 3.4) : la clé de tri de la dernière ligne lue, en plusieurs parties.

`pagination.py` pagine sur une colonne ; `public.cuisiner_recettes` trie sur plusieurs, comparées comme une
ligne : le seau, « sans temps », le temps et le titre, ou en recherche la pertinence et le titre ; puis
l'identifiant. Mêmes barrières que `decode_curseur` : alphabet et taille bornés, JSON aux seules clés `v`,
`t`, `k`, `i`, chaque valeur de `k` vérifiée, puis ré-encodage à l'identique. Le temps s'écrit en texte
décimal : un nombre JSON passerait par un flottant, et une position décalée sauterait ou répéterait une
recette.
"""

import base64
import binascii
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Final
from uuid import UUID

from popote_api.pagination import LONGUEUR_MAX_CURSEUR, TEXTE_MAX, VERSION_CURSEUR, CurseurInvalide

LIST_SORT: Final = "recipes"
SEARCH_SORT: Final = "recipes-search"
QUERY_MAX_LENGTH: Final = 100
BUCKETS: Final = frozenset({0, 1, 2})

_ALPHABET: Final = re.compile(r"[A-Za-z0-9_-]+")
_DECIMAL: Final = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?", re.ASCII)


@dataclass(frozen=True, slots=True)
class ListPosition:
    bucket: int
    untimed: bool
    time: Decimal
    title: str
    id: UUID


@dataclass(frozen=True, slots=True)
class SearchPosition:
    relevance: int  # le nombre de mots de la recherche trouvés dans le titre
    title: str
    id: UUID


Position = ListPosition | SearchPosition


def encode(position: Position) -> str:
    """Base64url sans remplissage d'un JSON compact et canonique ; `CurseurInvalide` hors des bornes."""
    if not _is_sort_title(position.title):
        raise CurseurInvalide("Titre de tri invalide.")
    if isinstance(position, ListPosition):
        if not _is_integer(position.bucket) or position.bucket not in BUCKETS:
            raise CurseurInvalide("Seau invalide.")
        if type(position.untimed) is not bool:
            raise CurseurInvalide("« Sans temps » invalide.")
        if not position.time.is_finite():
            raise CurseurInvalide("Temps invalide.")
        sort, key = LIST_SORT, [position.bucket, position.untimed, format(position.time, "f"), position.title]
    else:
        if not _is_integer(position.relevance) or not 0 <= position.relevance <= QUERY_MAX_LENGTH:
            raise CurseurInvalide("Pertinence invalide.")
        sort, key = SEARCH_SORT, [position.relevance, position.title]
    payload = {"v": VERSION_CURSEUR, "t": sort, "k": key, "i": str(position.id)}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode(cursor: str, *, search: bool) -> Position:
    """La position d'un curseur écrit pour ce mode (recherche ou non) ; `CurseurInvalide` sinon."""
    if len(cursor) > LONGUEUR_MAX_CURSEUR or not _ALPHABET.fullmatch(cursor):
        raise CurseurInvalide("Longueur ou alphabet hors limites.")
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        position = _position(payload, search=search)
        recoded = encode(position)
    except CurseurInvalide:
        raise
    except (binascii.Error, ValueError, RecursionError) as error:  # base64, JSON, UTF-8, UUID
        raise CurseurInvalide("Curseur illisible.") from error
    if recoded != cursor:
        raise CurseurInvalide("Curseur non canonique.")
    return position


def _position(payload: object, *, search: bool) -> Position:
    if not isinstance(payload, dict) or set(payload) != {"v", "t", "k", "i"}:
        raise CurseurInvalide("Contenu inattendu.")
    if not _is_integer(payload["v"]) or payload["v"] != VERSION_CURSEUR:
        raise CurseurInvalide("Version inconnue.")
    if payload["t"] != (SEARCH_SORT if search else LIST_SORT):
        raise CurseurInvalide("Curseur d'un autre tri.")
    key, identifier = payload["k"], payload["i"]
    if not isinstance(identifier, str):
        raise CurseurInvalide("Identifiant illisible.")
    match key:
        case [relevance, str() as title] if search:
            return SearchPosition(relevance, title, UUID(identifier))
        case [bucket, untimed, str() as time, str() as title] if not search and _DECIMAL.fullmatch(time):
            return ListPosition(bucket, untimed, Decimal(time), title, UUID(identifier))
    raise CurseurInvalide("Clé de tri invalide.")


def _is_integer(value: object) -> bool:
    return type(value) is int  # un booléen est aussi un `int` pour `isinstance`


def _is_sort_title(title: object) -> bool:
    if not isinstance(title, str) or len(title) > TEXTE_MAX or "\x00" in title:
        return False
    try:
        title.encode("utf-8")
    except UnicodeEncodeError:  # une moitié de paire de substitution, que Postgres refuserait
        return False
    return True
