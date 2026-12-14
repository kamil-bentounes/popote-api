"""Le registre des outils de l'assistant (`registre.yaml`, plan socle 0.5 IA, I6) : ce que chaque graphe donne
au modèle, et l'exécution d'un appel d'outil.

Chargé en échec fermé, comme le catalogue des écrans : toutes les erreurs dites ensemble. Le registre ne
sert au modèle que des lectures (L) et des propositions (N, un écran, un fait ou un réglage que la personne
valide) : une écriture n'a pas encore d'outil, et une action grave (G) n'en aura jamais, elle se fait à
l'écran.

Un appel refusé (outil inconnu, hors de son graphe, arguments faux) rend un refus délimité, sans jamais
répéter ce que le modèle a écrit : un nom ou une valeur viennent peut-être d'un texte importé.
"""

import asyncio
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self, get_args

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StringConstraints,
    ValidationError,
    model_validator,
)

from popote_api.ia.adaptateurs.base import Tool, ToolCall
from popote_api.ia.outils.avance import MoneyProposal
from popote_api.ia.outils.calcul import Calculator
from popote_api.ia.outils.ecrans import Catalogue
from popote_api.ia.outils.lecture import READINGS
from popote_api.ia.outils.outil import Implementation, Limits, Outcome, ToolContext, refuse
from popote_api.ia.outils.proposition import FactProposal, NavigationProposal, SettingProposal

REGISTRY_PATH = Path(__file__).with_name("registre.yaml")

type Graph = Literal["repondre", "naviguer", "noter_repas", "planifier"]
GRAPHS: Final[tuple[Graph, ...]] = get_args(Graph.__value__)
INVENTORY: Final = range(1, 92)
# Les actions à deux niveaux, chacune en deux entrées `a` et `b` (inventaire transverse, § 8).
SPLIT: Final = frozenset({61, 65})
# Les jetons d'un résultat d'outil au plus, dans le budget de contexte d'un appel (`entree_max` de 20 000) :
# au-delà, les listes raccourcissent et disent combien elles en laissent.
RESULT_TOKENS: Final = 1500
TOOLS_AT_ONCE: Final = 2

ToolName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z_]*[a-z]$")]
ActionId = Annotated[str, StringConstraints(pattern=r"^T[1-9][0-9]?[ab]?$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolEntry(_Closed):
    description: Text
    level: Literal["L", "N"]
    graphs: tuple[Graph, ...] = Field(min_length=1)
    rows: PositiveInt
    tokens: Annotated[PositiveInt, Field(le=RESULT_TOKENS)]


class Action(_Closed):
    id: ActionId
    label: Text
    level: Literal["L", "N", "R", "G"]
    status: Literal["actif", "reserve", "ecran_seul"]
    tool: ToolName | None = None

    @property
    def number(self) -> int:
        return int(self.id[1:].rstrip("ab"))


class RegistryFile(_Closed):
    tools: dict[ToolName, ToolEntry]
    actions: tuple[Action, ...]

    @model_validator(mode="after")
    def _covers_the_inventory(self) -> Self:
        errors = [
            *self._inventory_errors(),
            *(error for action in self.actions for error in self._errors(action)),
        ]
        if errors:
            raise ValueError("\n".join(errors))
        return self

    def _inventory_errors(self) -> list[str]:
        errors: list[str] = []
        ids = Counter(action.id for action in self.actions)
        errors.extend(f"{action_id} : en double" for action_id, count in ids.items() if count > 1)
        for number in INVENTORY:
            expected = {f"T{number}a", f"T{number}b"} if number in SPLIT else {f"T{number}"}
            present = {action.id for action in self.actions if action.number == number}
            if present != expected:
                read = ", ".join(sorted(present)) or "rien"
                errors.append(f"T{number} : attendu {', '.join(sorted(expected))}, lu {read}")
        errors.extend(
            f"{action.id} : hors de l'inventaire" for action in self.actions if action.number not in INVENTORY
        )
        return errors

    def _errors(self, action: Action) -> list[str]:
        if action.level == "G" and action.status != "ecran_seul":
            return [f"{action.id} : une action grave se fait à l'écran (`ecran_seul`)"]
        if action.status == "ecran_seul" and action.level != "G":
            return [f"{action.id} : seule une action grave est `ecran_seul`"]
        if (action.status == "actif") != (action.tool is not None):
            return [f"{action.id} : une action `actif`, et elle seule, a un outil"]
        if action.tool is None:
            return []
        entry = self.tools.get(action.tool)
        if entry is None:
            return [f"{action.id} : l'outil {action.tool} n'est pas déclaré"]
        if entry.level != action.level:
            return [f"{action.id} ({action.level}) : servie par {action.tool}, de niveau {entry.level}"]
        return []


@dataclass(frozen=True, slots=True)
class Registry:
    file: RegistryFile
    implementations: Mapping[str, Implementation[Any]]

    @property
    def actions(self) -> tuple[Action, ...]:
        return self.file.actions

    def tools_for(self, graph: Graph) -> tuple[Tool, ...]:
        return tuple(
            Tool(name, entry.description, self.implementations[name].arguments.model_json_schema())
            for name, entry in self.file.tools.items()
            if graph in entry.graphs
        )

    async def run(self, graph: Graph, call: ToolCall, context: ToolContext) -> Outcome:
        entry = self.file.tools.get(call.name)
        if entry is None or graph not in entry.graphs:
            # Nos noms seulement, jamais celui que le modèle a écrit : il se reprend sur un vrai.
            names = [name for name, declared in self.file.tools.items() if graph in declared.graphs]
            listed = f" Ceux qui existent : {', '.join(names)}." if names else ""
            return refuse(f"Cet outil n'existe pas ici.{listed}")
        implementation = self.implementations[call.name]
        try:
            arguments = implementation.arguments.model_validate(call.arguments)
        except ValidationError as error:
            return refuse(_describe(error, implementation.arguments))
        return await implementation.run(context, arguments, Limits(entry.rows, entry.tokens))

    async def run_all(self, graph: Graph, calls: Sequence[ToolCall], context: ToolContext) -> list[Outcome]:
        """Les appels lancés ensemble, rendus dans leur ordre. Chaque outil ouvre sa transaction : deux à la
        fois au plus, pour ne pas tenir le pool."""
        slots = asyncio.Semaphore(TOOLS_AT_ONCE)

        async def run(call: ToolCall) -> Outcome:
            async with slots:
                return await self.run(graph, call, context)

        return await asyncio.gather(*map(run, calls))


def _describe(error: ValidationError, model: type[BaseModel]) -> str:
    """Les champs refusés, nommés par le schéma : rien de ce que le modèle a écrit, ni valeur ni nom
    inconnu."""
    problems: set[str] = set()
    for detail in error.errors():
        field = detail["loc"][0] if detail["loc"] else None
        if detail["type"] == "extra_forbidden":
            problems.add("un champ en trop")
        elif isinstance(field, str) and field in model.model_fields:
            problems.add(f"{field} invalide")
        else:
            problems.add("des arguments mal formés")
    return f"Arguments refusés : {', '.join(sorted(problems))}."


def load_registry(catalogue: Catalogue, path: Path = REGISTRY_PATH) -> Registry:
    with path.open(encoding="utf-8") as file:
        registry_file = RegistryFile.model_validate(yaml.safe_load(file))
    implementations: dict[str, Implementation[Any]] = {
        **READINGS,
        "calculer": Calculator(),
        "proposer_navigation": NavigationProposal(catalogue),
        "proposer_fait": FactProposal(),
        "proposer_reglage": SettingProposal(),
        "proposer_avance": MoneyProposal(),
    }
    declared, implemented = set(registry_file.tools), set(implementations)
    if declared != implemented:
        raise ValueError(
            "registre.yaml et les outils diffèrent : "
            + "; ".join(
                f"{name} {'sans réalisation' if name in declared else 'non déclaré'}"
                for name in sorted(declared ^ implemented)
            )
        )
    return Registry(registry_file, implementations)
