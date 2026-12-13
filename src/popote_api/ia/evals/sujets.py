"""Ce qu'un jeu évalue : la même consigne et le même message que le tour envoie, et la décision que le tour
en tire. Un sujet par jeu, livré avec son jeu ; `aiguillage` d'abord."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Protocol, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from popote_api.ia.adaptateurs.base import (
    Call,
    InvalidOutputError,
    Message,
    ModelClient,
    RefusalError,
    Usage,
)
from popote_api.ia.evals.jeux import Case
from popote_api.ia.graphes.etat import Difficulty, NeededData, Route, ThreadState
from popote_api.ia.graphes.parent import (
    PROMPT_PATH,
    RouteChoice,
    model_routing,
    route_schema,
    routing_message,
    routing_prompt,
    rule_route,
)
from popote_api.ia.outils.ecrans import load_catalogue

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

    def calls_model(self, case: Case) -> bool:
        """Faux quand des règles tranchent sans le modèle, comme en ligne : le cas ne coûte rien."""
        ...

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
    # Le tour ne lit la difficulté et les données que pour `repondre`.
    difficulte: Difficulty | None = None
    donnees: tuple[NeededData, ...] | None = None

    @model_validator(mode="after")
    def _only_for_answers(self) -> "_RoutingExpected":
        if self.route != "repondre" and (self.difficulte is not None or self.donnees is not None):
            raise ValueError("la difficulté et les données ne s'attendent que de `repondre`")
        return self


class Routing:
    """La décision du tour sur la tâche `aiguillage` : les règles d'abord, sans modèle ; puis le modèle, sous
    le plancher de confiance. Une réponse illisible ou refusée retombe sur `repondre`, comme en ligne."""

    task = "aiguillage"

    def __init__(self, prompt: int | None = None) -> None:
        self.prompt = int(PROMPT_PATH.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        self.system = routing_prompt(_ROUTES, PROMPT_PATH.with_name(f"aiguillage.v{self.prompt}.md"))
        self._schema = route_schema(_ROUTES)
        self._catalogue = load_catalogue()

    def check(self, case: Case) -> None:
        _RoutingInput.model_validate(case.entree)
        _RoutingExpected.model_validate(case.attendu)

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _RoutingInput.model_validate(case.entree)
        return (routing_message(given.demande, given.prenoms),)

    def calls_model(self, case: Case) -> bool:
        return self._ruled(case) is None

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        expected = _RoutingExpected.model_validate(case.attendu)
        if (ruled := self._ruled(case)) is not None:
            return Judged(
                _measures({"route": ruled, "difficulty": "directe", "data_needed": []}, expected), None
            )
        choice: RouteChoice | None = None
        usage = None
        try:
            structured = await client.structure(call, self._schema)
            choice, usage = structured.value, structured.result.usage
        except (InvalidOutputError, RefusalError):
            pass  # le tour n'a pas de choix du modèle : `model_routing` le traite comme lui
        return Judged(_measures(model_routing(choice), expected), usage)

    def ideal(self, case: Case) -> str:
        expected = _RoutingExpected.model_validate(case.attendu)
        return self._schema(
            route=expected.route,
            confidence=1.0,
            difficulty=expected.difficulte or "directe",
            data_needed=list(expected.donnees or ()),
        ).model_dump_json()

    def _ruled(self, case: Case) -> Route | None:
        return rule_route(_RoutingInput.model_validate(case.entree).demande, self._catalogue)


def _measures(decision: ThreadState, expected: _RoutingExpected) -> dict[str, bool]:
    measures = {
        "route": decision["route"] == expected.route,
        # Une écriture proposée à tort est la seule erreur qui coûte à la personne : comptée à part.
        "sans_note_a_tort": decision["route"] != "noter_repas" or expected.route == "noter_repas",
    }
    if expected.difficulte is not None:
        measures["difficulte"] = decision["difficulty"] == expected.difficulte
    if expected.donnees is not None:
        measures["donnees"] = set(decision["data_needed"]) == set(expected.donnees)
    return measures


def subject_for(dataset: str, prompt: int | None) -> Subject:
    if dataset != Routing.task:
        raise LookupError(f"aucun sujet pour le jeu {dataset}")
    return Routing(prompt)
