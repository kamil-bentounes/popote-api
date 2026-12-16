"""Le pare-feu de charge : ce qui part vers un fournisseur de modèle est construit, puis vérifié.

Construit : des projections typées en liste blanche, chaque valeur marquée de sa provenance ; aucun
identifiant de base (le modèle voit des alias de tour) ; le contenu d'autrui délimité, jamais interprété ;
les prénoms des membres sous un marqueur que le serveur remet dans la réponse. Vérifié ensuite, en échec
fermé : un UUID, une adresse e-mail ou un prénom de membre trouvé n'importe où dans l'appel le refuse avant
qu'il parte.
"""

import re
import types
import unicodedata
from collections.abc import AsyncGenerator, AsyncIterator, Iterable, Iterator, Mapping
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, StrEnum
from typing import Annotated, Any, ClassVar, Final, Literal, Union, assert_never, get_args, get_origin
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from popote_api.ia.adaptateurs.base import (
    AudioChunk,
    Block,
    Call,
    Image,
    ModelClient,
    ModelError,
    Result,
    Structured,
    Text,
    TextDelta,
    ToolCall,
    ToolResult,
    TranscriptionCall,
)


class Provenance(StrEnum):
    MINE = "moi"
    HOUSEHOLD = "foyer"
    OTHER_MEMBER = "autre"
    SYSTEM = "systeme"
    # Le résumé du fil : écrit par un modèle, donc non fiable.
    SUMMARY = "resume"
    # Ce qu'un autre modèle a écrit, que le juge des évaluations note : non fiable de même.
    GENERATED = "modele"


def delimit(origin: Provenance, text: str, max_chars: int | None = 2_000) -> str:
    """Un contenu que le modèle lit comme une donnée : il ne peut ni fermer son bloc ni en ouvrir un autre.
    Sans `max_chars`, il part entier : le plafond de jetons de la tâche le refuse s'il est trop long."""
    # Chaque chevron devient un guillemet simple, qui n'ouvre aucune balise : chercher les seules balises
    # laisserait passer leurs variantes (accents, invisibles, homoglyphes). NFKC d'abord, pour qu'un chevron
    # pleine chasse ou petit soit un chevron.
    content = unicodedata.normalize("NFKC", text).replace("<", "\u2039")
    if max_chars is not None and len(content) > max_chars:
        content = f"{content[:max_chars]} (tronqué : {max_chars} caractères sur {len(content)})"
    return f'<donnee origine="{origin}">{content}</donnee>'


_SIMPLE_VALUES: tuple[object, ...] = (str, int, float, bool, Decimal, date, datetime, types.NoneType)
_CONTAINERS: tuple[object, ...] = (list, tuple, Union, types.UnionType)


def _is_simple_constant(value: object) -> bool:
    if isinstance(value, Enum):
        value = value.value
    return value is None or isinstance(value, str | int)


def _rewrites_values(schema: object) -> bool:
    """Un sérialiseur (`PlainSerializer` dans un `Annotated`, `json_encoders`, `field_serializer`) peut
    écrire autre chose que la valeur du champ : pydantic le note sous `serialization` dans son schéma."""
    if isinstance(schema, Mapping):
        return "serialization" in schema or any(map(_rewrites_values, schema.values()))
    if isinstance(schema, list):
        return any(map(_rewrites_values, schema))
    return False


def _check_annotation(owner: type["Projection"], name: str, annotation: object) -> None:
    """Une liste blanche, pas une liste noire : un type libre (`Any`, `dict`, un modèle quelconque, un
    `NewType` d'UUID) peut porter un identifiant ou une donnée que personne n'a choisi d'envoyer."""
    origin = get_origin(annotation)
    if origin is Literal and all(map(_is_simple_constant, get_args(annotation))):
        return
    if origin is Annotated:
        _check_annotation(owner, name, get_args(annotation)[0])
        return
    if origin in _CONTAINERS:
        for argument in get_args(annotation):
            if argument is not Ellipsis:
                _check_annotation(owner, name, argument)
        return
    if isinstance(annotation, type) and issubclass(annotation, Projection):
        if annotation.provenance is not owner.provenance:
            raise TypeError(
                f"{owner.__name__}.{name} : une projection imbriquée a la provenance de son parent"
            )
        return
    if annotation in _SIMPLE_VALUES:
        return
    if (
        isinstance(annotation, type)
        and issubclass(annotation, Enum)
        and all(map(_is_simple_constant, annotation))
    ):
        return
    raise TypeError(
        f"{owner.__name__}.{name} : une valeur simple ou une projection, ni identifiant ni objet libre"
    )


class Projection(BaseModel):
    """Ce qu'un outil rend au modèle : une liste blanche de champs, sans identifiant de base, sous sa
    provenance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provenance: ClassVar[Provenance]

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        if not isinstance(getattr(cls, "provenance", None), Provenance):
            raise TypeError(f"{cls.__name__} : une projection dit sa provenance")
        # Une instance dérivée se glisse là où son parent est attendu : elle sortirait sous l'étiquette de
        # celui-ci.
        parents = [base for base in cls.__bases__ if issubclass(base, Projection) and base is not Projection]
        if any(parent.provenance is not cls.provenance for parent in parents):
            raise TypeError(f"{cls.__name__} : une projection dérivée garde la provenance de son parent")
        if cls.model_config.get("extra") != "forbid":
            raise TypeError(f"{cls.__name__} : une projection reste fermée")
        for name, info in cls.model_fields.items():
            _check_annotation(cls, name, info.annotation)
        if cls.model_computed_fields or _rewrites_values(cls.__pydantic_core_schema__):
            raise TypeError(f"{cls.__name__} : une projection rend ses champs tels quels, sans calcul")

    def render(self) -> str:
        return delimit(self.provenance, self.model_dump_json())


@dataclass
class TurnAliases:
    """Les identifiants de base que le modèle voit sous `r1`, `r2`… le temps d'un tour ; le serveur les
    retraduit."""

    _aliases: dict[UUID, str] = field(default_factory=dict)
    _identifiers: dict[str, UUID] = field(default_factory=dict)

    def alias(self, identifier: UUID) -> str:
        if identifier not in self._aliases:
            alias = f"r{len(self._aliases) + 1}"
            self._aliases[identifier] = alias
            self._identifiers[alias] = identifier
        return self._aliases[identifier]

    def resolve(self, alias: str) -> UUID | None:
        return self._identifiers.get(alias)


# Default_Ignorable_Code_Point d'Unicode, que `unicodedata` ne donne pas : ce qui ne s'affiche pas et
# coupe pourtant un mot (U+034F, sélecteurs de variante, bouche-trous du hangeul…).
_IGNORABLE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f"
    "\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
    "\U000e0000-\U000e0fff]"
)
_FULL_STOPS = str.maketrans("\u3002\ufe52\uff0e\uff61", "....")


def _is_invisible(character: str) -> bool:
    return unicodedata.category(character) == "Cf" or _IGNORABLE.fullmatch(character) is not None


def _fold(text: str, invisible_as: str = "") -> tuple[str, list[int]]:
    """Le texte sans accents, casse ni marques, chaque invisible remplacé par `invisible_as`, et pour chaque
    caractère plié sa position dans l'original."""
    folded: list[str] = []
    origins: list[int] = []
    for position, character in enumerate(text):
        if _is_invisible(character):
            pieces = invisible_as
        else:
            decomposed = unicodedata.normalize("NFKD", character)
            pieces = "".join(c for c in decomposed if not unicodedata.category(c).startswith("M"))
            pieces = pieces.casefold().translate(_FULL_STOPS)
        folded += pieces
        origins += [position] * len(pieces)
    return "".join(folded), origins


def _foldings(text: str) -> Iterator[tuple[str, list[int]]]:
    """Un invisible ôté peut coller deux mots (`pour\u200bLéa`), laissé il peut en couper un (`L\u200béa`) :
    on cherche dans les deux lectures."""
    yield _fold(text)
    yield _fold(text, invisible_as=" ")


def _names_pattern(names: tuple[str, ...]) -> re.Pattern[str] | None:
    alternatives = []
    for name in names:
        words = re.findall(r"[^\W_]+", _fold(name)[0])
        # Un « prénom » d'une lettre masquerait chaque « j'ai » ou « l'oignon » et refuserait tout appel.
        if sum(map(len, words)) >= 2:
            # Un prénom composé se reconnaît avec ou sans tiret, espace ou trait bas entre ses parties.
            alternatives.append(r"[\W_]*".join(map(re.escape, words)))
    if not alternatives:
        return None
    alternatives.sort(key=len, reverse=True)
    return re.compile(rf"(?<![^\W_])(?:{'|'.join(alternatives)})(?![^\W_])")


def _spans(patterns: Iterable[re.Pattern[str]], text: str) -> list[tuple[int, int]]:
    """Ce que les motifs trouvent dans le texte plié, en positions de l'original ; deux trouvailles qui se
    touchent n'en font qu'une."""
    found = {
        (origins[match.start()], origins[match.end() - 1] + 1)
        for folded, origins in _foldings(text)
        for pattern in patterns
        for match in pattern.finditer(folded)
    }
    spans: list[tuple[int, int]] = []
    for start, stop in sorted(found):
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], stop))
        else:
            spans.append((start, stop))
    return spans


_MARKER = re.compile(r"⟦n\d+⟧")
# Le modèle écrit ce jeton pour l'autre membre du foyer, dont le prénom ne part jamais (plan 0.5 IA,
# § Arbitrages 3).
OTHER_MEMBER = "⟦autre⟧"
# Ce que l'assistant lit de l'autre membre du foyer, et ce qu'il n'en lit jamais (décision n° 22) : ce que
# l'écran du foyer montre de lui, sauf ce qui reste à chacun. Deux listes fermées, la source de « Ce que
# Popote sait » ; les lectures sous l'origine `autre` s'y tiennent (`ia/outils/lecture.py`, migration 0471).
SENT_FROM_THE_OTHER_MEMBER: Final = ("ses objectifs", "ses jauges", "ses repas prévus et notés")
NEVER_FROM_THE_OTHER_MEMBER: Final = (
    "ses faits retenus",
    "son fil",
    "ses signalements",
    "son adresse e-mail",
    "son poids",
)
# Un marqueur déjà écrit (par un membre, ou dans le contenu d'autrui) se confondrait avec un prénom.
_MARKER_BRACKETS = str.maketrans("⟦⟧", "[]")


def without_markers(text: str, replacement: str) -> str:
    """Un marqueur ne vaut que pour le tour qui l'a posé : un texte gardé d'un tour à l'autre n'en a aucun."""
    return _MARKER.sub(replacement, text.replace(OTHER_MEMBER, replacement))


@dataclass
class Pseudonyms:
    """Les prénoms des membres partent sous un marqueur `⟦n1⟧` et reviennent tels qu'ils étaient écrits.

    Un marqueur par graphie : « rosé » et « Rose » en ont chacun un, pour que le texte rendu ne soit jamais
    déformé, même quand un prénom est aussi un nom commun. Le jeton `⟦autre⟧` redevient `other_member_name`,
    ou « l'autre » dans un foyer d'une seule personne.
    """

    member_names: tuple[str, ...]
    other_member_name: str | None = None
    _markers: dict[str, str] = field(default_factory=dict)
    _pattern: re.Pattern[str] | None = field(init=False)
    _other_pattern: re.Pattern[str] | None = field(init=False)

    def __post_init__(self) -> None:
        if self.other_member_name is not None and self.other_member_name not in self.member_names:
            raise ValueError("Le prénom de l'autre membre doit être parmi les prénoms masqués.")
        self._pattern = _names_pattern(self.member_names)
        others = () if self.other_member_name is None else (self.other_member_name,)
        self._other_pattern = _names_pattern(others)

    def other_member_markers(self) -> tuple[str, ...]:
        """Les marqueurs déjà posés sur une graphie du prénom de l'autre membre, dans leur ordre."""
        pattern = self._other_pattern
        if pattern is None:
            return ()
        return tuple(
            marker
            for surface, marker in self._markers.items()
            if any(pattern.fullmatch(folded) for folded, _ in _foldings(surface))
        )

    def mask(self, text: str) -> str:
        text = text.translate(_MARKER_BRACKETS)
        pieces: list[str] = []
        end = 0
        for start, stop in _spans(() if self._pattern is None else (self._pattern,), text):
            surface = text[start:stop]
            marker = self._markers.setdefault(surface, f"⟦n{len(self._markers) + 1}⟧")
            pieces += [text[end:start], marker]
            end = stop
        return "".join([*pieces, text[end:]])

    def unmask(self, text: str) -> str:
        surfaces = {marker: surface for surface, marker in self._markers.items()}
        text = text.replace(OTHER_MEMBER, self.other_member_name or "l'autre")
        return _MARKER.sub(lambda match: surfaces.get(match.group(0), match.group(0)), text)

    def _mask_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.mask(value)
        if isinstance(value, Mapping):
            return {self._mask_value(key): self._mask_value(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [self._mask_value(item) for item in value]
        return value

    def _mask_block(self, block: Block) -> Block:
        match block:
            case Text(text):
                return Text(self.mask(text))
            case ToolCall(name, arguments):
                return ToolCall(name, self._mask_value(arguments))
            case ToolResult(name, content):
                return ToolResult(name, self.mask(content))
            case Image():
                return block
            case _:
                assert_never(block)

    def mask_call(self, call: Call) -> Call:
        messages = tuple(
            replace(message, blocks=tuple(map(self._mask_block, message.blocks))) for message in call.messages
        )
        return replace(call, system=self.mask(call.system), messages=messages)


class DataCategory(StrEnum):
    """Ce que « Ce que je sais de toi » nomme (spec foyer-réglages § 9.3), en codes que l'écran traduit."""

    FIRST_NAME = "first_name"
    EMAIL_ADDRESS = "email_address"
    HOUSEHOLD_NAME = "household_name"
    # Ses objectifs, ses jauges, ses repas prévus et notés (`SENT_FROM_THE_OTHER_MEMBER`).
    OTHER_MEMBER_DAY = "other_member_day"
    WEIGHT = "weight"
    MY_GOALS = "my_goals"
    MY_MEALS = "my_meals"
    WEEK = "week"
    FRIDGE = "fridge"
    SHOPPING = "shopping"
    RECIPES = "recipes"
    FACTS = "facts"
    ALLERGIES = "allergies"
    # Végétarien, plus protéiné : l'union des membres du foyer.
    TASTES = "tastes"
    PHOTOS = "photos"
    VOICE = "voice"


# Ce que les outils et les lectures d'avance de l'assistant lisent dans l'appli.
READ_IN_APP: Final = (
    DataCategory.FIRST_NAME,
    DataCategory.MY_GOALS,
    DataCategory.MY_MEALS,
    DataCategory.OTHER_MEMBER_DAY,
    DataCategory.WEEK,
    DataCategory.FRIDGE,
    DataCategory.SHOPPING,
    DataCategory.RECIPES,
    DataCategory.FACTS,
    DataCategory.ALLERGIES,
    DataCategory.TASTES,
)
# Ce qu'une projection, une photo (ticket, étiquette, prix) ou une dictée peut porter jusqu'au fournisseur, en
# plus du texte libre. Les allergies partent dans la lecture d'ouverture du tour (`household_context`).
SENT: Final = (
    DataCategory.MY_GOALS,
    DataCategory.MY_MEALS,
    DataCategory.OTHER_MEMBER_DAY,
    DataCategory.WEEK,
    DataCategory.FRIDGE,
    DataCategory.SHOPPING,
    DataCategory.RECIPES,
    DataCategory.FACTS,
    DataCategory.ALLERGIES,
    DataCategory.TASTES,
    DataCategory.PHOTOS,
    DataCategory.VOICE,
)
# Ce qui ne part jamais. Le pare-feu cherche le prénom et l'adresse dans chaque appel ; les autres, aucune
# projection ne les porte : le serveur ne tient pas le poids, et ne lit pas le nom du foyer pour l'assistant.
NEVER_SENT: Final = (
    DataCategory.FIRST_NAME,
    DataCategory.EMAIL_ADDRESS,
    DataCategory.HOUSEHOLD_NAME,
    DataCategory.WEIGHT,
)


class PayloadRefusedError(ModelError):
    """Le pare-feu a trouvé ce qui ne doit jamais partir : l'appel n'est pas fait (alerte de sécurité)."""

    code = "charge_refusee"
    message = "La charge porte une donnée qui ne doit pas partir."

    def __init__(self, kinds: frozenset[str]) -> None:
        super().__init__()
        # Ce qui a été trouvé, jamais la valeur.
        self.kinds = kinds


# Cherchés dans le texte plié, donc en minuscules. Sans borne hexadécimale : deux identifiants collés,
# ou collés à une lettre, restent des identifiants (une empreinte de 32 caractères aussi, et tant mieux).
_IDENTIFIER = re.compile(r"[0-9a-f]{8}[\W_]?[0-9a-f]{4}[\W_]?[0-9a-f]{4}[\W_]?[0-9a-f]{4}[\W_]?[0-9a-f]{12}")
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


REDACTED_CONTACT = "[contact masqué]"


def redact_contacts(text: str) -> str:
    """Un texte qui n'est pas d'un membre (une page, une recette collée) part sans ses adresses ni ses
    identifiants, que `check_payload` refuserait : ils ne servent pas à le lire et ne reviennent pas."""
    pieces: list[str] = []
    end = 0
    for start, stop in _spans((_IDENTIFIER, _ADDRESS), text):
        pieces += [text[end:start], REDACTED_CONTACT]
        end = stop
    return "".join([*pieces, text[end:]])


def _strings(value: Any) -> Iterator[str]:
    """Les textes d'une valeur JSON ; tout autre type (ensemble, octets, UUID, objet) est refusé, puisqu'on
    ne sait pas ce que l'adaptateur en écrira."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise PayloadRefusedError(frozenset({"illisible"}))
            yield key
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, int | float):
        # Un identifiant retraduit peut revenir en entier (`UUID.int`).
        yield str(value)
    elif value is not None:
        raise PayloadRefusedError(frozenset({"illisible"}))


def _payload_strings(call: Call) -> Iterator[str]:
    yield call.system
    for message in call.messages:
        for block in message.blocks:
            match block:
                case Text(text):
                    yield text
                case ToolCall(name, arguments):
                    yield name
                    yield from _strings(arguments)
                case ToolResult(name, content):
                    yield from (name, content)
                case Image():
                    # Une photo ne se lit pas ici : c'est la classe de données D2 qui décide où elle part.
                    pass
                case _:
                    assert_never(block)
    for tool in call.tools:
        yield from (tool.name, tool.description)
        yield from _strings(tool.parameters)


def check_payload(
    call: Call, member_names: tuple[str, ...], response_schema: Mapping[str, Any] | None = None
) -> None:
    """Parcourt tout ce qui part (consignes, messages, outils et leurs résultats) ; refuse l'appel au
    moindre identifiant, adresse ou prénom de membre. Une valeur seule (des kilocalories sans nom) ne se voit
    pas ici : seule la projection la retient."""
    kinds = forbidden_kinds([*_payload_strings(call), *_strings(response_schema)], member_names)
    if kinds:
        raise PayloadRefusedError(kinds)


def forbidden_kinds(texts: Iterable[str], member_names: tuple[str, ...]) -> frozenset[str]:
    """Ce qui ne part jamais vers un modèle et que ces textes portent : identifiant, adresse ou prénom."""
    pattern = _names_pattern(member_names)
    kinds: set[str] = set()
    for text in texts:
        for folded, _ in _foldings(text):
            if _IDENTIFIER.search(folded):
                kinds.add("identifiant")
            if _ADDRESS.search(folded):
                kinds.add("adresse")
            if pattern is not None and pattern.search(folded):
                kinds.add("prenom")
    return frozenset(kinds)


@dataclass(frozen=True)
class GuardedClient:
    """Un client dont chaque appel passe `check_payload` avant de partir : le routeur n'en tient pas
    d'autre."""

    inner: ModelClient
    member_names: tuple[str, ...]

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        check_payload(call, self.member_names)
        async for event in self.inner.stream(call):
            yield event

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        check_payload(call, self.member_names, schema.model_json_schema())
        return await self.inner.structure(call, schema)

    async def transcribe(self, call: TranscriptionCall) -> Result:
        # Le son, la classe D3 décide seule où il peut partir ; le vocabulaire est du texte, vérifié ici.
        kinds = forbidden_kinds(call.vocabulary, self.member_names)
        if kinds:
            raise PayloadRefusedError(kinds)
        return await self.inner.transcribe(call)

    async def speak(self, call: Call) -> AsyncGenerator[AudioChunk | Result]:
        check_payload(call, self.member_names)
        async with aclosing(self.inner.speak(call)) as events:
            async for event in events:
                yield event
