"""Les segments d'une réponse de l'assistant : le seul format que le front affiche (plan 0.5 IA, I7b, P5).

Le modèle écrit du texte, dont `**…**` pour le gras ; rien d'autre n'est interprété. Un lien, une balise ou un
titre Markdown reste du texte que le front affiche tel quel : une réponse ne peut ni ouvrir une page, ni
injecter du HTML, ni changer de mise en forme hors du gras.
"""

from typing import Final, Literal, TypedDict

BOLD_MARK: Final = "**"


def thousands(value: int) -> str:
    """Les milliers séparés d'une espace fine insécable : « 2 200 »."""
    return f"{value:,}".replace(",", "\u202f")


class Segment(TypedDict):
    t: Literal["txt", "gras"]
    v: str


class SegmentParser:
    """Un flux de morceaux de texte en segments, au fil de l'eau : `**` bascule le gras, même coupé entre deux
    morceaux. Une étoile seule en fin de morceau attend le suivant, qui dira si elle commence un `**`."""

    def __init__(self) -> None:
        self._bold = False
        self._held = ""

    def _segment(self, value: str) -> Segment:
        return Segment(t="gras" if self._bold else "txt", v=value)

    def feed(self, chunk: str) -> list[Segment]:
        pieces = (self._held + chunk).split(BOLD_MARK)
        self._held = ""
        if pieces[-1].endswith("*"):
            pieces[-1] = pieces[-1][:-1]
            self._held = "*"
        segments: list[Segment] = []
        for index, piece in enumerate(pieces):
            if index:
                self._bold = not self._bold
            if piece:
                segments.append(self._segment(piece))
        return segments

    def close(self) -> list[Segment]:
        """La fin du texte : une étoile encore gardée n'ouvrira plus rien, elle reste du texte."""
        held, self._held = self._held, ""
        return [self._segment(held)] if held else []


def merge(segments: list[Segment]) -> list[Segment]:
    """Les segments voisins du même genre réunis, les vides retirés : la forme gardée d'une réponse."""
    merged: list[Segment] = []
    for segment in segments:
        if not segment["v"]:
            continue
        if merged and merged[-1]["t"] == segment["t"]:
            merged[-1] = Segment(t=segment["t"], v=merged[-1]["v"] + segment["v"])
        else:
            merged.append(segment)
    return merged
