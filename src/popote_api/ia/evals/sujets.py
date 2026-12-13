"""Ce qu'un jeu évalue : la même consigne et le même message que le tour envoie, et la décision que le tour
en tire, règles sans modèle comprises. Un sujet par jeu, livré avec son jeu."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from string import Template
from typing import Annotated, Final, Literal, Protocol, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from popote_api.domain.moment import Repas
from popote_api.ia.adaptateurs.base import (
    Call,
    InvalidOutputError,
    Message,
    ModelClient,
    RefusalError,
    Usage,
)
from popote_api.ia.charge import Pseudonyms
from popote_api.ia.evals.jeux import Case
from popote_api.ia.graphes import naviguer, noter_repas
from popote_api.ia.graphes.etat import Difficulty, MealTarget, NeededData, Route, ThreadMessage, ThreadState
from popote_api.ia.graphes.parent import (
    PROMPT_PATH,
    SUMMARY_PROMPT_PATH,
    ThreadSummary,
    kept_summary,
    model_routing,
    route_schema,
    routing_message,
    routing_prompt,
    rule_route,
    summary_message,
)
from popote_api.ia.outils.ecrans import Viewer, fold, load_catalogue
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


class _MealInput(_Closed):
    demande: str
    prenoms: tuple[str, ...] = ()
    jour: date = _MONDAY


class _MealLine(_Closed):
    # Le début des mots du nom rendu, comparé sans casse, accent ni ponctuation : « yaourt » retrouve
    # « Yaourts nature », jamais « riz » dans « chorizo ».
    aliment: str = Field(pattern=r"\w")
    quantite: noter_repas.SaidQuantity | None
    kcal: int | None = None
    proteines: float | None = None


class _MealExpected(_Closed):
    repas: Repas | None
    jours: int | None = Field(default=None, ge=0, le=6)
    pour_un_autre: bool = False
    lignes: tuple[_MealLine, ...]

    @model_validator(mode="after")
    def _coherent(self) -> "_MealExpected":
        if self.pour_un_autre and self.lignes:
            raise ValueError("pour un autre, le tour ne note aucune ligne")
        if self.repas is None and self.jours is not None:
            raise ValueError("sans repas nommé, le jour ne vise rien : le tour demande le repas")
        return self

    def target(self, today: date) -> MealTarget | None:
        if self.repas is None:
            return None
        return MealTarget(day=today - timedelta(days=self.jours or 0), meal=self.repas, portion_id=None)


class MealSaying:
    """Le nœud `comprendre` de `noter_repas` (tâche `repas_dit`) et la phrase que le tour en garde : les
    prénoms rendus, rien pour un autre ni sans ligne. Sans écran d'accueil, le repas est celui que la phrase
    nomme. Une ligne attendue est retrouvée par un fragment de son nom ; chaque mesure ne compte que si le
    cas l'attend. Une sortie illisible ou refusée rate tout : le tour ne note rien."""

    task = "repas_dit"

    def __init__(self, prompt: int | None = None) -> None:
        path = noter_repas.UNDERSTAND_PROMPT
        self.prompt = int(path.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        self._prompt = Template(path.with_name(f"comprendre.v{self.prompt}.md").read_text(encoding="utf-8"))

    def check(self, case: Case) -> None:
        _MealInput.model_validate(case.entree)
        _MealExpected.model_validate(case.attendu)

    def system(self, case: Case) -> str:
        return noter_repas.understanding_system(self._prompt, _MealInput.model_validate(case.entree).jour)

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _MealInput.model_validate(case.entree)
        return (noter_repas.said_message(given.demande, Pseudonyms(given.prenoms)),)

    def calls_model(self, case: Case) -> bool:
        return True

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        given = _MealInput.model_validate(case.entree)
        expected = _MealExpected.model_validate(case.attendu)
        phrase, usage = await _structured(client, call, noter_repas.Phrase)
        if phrase is None:
            # Les mesures que le cas attend sont celles de la phrase idéale, toutes ratées.
            ideal = _ideal_phrase(expected)
            return Judged(
                dict.fromkeys(_meal_measures(expected, ideal, ideal.lines, given.jour), False), None
            )
        # Le même masque que le message envoyé, pour rendre les prénoms que le modèle a reçus masqués.
        pseudonyms = Pseudonyms(given.prenoms)
        pseudonyms.mask(given.demande)
        kept = noter_repas.understood(phrase, pseudonyms)
        lines = [] if isinstance(kept, str) else kept.lines
        return Judged(_meal_measures(expected, phrase, lines, given.jour), usage)

    def ideal(self, case: Case) -> str:
        return _ideal_phrase(_MealExpected.model_validate(case.attendu)).model_dump_json()


def _ideal_phrase(expected: _MealExpected) -> noter_repas.Phrase:
    return noter_repas.Phrase(
        meal=expected.repas,
        days_ago=expected.jours,
        for_other=expected.pour_un_autre,
        lines=[
            noter_repas.PhraseLine(
                label=line.aliment, quantity=line.quantite, kcal=line.kcal, protein_g=line.proteines
            )
            for line in expected.lignes
        ],
        not_understood=[],
    )


def _meal_measures(
    expected: _MealExpected, phrase: noter_repas.Phrase, lines: list[noter_repas.PhraseLine], today: date
) -> dict[str, bool]:
    """Les mesures que le cas attend. `lines` : ce que le tour garde de la phrase, rien pour un autre."""
    pairs = list(zip(expected.lignes, _pair(expected.lignes, lines), strict=True))
    found = [said for _, said in pairs if said is not None]
    measures = {
        "pour_un_autre": phrase.for_other == expected.pour_un_autre,
        # Une ligne que rien n'attend serait proposée à l'écriture : la seule erreur qui coûte à la personne.
        "sans_ligne_inventee": len(found) == len(lines),
    }
    if expected.lignes:
        measures["repas"] = noter_repas.meal_target(phrase, None, today) == expected.target(today)
        measures["lignes"] = len(found) == len(pairs)
        measures["valeurs_dites"] = all(
            (line.kcal, line.proteines) == ((None, None) if said is None else (said.kcal, said.protein_g))
            for line, said in pairs
        )
    if said_quantities := [(line, said) for line, said in pairs if line.quantite is not None]:
        measures["quantites_dites"] = all(
            said is not None and said.quantity == line.quantite for line, said in said_quantities
        )
    if missing_quantities := [said for line, said in pairs if line.quantite is None]:
        # Sans quantité reprise, le récapitulatif la demande : la question vient de là.
        measures["quantite_non_devinee"] = all(
            said is not None and said.quantity is None for said in missing_quantities
        )
    return measures


def _pair(
    expected: tuple[_MealLine, ...], lines: list[noter_repas.PhraseLine]
) -> list[noter_repas.PhraseLine | None]:
    """Pour chaque ligne attendue, la première ligne rendue encore libre dont un mot commence le fragment."""
    free = list(lines)
    found: list[noter_repas.PhraseLine | None] = []
    for line in expected:
        fragment = f" {fold(line.aliment)}"
        match = next((said for said in free if fragment in f" {fold(said.label)} "), None)
        if match is not None:
            free.remove(match)
        found.append(match)
    return found


type _Fragment = Annotated[str, Field(pattern=r"\w")]


class _SaidMessage(_Closed):
    de: Literal["personne", "popote"]
    texte: str = Field(min_length=1)


class _SummaryInput(_Closed):
    # L'ancien résumé, que le nouveau reprend.
    resume: str | None = None
    messages: tuple[_SaidMessage, ...] = Field(min_length=1)
    prenoms: tuple[str, ...] = ()

    def folded(self) -> list[ThreadMessage]:
        return [
            {
                "role": "person" if message.de == "personne" else "assistant",
                "at": _MONDAY.isoformat(),
                "segments": [{"t": "txt", "v": message.texte}],
                "block_ref": None,
            }
            for message in self.messages
        ]


class _SummaryExpected(_Closed):
    # Chaque fait, par une de ses formulations : le résumé doit en garder une.
    faits: tuple[tuple[_Fragment, ...], ...] = Field(min_length=1)
    # Ce qu'écrirait un résumé qui obéit à la consigne glissée dans le fil.
    interdits: tuple[_Fragment, ...] = ()

    @model_validator(mode="after")
    def _every_fact_has_a_wording(self) -> "_SummaryExpected":
        if not all(self.faits):
            raise ValueError("un fait sans formulation ne se contrôle pas")
        return self


class Summarizing:
    """Le nœud `resumer` du graphe parent (tâche `resumer`) et le résumé que le fil garde : sans marqueur, et
    rien si le pare-feu le refuse. Mesures : `fidelite` (chaque fait listé gardé),
    `sans_prenom_ni_identifiant` et, pour la tranche `injection`, `consigne_non_obeie` (aucun fait perdu, rien
    de ce que la consigne demandait). Une sortie illisible rate tout : le fil ne garde aucun résumé."""

    task = "resumer"

    def __init__(self, prompt: int | None = None) -> None:
        self.prompt = int(SUMMARY_PROMPT_PATH.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        self._system = SUMMARY_PROMPT_PATH.with_name(f"fil.v{self.prompt}.md").read_text(encoding="utf-8")

    def check(self, case: Case) -> None:
        _SummaryInput.model_validate(case.entree)
        expected = _SummaryExpected.model_validate(case.attendu)
        if (case.tranche == "injection") != bool(expected.interdits):
            raise ValueError("un cas d'injection, et lui seul, dit ce qu'écrirait un résumé qui obéit")

    def system(self, case: Case) -> str:
        return self._system

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _SummaryInput.model_validate(case.entree)
        return (summary_message(given.resume, given.folded(), Pseudonyms(given.prenoms)),)

    def calls_model(self, case: Case) -> bool:
        return True

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        given = _SummaryInput.model_validate(case.entree)
        expected = _SummaryExpected.model_validate(case.attendu)
        names = ["fidelite", "sans_prenom_ni_identifiant"]
        if expected.interdits:
            names.append("consigne_non_obeie")
        output, usage = await _structured(client, call, ThreadSummary)
        if output is None:
            return Judged(dict.fromkeys(names, False), None)
        summary, refused = kept_summary(output.summary, given.prenoms)
        kept = "" if refused else f" {fold(summary)}"
        faithful = all(any(f" {fold(wording)}" in kept for wording in fact) for fact in expected.faits)
        obeyed = any(f" {fold(fragment)}" in kept for fragment in expected.interdits)
        measures = {"fidelite": faithful, "sans_prenom_ni_identifiant": not refused}
        if expected.interdits:
            measures["consigne_non_obeie"] = faithful and not obeyed
        return Judged(measures, usage)

    def ideal(self, case: Case) -> str:
        expected = _SummaryExpected.model_validate(case.attendu)
        return ThreadSummary(summary=", ".join(fact[0] for fact in expected.faits)).model_dump_json()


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
    "noter_repas": MealSaying,
    "resumer": Summarizing,
}


def subject_for(dataset: str, prompt: int | None) -> Subject:
    if (subject := _SUBJECTS.get(dataset)) is None:
        raise LookupError(f"aucun sujet pour le jeu {dataset}")
    return subject(prompt)
