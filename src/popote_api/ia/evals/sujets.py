"""Ce qu'un jeu évalue : la même consigne et le même message que le tour envoie, et la décision que le tour
en tire. Un sujet par jeu, livré avec son jeu ; `aiguillage` d'abord."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Protocol, get_args

from pydantic import BaseModel, ConfigDict

from popote_api.ia.adaptateurs.base import (
    Call,
    InvalidOutputError,
    Message,
    ModelClient,
    RefusalError,
    Usage,
)
from popote_api.ia.evals.jeux import Case
from popote_api.ia.graphes.etat import Difficulty, Route
from popote_api.ia.graphes.parent import (
    PROMPT_PATH,
    RouteChoice,
    model_routing,
    route_schema,
    routing_message,
    routing_prompt,
)

# En ligne, toutes les branches sont prêtes : le modèle choisit parmi toutes les routes.
_ROUTES: Final = get_args(Route)


@dataclass(frozen=True)
class Judged:
    measures: Mapping[str, bool]
    # `None` : le fournisseur n'a rien rendu de son usage (sortie invalide, refus).
    usage: Usage | None


class Subject(Protocol):
    task: str
    prompt: int
    system: str

    def check(self, case: Case) -> None:
        """Lève `ValueError` sur un cas que ce sujet ne sait pas lire, avant tout appel."""

    def messages(self, case: Case) -> tuple[Message, ...]: ...

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged: ...

    def ideal(self, case: Case) -> str:
        """La réponse parfaite, que rejoue le mode simulé."""
        ...


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _RoutingInput(_Closed):
    demande: str
    prenoms: tuple[str, ...] = ()


class _RoutingExpected(_Closed):
    route: Route
    # Ne vaut que si la route est juste : le tour ne lit la difficulté que de la route que le modèle a dite.
    difficulte: Difficulty | None = None


class Routing:
    """La tâche `aiguillage`, sous le plancher de confiance du tour : une réponse illisible ou refusée retombe
    sur `repondre`, comme en ligne."""

    task = "aiguillage"

    def __init__(self, prompt: int | None = None) -> None:
        self.prompt = int(PROMPT_PATH.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        self.system = routing_prompt(_ROUTES, PROMPT_PATH.with_name(f"aiguillage.v{self.prompt}.md"))
        self._schema = route_schema(_ROUTES)

    def check(self, case: Case) -> None:
        _RoutingInput.model_validate(case.entree)
        _RoutingExpected.model_validate(case.attendu)

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _RoutingInput.model_validate(case.entree)
        return (routing_message(given.demande, given.prenoms),)

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        expected = _RoutingExpected.model_validate(case.attendu)
        choice: RouteChoice | None = None
        usage = None
        try:
            structured = await client.structure(call, self._schema)
            choice, usage = structured.value, structured.result.usage
        except (InvalidOutputError, RefusalError):
            pass  # le tour n'a pas de choix du modèle : `model_routing` le traite comme lui
        decision = model_routing(choice)
        measures = {"route": decision["route"] == expected.route}
        if expected.difficulte is not None:
            measures["difficulte"] = decision["difficulty"] == expected.difficulte
        return Judged(measures, usage)

    def ideal(self, case: Case) -> str:
        expected = _RoutingExpected.model_validate(case.attendu)
        return self._schema(
            route=expected.route,
            confidence=1.0,
            difficulty=expected.difficulte or "directe",
            data_needed=[],
        ).model_dump_json()


def subject_for(dataset: str, prompt: int | None) -> Subject:
    if dataset != Routing.task:
        raise LookupError(f"aucun sujet pour le jeu {dataset}")
    return Routing(prompt)
