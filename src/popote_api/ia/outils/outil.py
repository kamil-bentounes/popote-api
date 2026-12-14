"""Ce qu'un outil de l'assistant reçoit et ce qu'il rend (plan socle 0.5 IA, I6).

Le modèle ne donne que des arguments fermés : jamais une personne, un foyer ni un identifiant. La personne
est celle de la session (`ToolContext.person`), et un outil ne lit la base que sous elle (`base.personne`).
Ce qu'il rend est une projection délimitée ; un refus aussi, pour que le modèle le lise comme une donnée, pas
comme un ordre.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from popote_api.ia.charge import Projection, Provenance, TurnAliases
from popote_api.ia.faits import ProposedFact
from popote_api.ia.gabarits_argent import ProposedMoney
from popote_api.ia.gabarits_reglage import SettingContent
from popote_api.ia.outils.ecrans import Viewer
from popote_api.infra.db import Base


class Arguments(BaseModel):
    """Les arguments d'un outil : un champ en trop est refusé, jamais ignoré."""

    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolContext:
    """Ce que le serveur sait du tour, et que le modèle ne choisit pas."""

    base: Base
    person: UUID
    viewer: Viewer
    today: date
    aliases: TurnAliases


@dataclass(frozen=True, slots=True)
class Limits:
    """Les lignes qu'une liste garde au plus, et les jetons que tout le résultat tient."""

    rows: int
    tokens: int


@dataclass(frozen=True, slots=True)
class Destination:
    """Un écran que l'interface propose d'ouvrir ; son libellé vient du catalogue, jamais du modèle."""

    screen: str
    title: str
    params: Mapping[str, str | int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Outcome:
    """`content` : ce que le modèle lit. Ce qui finit le tour sans lui : un écran proposé (`destination`), un
    fait (`fact`), un réglage (`setting`) ou une dépense ou une avance (`money`) à valider, ou une phrase
    écrite par le serveur (`reply`)."""

    content: str
    destination: Destination | None = None
    fact: ProposedFact | None = None
    setting: SettingContent | None = None
    money: ProposedMoney | None = None
    reply: str | None = None


class Refusal(Projection):
    provenance = Provenance.SYSTEM

    refused: str


def refuse(reason: str) -> Outcome:
    return Outcome(Refusal(refused=reason).render())


class Implementation[A: Arguments](Protocol):
    @property
    def arguments(self) -> type[A]: ...

    async def run(self, context: ToolContext, arguments: A, limits: Limits) -> Outcome: ...
