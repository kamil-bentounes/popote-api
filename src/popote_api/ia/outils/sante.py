"""La garde de santé des faits (plan 0.5 IA, I11d) : un lexique fermé, comparé sans modèle.

Popote ne retient pas un fait d'évitement qui pourrait être de santé, de soin ou de croyance : ce sont des
données sensibles, que l'appli ne doit ni garder ni déduire. Le lexique est large exprès : un goût refusé à
tort se redit plus tard, une allergie gardée comme un goût ne s'efface pas de ce que le modèle a lu.
"""

from collections.abc import Iterable
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.ia.outils.ecrans import fold

LEXICON_PATH = Path(__file__).with_name("sante.yaml")

Root = Annotated[str, StringConstraints(pattern=r"^[a-z]{3,}$")]


class HealthLexicon(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    roots: Annotated[frozenset[Root], Field(min_length=1)]

    def mentioned_in(self, texts: Iterable[str]) -> bool:
        words = {word for text in texts for word in fold(text).split()}
        return any(word.startswith(root) for word in words for root in self.roots)


def load_health_lexicon(path: Path = LEXICON_PATH) -> HealthLexicon:
    with path.open(encoding="utf-8") as file:
        return HealthLexicon.model_validate(yaml.safe_load(file))
