"""Ce qu'il reste d'un libellé de banque quand il part à un modèle (Budget C6b, D10) : pur, sans base.

Le modèle ne reçoit que des mots de commerçant. Partent avant lui : tout mot qui porte plus de trois
chiffres (référence, numéro de carte ou de chèque), un IBAN, un montant, une date, une adresse e-mail, un
lien, ce qui suit une civilité ou le « de », « vers » d'un virement (le nom d'un tiers), un prénom du foyer.
Le reste est coupé à 60 caractères, au mot près. Une consigne écrite dans le libellé reste un libellé :
c'est la charge du modèle qui la tient pour une donnée.
"""

import re
import unicodedata
from collections.abc import Collection
from typing import Final

MAXIMUM_LENGTH: Final = 60
MAXIMUM_DIGITS_PER_WORD: Final = 3
_MINIMUM_IBAN_DIGITS: Final = 10

_EMAIL: Final = re.compile(r"\S*@\S*")
_LINK: Final = re.compile(r"(?:https?://|www\.)\S*", re.IGNORECASE)
_IBAN: Final = re.compile(r"\b[a-z]{2}\d{2}(?:\s?[a-z0-9]{4}){2,7}(?:\s?[a-z0-9]{1,3})?\b", re.IGNORECASE)
_DATE: Final = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?")
_AMOUNT: Final = re.compile(r"\d+[.,]\d{1,2}(?!\d)")
_CIVILITY: Final = re.compile(
    r"(?<!\S)(?:m|mr|mme|mlle|monsieur|madame|mademoiselle)\.?(?!\S).*", re.IGNORECASE
)
_TRANSFER: Final = re.compile(r"(?<!\S)(?:vir|virt|virement)(?!\S)", re.IGNORECASE)
_TRANSFER_PARTY: Final = re.compile(r"(?<!\S)(?:de|vers|a|à|pour)(?!\S).*", re.IGNORECASE)


def clean_label(label: str, member_names: Collection[str]) -> str:
    names = {word for name in member_names for word in _folded(name).split()}
    text = unicodedata.normalize("NFKC", label)
    # Chaque règle ne fait que retirer : on la repasse jusqu'à ce que rien ne change, et le résultat se
    # nettoie à l'identique (un retrait peut rapprocher deux morceaux que la passe d'avant ne voyait pas).
    while (cleaner := _clean_once(text, names)) != text:
        text = cleaner
    return _truncated(text)


def _clean_once(text: str, names: set[str]) -> str:
    text = _EMAIL.sub(" ", text)
    text = _LINK.sub(" ", text)
    text = _IBAN.sub(
        lambda match: " " if _digits(match.group()) >= _MINIMUM_IBAN_DIGITS else match.group(), text
    )
    text = _DATE.sub(" ", text)
    text = _AMOUNT.sub(" ", text)
    text = _CIVILITY.sub(" ", text)
    if _TRANSFER.search(text):
        text = _TRANSFER_PARTY.sub(" ", text)
    words = [
        word
        for word in text.split()
        if _digits(word) <= MAXIMUM_DIGITS_PER_WORD and not set(_folded(word).split()) & names
    ]
    return " ".join(words)


def _digits(text: str) -> int:
    return sum(character.isdigit() for character in text)


def _folded(text: str) -> str:
    """Minuscules sans accent, les mots seuls : « Léa* » et « LEA » se lisent pareil."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    letters = "".join(character for character in decomposed if not unicodedata.combining(character))
    return " ".join(re.findall(r"[a-z0-9]+", letters))


def _truncated(text: str) -> str:
    if len(text) <= MAXIMUM_LENGTH:
        return text
    cut = text.rfind(" ", 0, MAXIMUM_LENGTH + 1)
    return text[:cut] if cut > 0 else text[:MAXIMUM_LENGTH]
