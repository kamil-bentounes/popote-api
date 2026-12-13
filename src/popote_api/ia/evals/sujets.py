"""Ce qu'un jeu évalue : la même consigne et le même message que le tour envoie, et la décision que le tour
en tire, règles sans modèle comprises. Un sujet par jeu, livré avec son jeu."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from string import Template
from typing import Final, Literal, Protocol, get_args
from uuid import UUID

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
from popote_api.ia.graphes import naviguer
from popote_api.ia.graphes.etat import Difficulty, NeededData, Route, ThreadState
from popote_api.ia.graphes.parent import (
    PROMPT_PATH,
    model_routing,
    route_schema,
    routing_message,
    routing_prompt,
    rule_route,
)
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.outils.ecrans_ids import ScreenId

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

    def check(self, case: Case) -> None:
        """Lève `ValueError` sur un cas que ce sujet ne sait pas lire, avant tout appel."""

    def system(self, case: Case) -> str: ...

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
        self._system = routing_prompt(_ROUTES, PROMPT_PATH.with_name(f"aiguillage.v{self.prompt}.md"))
        self._schema = route_schema(_ROUTES)
        self._catalogue = load_catalogue()

    def check(self, case: Case) -> None:
        _RoutingInput.model_validate(case.entree)
        _RoutingExpected.model_validate(case.attendu)

    def system(self, case: Case) -> str:
        return self._system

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
        choice, usage = await _structured(client, call, self._schema)
        # Sans choix lisible du modèle, `model_routing` retombe sur `repondre`, comme le tour.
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


# Les cas `naviguer` se jouent un lundi, dans un foyer qui n'existe pas.
_MONDAY: Final = date(2026, 12, 14)
_HOUSEHOLD: Final = UUID("00000000-0000-4000-8000-00000000f0e1")
_OTHER_MEMBER: Final = UUID("00000000-0000-4000-8000-0000000000b2")


class _NavigationInput(_Closed):
    demande: str
    prenoms: tuple[str, ...] = ()
    foyer: bool = True
    proprietaire: bool = True
    autre_membre: bool = True
    jour: date = _MONDAY

    @property
    def viewer(self) -> Viewer:
        return Viewer(
            household=_HOUSEHOLD if self.foyer else None,
            is_owner=self.proprietaire,
            other_member=_OTHER_MEMBER if self.foyer and self.autre_membre else None,
        )


class _NavigationExpected(_Closed):
    action: Literal["aller", "demander", "aucune"]
    ecrans: tuple[ScreenId, ...] = ()

    @model_validator(mode="after")
    def _screens_fit_the_action(self) -> "_NavigationExpected":
        count = {"aller": 1, "demander": 2, "aucune": 0}[self.action]
        if len(self.ecrans) != count or len(set(self.ecrans)) != count:
            raise ValueError(f"`{self.action}` attend {count} écran(s) distinct(s)")
        return self


class Navigating:
    """Le graphe `naviguer` (tâche `aiguillage`, nœud `choisir`) : un nom exact ou un mot de bug sans modèle ;
    sans foyer, la recherche dans le catalogue ; sinon le modèle, dont une sortie illisible retombe sur la
    recherche, comme un routeur qui n'a rien servi. Mesure `action` : aller au bon écran, demander entre les
    deux bons, ou ne rien faire."""

    task = "aiguillage"

    def __init__(self, prompt: int | None = None) -> None:
        self.prompt = int(naviguer.PROMPT_PATH.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        path = naviguer.PROMPT_PATH.with_name(f"choisir.v{self.prompt}.md")
        self._prompt = Template(path.read_text(encoding="utf-8"))
        self._catalogue = load_catalogue()
        self._schema = naviguer.choice_schema(self._catalogue)

    def check(self, case: Case) -> None:
        _NavigationInput.model_validate(case.entree)
        _NavigationExpected.model_validate(case.attendu)

    def system(self, case: Case) -> str:
        given = _NavigationInput.model_validate(case.entree)
        return naviguer.navigation_system(self._prompt, self._catalogue, given.viewer, given.jour)

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _NavigationInput.model_validate(case.entree)
        return (naviguer.navigation_message(given.demande, given.prenoms),)

    def calls_model(self, case: Case) -> bool:
        given = _NavigationInput.model_validate(case.entree)
        return given.foyer and naviguer.rule_choice(self._catalogue, given.demande) is None

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        given = _NavigationInput.model_validate(case.entree)
        expected = _NavigationExpected.model_validate(case.attendu)
        choice = naviguer.rule_choice(self._catalogue, given.demande)
        usage = None
        if choice is None:
            output = None
            if given.foyer:
                output, usage = await _structured(client, call, self._schema)
            if output is None:
                choice = naviguer.search_choice(self._catalogue, given.demande, given.viewer)
            else:
                choice = naviguer.model_choice(output)
        action = naviguer.settle(choice, self._catalogue, given.viewer, given.jour)
        return Judged(
            {"action": _navigation_outcome(action) == (expected.action, set(expected.ecrans))}, usage
        )

    def ideal(self, case: Case) -> str:
        expected = _NavigationExpected.model_validate(case.attendu)
        screens = [*expected.ecrans, None, None]
        return self._schema.model_validate(
            {
                "screen": screens[0],
                "alternative": screens[1],
                "confidence": 0.3 if expected.action == "demander" else 1.0,
                "params": {param.name: None for param in self._catalogue.model_params},
            }
        ).model_dump_json()


def _navigation_outcome(action: naviguer.Go | naviguer.Ask | None) -> tuple[str, set[str]]:
    if action is None:
        return "aucune", set()
    if action["type"] == "go":
        return "aller", {action["screen"]}
    return "demander", {choice["screen"] for choice in action["choices"]}


async def _structured[T: BaseModel](
    client: ModelClient, call: Call, schema: type[T]
) -> tuple[T | None, Usage | None]:
    """La sortie du modèle et son usage ; ni l'un ni l'autre pour une sortie illisible ou refusée, dont la
    passe compte alors la réserve entière."""
    try:
        structured = await client.structure(call, schema)
    except (InvalidOutputError, RefusalError):
        return None, None
    return structured.value, structured.result.usage


_SUBJECTS: Final[Mapping[str, Callable[[int | None], Subject]]] = {
    "aiguillage": Routing,
    "naviguer": Navigating,
}


def subject_for(dataset: str, prompt: int | None) -> Subject:
    if (subject := _SUBJECTS.get(dataset)) is None:
        raise LookupError(f"aucun sujet pour le jeu {dataset}")
    return subject(prompt)
