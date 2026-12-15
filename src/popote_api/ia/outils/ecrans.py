"""Le catalogue des écrans où l'assistant peut emmener (`ecrans.yaml`) : à qui chacun s'ouvre, et comment une
demande le trouve sans modèle.

Chargé en échec fermé, comme `llm-config.yaml` : un nom qui mènerait à deux écrans, un segment `$…` sans son
paramètre ou une clé inconnue empêchent l'API de démarrer, avec toutes les erreurs dites ensemble.
"""

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Final, Literal, Self
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, model_validator

CATALOGUE_PATH = Path(__file__).with_name("ecrans.yaml")
SCREEN_IDS_PATH = Path(__file__).with_name("ecrans_ids.py")

# Ce qui entoure le nom d'un écran sans rien dire de lui : « ouvre le frigo », « emmène-moi à la semaine ».
_COMMANDS: Final = sorted(
    (
        tuple(command.split())
        for command in (
            "ouvre",
            "ouvrir",
            "affiche",
            "afficher",
            "montre",
            "montre moi",
            "emmene moi",
            "amene moi",
            "mene moi",
            "va",
            "aller",
            "voir",
            "je veux voir",
            "je veux aller",
        )
    ),
    key=len,
    reverse=True,
)
_PREPOSITIONS: Final = frozenset({"a", "au", "aux", "sur", "dans", "vers", "en"})
_ARTICLES: Final = frozenset(
    {
        "le",
        "la",
        "les",
        "l",
        "mon",
        "ma",
        "mes",
        "ton",
        "ta",
        "tes",
        "notre",
        "nos",
        "un",
        "une",
        "des",
        "du",
        "de",
    }
)
_POLITENESS: Final = sorted(
    (tuple(words.split()) for words in ("stp", "svp", "s il te plait", "s il vous plait", "merci")),
    key=len,
    reverse=True,
)
_LIGATURES: Final = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE"})


def fold(text: str) -> str:
    """Minuscules, sans accent ni ponctuation, un espace entre deux mots : « Emmène-moi ! » donne
    « emmene moi »."""
    decomposed = unicodedata.normalize("NFKD", text.translate(_LIGATURES)).lower()
    # La ponctuation devient un espace avant que l'ASCII ne retire ce qu'il ignore : avec l'apostrophe
    # typographique (U+2019), « j'ai » donne « j ai » comme avec l'apostrophe droite.
    spaced = "".join(char if char.isalnum() or unicodedata.combining(char) else " " for char in decomposed)
    return " ".join(spaced.encode("ascii", "ignore").decode("ascii").split())


def gives_an_order(demand: str) -> bool:
    """La demande commence par un ordre d'ouvrir ou de montrer : « Montre-moi le budget ? »."""
    words = tuple(fold(demand).split())
    return any(words[: len(command)] == command for command in _COMMANDS)


def _core(text: str) -> str:
    """Le nom que vise une demande, sans la commande, la préposition, l'article ni la formule de politesse."""
    words = fold(text).split()
    for command in _COMMANDS:
        if tuple(words[: len(command)]) == command:
            words = words[len(command) :]
            break
    if words[:1] and words[0] in _PREPOSITIONS:
        words = words[1:]
    if words[:1] and words[0] in _ARTICLES:
        words = words[1:]
    for politeness in _POLITENESS:
        if len(words) > len(politeness) and tuple(words[-len(politeness) :]) == politeness:
            words = words[: -len(politeness)]
            break
    return " ".join(words)


@dataclass(frozen=True, slots=True, kw_only=True)
class Viewer:
    """Ce qui ouvre ou ferme un écran à la personne : son foyer, son rôle, l'autre membre s'il y en a un."""

    household: UUID | None
    is_owner: bool
    other_member: UUID | None


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
# Un chemin du routeur du front : des segments fixes, ou `$nom` pour un segment rempli par un paramètre.
ScreenPath = Annotated[
    str, StringConstraints(pattern=r"^/(?:(?:[a-z0-9-]+|\$[a-z]+)(?:/(?:[a-z0-9-]+|\$[a-z]+))*)?$")
]
ParamName = Annotated[str, StringConstraints(pattern=r"^[a-z]+$")]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DateParam(_Closed):
    """Un jour à venir : d'aujourd'hui à `max_days_ahead` jours, jamais dans le passé."""

    name: ParamName
    kind: Literal["date"]
    max_days_ahead: PositiveInt

    def check(self, value: object, today: date) -> str | None:
        if not isinstance(value, str):
            return None
        try:
            day = date.fromisoformat(value)
        except ValueError:
            return None
        return day.isoformat() if today <= day <= today + timedelta(days=self.max_days_ahead) else None


class IntegerParam(_Closed):
    name: ParamName
    kind: Literal["integer"]
    minimum: int
    maximum: int

    @model_validator(mode="after")
    def _bounds_in_order(self) -> Self:
        if self.minimum > self.maximum:
            raise ValueError(f"{self.name} : le minimum {self.minimum} dépasse le maximum {self.maximum}")
        return self

    def check(self, value: object) -> int | None:
        # Un booléen est un entier pour Python, pas pour un nombre de parts.
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value if self.minimum <= value <= self.maximum else None


class OtherMemberParam(_Closed):
    """L'autre membre du foyer : le serveur le connaît, le modèle ne le donne jamais."""

    name: ParamName
    kind: Literal["other_member"]


Param = Annotated[DateParam | IntegerParam | OtherMemberParam, Field(discriminator="kind")]
type ModelParam = DateParam | IntegerParam


class Screen(_Closed):
    id: ScreenPath
    title: Name
    summary: Name
    synonyms: tuple[Name, ...] = ()
    intents: tuple[Name, ...] = ()
    keywords: tuple[Name, ...] = ()
    params: tuple[Param, ...] = ()
    open_without_household: bool = False
    owner_only: bool = False
    available: bool = True
    sensitive: bool = False

    @model_validator(mode="after")
    def _segments_are_params(self) -> Self:
        names = [param.name for param in self.params]
        if duplicates := sorted({name for name in names if names.count(name) > 1}):
            raise ValueError(f"{self.id} : paramètre déclaré deux fois : {', '.join(duplicates)}")
        segments = {segment[1:] for segment in self.id.split("/") if segment.startswith("$")}
        members = {param.name for param in self.params if isinstance(param, OtherMemberParam)}
        if unmatched := sorted(segments ^ members):
            raise ValueError(
                f"{self.id} : un segment `$…` est un paramètre `other_member`, et réciproquement : "
                + ", ".join(f"${name}" for name in unmatched)
            )
        return self

    @property
    def names(self) -> tuple[str, ...]:
        """Les demandes qui mènent ici sans modèle, une fois réduites à leur nom."""
        return tuple(_core(name) for name in (self.title, *self.synonyms))

    @property
    def model_params(self) -> tuple[ModelParam, ...]:
        return tuple(param for param in self.params if not isinstance(param, OtherMemberParam))

    def opens_for(self, viewer: Viewer) -> bool:
        needs_other_member = any(isinstance(param, OtherMemberParam) for param in self.params)
        return (
            self.available
            and (viewer.household is not None or self.open_without_household)
            and (viewer.is_owner or not self.owner_only)
            and (viewer.other_member is not None or not needs_other_member)
        )

    def settle_params(
        self, proposed: Mapping[str, object], viewer: Viewer, today: date
    ) -> dict[str, str | int]:
        """Les paramètres de l'écran qui tiennent : une valeur invalide ou étrangère à l'écran est écartée,
        jamais corrigée."""
        settled: dict[str, str | int] = {}
        for param in self.params:
            value: str | int | None
            match param:
                case OtherMemberParam():
                    value = None if viewer.other_member is None else str(viewer.other_member)
                case DateParam():
                    value = param.check(proposed.get(param.name), today)
                case IntegerParam():
                    value = param.check(proposed.get(param.name))
            if value is not None:
                settled[param.name] = value
        return settled


class Catalogue(_Closed):
    screens: tuple[Screen, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_screen_per_name(self) -> Self:
        errors: list[str] = []
        ids: set[str] = set()
        owners: dict[str, str] = {}
        keywords: dict[str, str] = {}
        params: dict[str, ModelParam] = {}
        for screen in self.screens:
            if screen.id in ids:
                errors.append(f"{screen.id} : écran déclaré deux fois")
            ids.add(screen.id)
            for written, name in zip((screen.title, *screen.synonyms), screen.names, strict=True):
                if not name:
                    errors.append(f"{screen.id} : « {written} » ne garde aucun mot")
                elif name in owners:
                    errors.append(f"« {name} » mène à {owners[name]} et à {screen.id}")
                owners.setdefault(name, screen.id)
            for keyword in map(fold, screen.keywords):
                if keyword in keywords:
                    errors.append(f"le mot « {keyword} » mène à {keywords[keyword]} et à {screen.id}")
                keywords.setdefault(keyword, screen.id)
            for param in screen.model_params:
                if params.setdefault(param.name, param) != param:
                    errors.append(f"le paramètre {param.name} a deux sens (le modèle le remplit pour tous)")
        if errors:
            raise ValueError("\n".join(errors))
        return self

    @property
    def model_params(self) -> tuple[ModelParam, ...]:
        """Les paramètres que le modèle peut remplir, une fois chacun."""
        return tuple({param.name: param for screen in self.screens for param in screen.model_params}.values())

    def screen(self, screen_id: str) -> Screen:
        return {screen.id: screen for screen in self.screens}[screen_id]

    def by_keyword(self, demand: str) -> Screen | None:
        """L'écran dont un mot-clé est dans la demande : ce cas ne demande jamais rien au modèle."""
        words = f" {fold(demand)} "
        return next(
            (
                screen
                for screen in self.screens
                if any(f" {fold(keyword)} " in words for keyword in screen.keywords)
            ),
            None,
        )

    def exact(self, demand: str) -> Screen | None:
        """L'écran dont la demande n'est que le nom (titre ou synonyme)."""
        core = _core(demand)
        return next((screen for screen in self.screens if core in screen.names), None)

    def search(self, query: str, viewer: Viewer) -> list[Screen]:
        """Les écrans ouverts à la personne dont un nom est dans la demande ou commence par ce qu'elle a
        tapé ; tous sans demande. Dans l'ordre du catalogue."""
        core = _core(query)
        words = f" {core} "

        def matches(screen: Screen) -> bool:
            return any(f" {name} " in words or f" {core}" in f" {name}" for name in screen.names)

        return [
            screen for screen in self.screens if screen.opens_for(viewer) and (not core or matches(screen))
        ]


def load_catalogue(path: Path | None = None) -> Catalogue:
    with (path or CATALOGUE_PATH).open(encoding="utf-8") as file:
        return Catalogue.model_validate(yaml.safe_load(file))


def render_screen_ids(catalogue: Catalogue) -> str:
    """Le module de l'énumération `ScreenId`, que le contrat publie et que le modèle reçoit."""

    def member(screen_id: str) -> str:
        words = [segment.lstrip("$") for segment in screen_id.split("/") if segment]
        return "_".join(words).replace("-", "_").upper() or "ROOT"

    members = "".join(f'    {member(screen.id)} = "{screen.id}"\n' for screen in catalogue.screens)
    return (
        '"""Généré par `scripts/genere_ecrans.py` depuis `ecrans.yaml` : ne pas modifier à la main."""\n'
        "\n"
        "from enum import StrEnum\n"
        "\n"
        "\n"
        "class ScreenId(StrEnum):\n"
        f"{members}"
    )
