"""Évalue les expressions `${{ … }}` de GitHub Actions, pour juger un workflow sans GitHub.

Seule la part de la grammaire que nos workflows emploient : littéraux, chemins (`github.event.x`,
`needs.a-b.result`), `!`, `==`, `!=`, `&&`, `||`, parenthèses et fonctions d'état. Les règles sont celles
de GitHub : `&&` et `||` rendent un de leurs opérandes, `==` compare deux chaînes sans tenir compte de la
casse et convertit en nombre deux valeurs de types différents, une propriété absente vaut `null`. Une
construction inconnue lève : un test ne juge jamais une expression qu'il aurait mal lue.
"""

import math
import re
from collections.abc import Mapping
from typing import Any

_TOKEN = re.compile(
    r"\s*(?:(?P<string>'(?:[^']|'')*')|(?P<number>\d+(?:\.\d+)?)|(?P<operator>&&|\|\||==|!=|[!().])"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_-]*))"
)
_INTERPOLATION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
_STATUS_FUNCTIONS = ("always", "success", "failure", "cancelled")
_LITERALS = {"true": True, "false": False, "null": None}


def _tokens(expression: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    position = 0
    while position < len(expression.rstrip()):
        match = _TOKEN.match(expression, position)
        if not match or match.lastgroup is None:
            raise ValueError(f"expression non reconnue à la position {position} : {expression!r}")
        tokens.append((match.lastgroup, match.group(match.lastgroup)))
        position = match.end()
    return tokens


def _number(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool | int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value) if value.strip() else 0.0
        except ValueError:
            return math.nan
    return math.nan


def _equal(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    if type(left) is type(right):
        return bool(left == right)
    return _number(left) == _number(right)


def truthy(value: Any) -> bool:
    if isinstance(value, float):
        return value != 0 and not math.isnan(value)
    return value not in (None, False, "")


class _Parser:
    def __init__(self, expression: str, context: Mapping[str, Any], statuses: Mapping[str, bool]) -> None:
        self.tokens = _tokens(expression)
        self.position = 0
        self.context = context
        self.statuses = statuses

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def _take(self, expected: str | None = None) -> tuple[str, str]:
        token = self._peek()
        if token is None or (expected is not None and token[1] != expected):
            raise ValueError(f"attendu {expected or 'un jeton'}, trouvé {token}")
        self.position += 1
        return token

    def parse(self) -> Any:
        value = self._or()
        if self._peek() is not None:
            raise ValueError(f"reste inattendu : {self.tokens[self.position :]}")
        return value

    def _or(self) -> Any:
        value = self._and()
        while self._peek() == ("operator", "||"):
            self._take()
            right = self._and()
            value = value if truthy(value) else right
        return value

    def _and(self) -> Any:
        value = self._comparison()
        while self._peek() == ("operator", "&&"):
            self._take()
            right = self._comparison()
            value = right if truthy(value) else value
        return value

    def _comparison(self) -> Any:
        value = self._unary()
        while self._peek() in (("operator", "=="), ("operator", "!=")):
            _, operator = self._take()
            equal = _equal(value, self._unary())
            value = equal if operator == "==" else not equal
        return value

    def _unary(self) -> Any:
        if self._peek() == ("operator", "!"):
            self._take()
            return not truthy(self._unary())
        return self._primary()

    def _primary(self) -> Any:
        kind, text = self._take()
        if kind == "string":
            return text[1:-1].replace("''", "'")
        if kind == "number":
            return float(text)
        if text == "(":
            inner = self._or()
            self._take(")")
            return inner
        if kind != "name":
            raise ValueError(f"jeton inattendu : {text!r}")
        if text in _LITERALS:
            return _LITERALS[text]
        if self._peek() == ("operator", "("):
            self._take()
            self._take(")")
            if text not in _STATUS_FUNCTIONS:
                raise ValueError(f"fonction non prise en charge : {text}")
            return self.statuses[text]
        value: Any = self.context.get(text)
        while self._peek() == ("operator", "."):
            self._take()
            _, key = self._take()
            value = value.get(key) if isinstance(value, Mapping) else None
        return value


def _statuses(dependencies_succeeded: bool) -> dict[str, bool]:
    return {
        "always": True,
        "success": dependencies_succeeded,
        "failure": not dependencies_succeeded,
        "cancelled": False,
    }


def evaluate(expression: str, context: Mapping[str, Any], dependencies_succeeded: bool = True) -> Any:
    """La valeur d'une expression nue (sans `${{ }}`)."""
    return _Parser(expression, context, _statuses(dependencies_succeeded)).parse()


def interpolate(field: Any, context: Mapping[str, Any]) -> Any:
    """Un champ du workflow : sa valeur s'il n'est qu'une expression, sinon son texte, chacune remplacée."""
    if not isinstance(field, str):
        return field
    whole = _INTERPOLATION.fullmatch(field.strip())
    if whole:
        return evaluate(whole.group(1), context)

    def replace(match: re.Match[str]) -> str:
        value = evaluate(match.group(1), context)
        if value is None:
            return ""
        return str(value).lower() if isinstance(value, bool) else str(value)

    return _INTERPOLATION.sub(replace, field)


def condition(field: Any, context: Mapping[str, Any], dependencies_succeeded: bool = True) -> bool:
    """Un `if:` de job ou d'étape : sans fonction d'état, GitHub y ajoute `success() &&`."""
    if field is None:
        return dependencies_succeeded
    text = str(field).strip()
    whole = _INTERPOLATION.fullmatch(text)
    expression = whole.group(1) if whole else text
    value = truthy(evaluate(expression, context, dependencies_succeeded))
    names = {text for kind, text in _tokens(expression) if kind == "name"}
    if names.isdisjoint(_STATUS_FUNCTIONS):
        return dependencies_succeeded and value
    return value
