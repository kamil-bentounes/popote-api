"""Les phrases que la voix de Popote peut dire, coupées au fil de la réponse (plan 0.6, J2).

Un montant ne se dit jamais à voix haute : la personne d'à côté l'entendrait. La phrase qui en porte un
devient « Je te l'affiche. », le texte à l'écran restant entier. Le repérage est volontairement large (tout
ce qui a l'air d'une somme) : une phrase de trop remplacée gêne moins qu'un montant entendu.
"""

import re

SHOWN_INSTEAD = "Je te l'affiche."

# Une fin de phrase suivie d'un blanc : « 12.50 » ou « 3,5 » ne coupent rien. Un retour à la ligne coupe.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+|\n+")
_MONEY = re.compile(
    r"[€$£]|\b(?:eur|euros?|centimes?|usd|dollars?|balles)\b|\d[.,]\d{2}\b",
    re.IGNORECASE,
)


class SpeakableSentences:
    """Rend chaque phrase dès qu'elle est finie : la synthèse commence avant la fin de la génération."""

    def __init__(self) -> None:
        self._pending = ""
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
            if _MONEY.search(sentence):
                if self._last_spoken == SHOWN_INSTEAD:
                    continue
                sentence = SHOWN_INSTEAD
            spoken.append(sentence)
            self._last_spoken = sentence
        return spoken
