"""Le manuel de l'appli (plan 0.5 IA, I19) : ce que la branche `aider` sait de Popote, et rien d'autre.

Il est écrit depuis les specs fusionnées et `ecrans.yaml` : une section par écran et par geste, chacune sous
un titre `## …`, puis une ligne `écran: <id>` qui nomme l'écran qui la porte. Il est rangé avec les prompts
(`prompts/aider/manuel.v<N>.md`) : une version fusionnée ne change jamais, son empreinte est dans
`prompts.lock`.

Le chargement échoue fermé : un écran du catalogue sans section, une section qui nomme un écran inexistant ou
deux sections du même titre arrêtent le démarrage.

La recherche est provisoire (I23 mesurera texte intégral et vecteurs) : les sections sont classées par les
radicaux de la question qu'elles contiennent, leur titre comptant triple, puis gardées dans l'ordre tant
qu'elles tiennent dans le budget de jetons.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from popote_api.ia.outils.ecrans import Catalogue, fold
from popote_api.ia.prix import BYTES_PER_TOKEN

MANUAL_PATH: Final = Path(__file__).parent / "prompts" / "aider" / "manuel.v2.md"
HELP_TOKENS: Final = 6_000
SECTION_SEPARATOR: Final = "\n\n"

_HEADING = re.compile(r"^## (?P<title>.+)$", re.MULTILINE)
_SCREEN_LINE = re.compile(r"\Aécran: (?P<screen>\S+)\n")
# Un radical : les premières lettres d'un mot, pour que « invite » trouve « inviter ».
_STEM_LENGTH: Final = 4
_SHORTEST_TERM: Final = 4
_TITLE_WEIGHT: Final = 3


class ManualError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Section:
    title: str
    screen: str
    text: str

    @property
    def rendered(self) -> str:
        return f"## {self.title}\nécran: {self.screen}\n\n{self.text}"


def _stems(text: str) -> frozenset[str]:
    return frozenset(word[:_STEM_LENGTH] for word in fold(text).split() if len(word) >= _SHORTEST_TERM)


@dataclass(frozen=True, slots=True)
class Manual:
    sections: tuple[Section, ...]

    def _ranked(self, question: str) -> list[tuple[int, Section]]:
        terms = _stems(question)
        scored = [
            (_TITLE_WEIGHT * len(terms & _stems(section.title)) + len(terms & _stems(section.text)), section)
            for section in self.sections
        ]
        # `sorted` est stable : à score égal, l'ordre du manuel.
        return sorted(scored, key=lambda scored_section: scored_section[0], reverse=True)

    def relevant(self, question: str, budget_tokens: int = HELP_TOKENS) -> tuple[Section, ...]:
        """Les sections, les plus proches de la question d'abord, tant qu'elles tiennent dans le budget."""
        kept: list[Section] = []
        used = 0
        for _, section in self._ranked(question):
            used += len(section.rendered.encode()) + (len(SECTION_SEPARATOR) if kept else 0)
            if used > budget_tokens * BYTES_PER_TOKEN:
                break
            kept.append(section)
        return tuple(kept)

    def best(self, question: str) -> Section | None:
        """La section la plus proche de la question ; aucune si elle n'en partage aucun mot."""
        score, section = self._ranked(question)[0]
        return section if score else None


def load_manual(catalogue: Catalogue, path: Path = MANUAL_PATH) -> Manual:
    text = path.read_text(encoding="utf-8")
    headings = list(_HEADING.finditer(text))
    errors: list[str] = []
    sections: list[Section] = []
    for heading, following in zip(headings, [*headings[1:], None], strict=True):
        title = heading["title"].strip()
        body = text[heading.end() + 1 : following.start() if following else len(text)]
        screen_line = _SCREEN_LINE.match(body)
        if screen_line is None:
            errors.append(f"{title} : la ligne « écran: » manque")
        else:
            sections.append(Section(title, screen_line["screen"], body[screen_line.end() :].strip()))
    screens = {screen.id for screen in catalogue.screens}
    titles: set[str] = set()
    for section in sections:
        if section.title in titles:
            errors.append(f"{section.title} : deux sections portent ce titre")
        titles.add(section.title)
        if section.screen not in screens:
            errors.append(f"{section.title} : l'écran {section.screen} n'existe pas")
        if not section.text:
            errors.append(f"{section.title} : la section n'a pas de texte")
    covered = {section.screen for section in sections}
    errors += [f"{screen.id} : aucune section" for screen in catalogue.screens if screen.id not in covered]
    if errors:
        raise ManualError("\n".join(errors))
    return Manual(tuple(sections))
