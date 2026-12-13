"""Les phrases que la voix de Popote peut dire, coupées au fil de la réponse (plan 0.6, J2).

Un montant ne se dit jamais à voix haute : la personne d'à côté l'entendrait. La phrase qui en porte un
devient « Je te l'affiche. », le texte à l'écran restant entier. Le repérage est volontairement large (tout
ce qui a l'air d'une somme) : une phrase de trop remplacée gêne moins qu'un montant entendu. Une somme écrite
en lettres sans monnaie ni mot de dépense (« il en reste trente ») lui échappe : c'est la limite connue
du repérage.
"""

import re
import unicodedata

SHOWN_INSTEAD = "Je te l'affiche."

# Une fin de phrase suivie d'un blanc : « 12.50 » ou « 3,5 » ne coupent rien. Un retour à la ligne coupe.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+|\n+")
# Pas précédé d'une lettre ; collé à un chiffre (« 45EUR »), le mot compte.
_NOT_AFTER_LETTER = r"(?<![^\W\d_])"
_MONEY = re.compile(
    _NOT_AFTER_LETTER + r"(?:eur|euros?|centimes?|usd|dollars?|francs?|chf|yens?|sterling|balles)\b"
    # Ambigus seuls (« deux cents grammes », « trois boules de pâte ») : comptés derrière un chiffre.
    r"|\d\s*(?:cents?|cts?|boules|k)\b"
    r"|\d[.,]\d{2}\b",
    re.IGNORECASE,
)
# « Reste » et « compte » seuls manquent exprès : « il reste 2 œufs », « compte 10 minutes ».
_SPENDING = re.compile(
    _NOT_AFTER_LETTER
    + r"(?:dépens|pa[iy][eé]|co[uû]t|solde|budget|rembours|factur|dettes?\b|loyers?\b|prix\b|salaires?\b"
    r"|virements?\b|économi|sur (?:ton|mon|le|votre) compte)",
    re.IGNORECASE,
)


def _comparable(sentence: str) -> str:
    """La forme où un dollar pleine chasse vaut « $ » et où un caractère invisible ne coupe plus un mot."""
    return "".join(
        character
        for character in unicodedata.normalize("NFKC", sentence)
        if unicodedata.category(character) != "Cf"
    )


def _has_digit(sentence: str) -> bool:
    return any(character.isdigit() for character in sentence)


def _carries_money(sentence: str) -> bool:
    return (
        any(unicodedata.category(character) == "Sc" for character in sentence)
        or _MONEY.search(sentence) is not None
        or (_has_digit(sentence) and _SPENDING.search(sentence) is not None)
    )


class SpeakableSentences:
    """Rend chaque phrase dès qu'elle est finie : la synthèse commence avant la fin de la génération.

    Après un premier montant, tout chiffre de la réponse se tait : une liste ou un tableau ne répète pas sa
    monnaie à chaque ligne.
    """

    def __init__(self) -> None:
        self._pending = ""
        self._money_seen = False
        self._last_spoken: str | None = None

    def feed(self, delta: str) -> list[str]:
        *finished, self._pending = _SENTENCE_BREAK.split(self._pending + delta)
        return self._speakable(finished)

    def close(self) -> list[str]:
        rest, self._pending = self._pending, ""
        return self._speakable([rest])

    def _speakable(self, sentences: list[str]) -> list[str]:
        spoken = []
        for raw in sentences:
            sentence = raw.strip()
            if not sentence:
                continue
            comparable = _comparable(sentence)
            if _carries_money(comparable) or (self._money_seen and _has_digit(comparable)):
                self._money_seen = True
                if self._last_spoken == SHOWN_INSTEAD:
                    continue
                sentence = SHOWN_INSTEAD
            spoken.append(sentence)
            self._last_spoken = sentence
        return spoken
