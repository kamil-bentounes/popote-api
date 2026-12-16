"""Ce qu'une étape écrite dit d'elle-même, sans modèle (spec Cuisiner § 4.5, § 8.2) : pur, port de
`analyserEtape` (`worker/src/etape.ts`).

Le verbe, l'appareil, la durée, la température et la nature d'une étape se lisent dans son texte, puis
dans le référentiel des durées (`default_duration`) : une durée écrite est `written`, celle du référentiel
`estimated`, jamais l'une pour l'autre. Une phrase qui ne décrit aucun geste (« Bon appétit ! ») n'est pas
une action : elle n'a ni durée ni nature. Les réponses sont celles de l'original, étape pour étape
(`tests/fixtures/generees/etapes.json`), sauf ces écarts voulus :

- une durée, une température ou des grammes ne s'écrivent qu'en chiffres 0 à 9 ;
- un verbe du référentiel est un texte, pas un motif : ses caractères spéciaux sont échappés ;
- un verbe en -er ne se lit pas dans le nom qui porte son radical (« plat à gratin » n'est pas « gratiner ») ;
- deux verbes à appareil en tête de phrase : le premier écrit est le geste (« mixez le cabillaud cuit » est
  mixer, pas cuire) ;
- aucune température n'est supposée : l'original en cherchait une sous le nom du verbe parmi des noms de
  préparation (« gratin »), qu'aucun verbe ne porte ; une température non écrite reste inconnue ;
- ce qui va au froid attend, même sans « laisser » (« mettre dans le frigo 2 heures ») ;
- cuire à la poêle, au gaufrier ou des deux côtés se surveille, comme ce qui se retourne ou se remue sur le
  feu ;
- un participe qui dit un état n'est pas le geste (« lorsque le rôti est cuit, le sortir »), ni l'état visé
  (« jusqu'à ce que le mélange blanchisse »), ni le froid d'où l'on sort un aliment (« sortez le beurre du
  réfrigérateur ») ;
- un nom qui porte le radical d'un verbe en -er, après un article, n'est pas ce verbe (« les tranches ») ;
- les durées d'une étape s'ajoutent, sauf celle qui date l'étape (« au bout des 25 minutes »), qui revient
  (« toutes les 5 minutes ») ou qui est l'autre choix (« ou 1 h ») ; « 20 ou 25 minutes » en vaut le milieu ;
  une durée par crêpe compte chaque crêpe ;
- une nuit est une durée ; « air-fryer » s'écrit aussi avec un trait d'union, « sous pression » dit
  l'autocuiseur ;
- une attente entre parenthèses ne fait pas attendre l'étape (« déposer le beurre (laisser le refroidir) ») ;
- une vitesse, le sens inverse ou le Varoma disent le robot cuiseur sans qu'il soit nommé.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from popote_api.domain.recipes.durations import StepNature, TimeOrigin

# « saler » donne « sal », et un préfixe aussi court attrape « saladier » : sous cette longueur, les formes
# du verbe s'énumèrent.
_SHORT_STEM: Final = 5
# L'impératif est en tête de phrase : un verbe lu là décrit le geste, plus loin il peut décrire un aliment
# (« les poivrons coupés en lanières »).
_HEAD_WORDS: Final = 4
_GRAMS_PER_STEP: Final = Decimal(250)
_MAXIMUM_FACTOR: Final = Decimal(3)
_TENTH: Final = Decimal("0.1")
_UNIT: Final = Decimal(1)

# Les appareils du référentiel des durées ne sont pas ceux que l'on coche : une poêle et une casserole
# occupent chacune un feu, et c'est « plaques » que l'on coche.
_CATALOGUE_APPLIANCES: Final = {"poele": "plaques", "casserole": "plaques", "plaque": "plaques"}
# Le plus précis d'abord.
_WRITTEN_APPLIANCES: Final = tuple(
    (re.compile(pattern), appliance)
    for pattern, appliance in (
        (r"\bair[-\s]?fry(?:er|euse)|friteuse\s+(?:sans|a)\s+huile", "air_fryer"),
        (r"\bmicro[-\s]?ondes?\b", "micro_ondes"),
        (r"\b(?:autocuiseur|cocotte[-\s]minute|cookeo)\b|\bsous\s+pression\b", "autocuiseur"),
        (r"\b(?:thermomix|robot\s+cuiseur|companion)\b", "robot_cuiseur"),
        (r"\b(?:blender|mixeur|mixer\s+plongeant)\b", "blender"),
        (r"\b(?:batteur|fouet\s+electrique|robot\s+pat)", "batteur"),
        # Une recette pour robot cuiseur ne le nomme pas à chaque étape, elle donne ses réglages. Un blender
        # ou un batteur a aussi des vitesses : nommés, ils passent avant.
        (r"\bvitesse\s+(?:[0-9]|cuillere|mijotage|turbo)|\bsens\s+inverse\b|\bvaroma\b", "robot_cuiseur"),
        (r"\bfour\b(?!\s*(?:chette|nir))", "four"),
        (r"\b(?:poele|sauteuse|wok|casserole|faitout|fait[-\s]tout|cocotte|marmite|plaque)", "plaques"),
    )
)

# « 1 h 30 », « 10 à 15 minutes » ou « 20 ou 25 minutes », « 25 min », puis les durées écrites en toutes
# lettres mais sans ambiguïté ; « quelques minutes » en a une : on ne devine pas. À la même place, la plus
# longue écriture d'abord.
_DURATION: Final = re.compile(
    r"(?P<hours>[0-9]+)\s*h(?:eures?)?\s*(?P<and_minutes>[0-9]{1,2})\b"
    r"|(?P<low>[0-9]+)\s*(?:a|-|et|ou)\s*(?P<high>[0-9]+)\s*(?P<span_unit>min|minutes?|h|heures?)\b"
    r"|(?P<amount>[0-9]+(?:[.,][0-9]+)?)\s*(?P<unit>min|minutes?|mn|h|heures?|secondes?|sec)\b"
    r"|\b(?P<half_hour>une?\s+demi[-\s]heure)\b"
    r"|\b(?P<quarter_hour>un\s+quart\s+d.?\s*heure)\b"
    r"|\b(?P<one_hour>une\s+heure)\b"
    r"|\b(?P<night>(?:une|1|la)\s+nuit)\b"
)
_WORDED_MINUTES: Final = {
    "half_hour": Decimal(30),
    "quarter_hour": Decimal(15),
    "one_hour": Decimal(60),
    # Ce qui passe la nuit au frais y reste huit heures au moins.
    "night": Decimal(480),
}
# Une durée qui date l'étape (« au bout des 25 minutes »), qui revient (« toutes les 5 minutes ») ou qui est
# l'autre choix (« ou 1 h ») ne s'ajoute pas à ce que dure l'étape.
_NOT_THE_STEP_LENGTH_BEFORE: Final = re.compile(
    r"(?:\bau\s+bout\s+(?:de|des|du|d)|\bapres|\btou(?:te)?s\s+les|\bou)\W*$"
)
_NOT_THE_STEP_LENGTH_AFTER: Final = re.compile(r"\W*avant\s+la\s+fin\b")
# La poêle ou le gaufrier ne cuit qu'une pièce à la fois : « 2 minutes par crêpe » se répète pour chacune.
_PER_PIECE: Final = re.compile(r"\s*(?:par|pour\s+chaque)\s+(?:crepe|galette|gaufre|pancake|blini)s?\b")
_DEGREES: Final = re.compile(r"([0-9]{2,3})\s*°?\s*c\b|\b([0-9]{2,3})\s*degres?")
_THERMOSTAT: Final = re.compile(r"\bth(?:ermostat)?\.?\s*([0-9]{1,2})\b")
# Le thermostat français vaut 30 °C par cran : une convention, universelle dans les recettes.
_DEGREES_PER_NOTCH: Final = 30
_GRAMS: Final = re.compile(r"([0-9]+(?:[.,][0-9]+)?)\s*(kg|kilos?|g|gr|grammes?)\b")

# Une étape où l'on attend, et rien d'autre, n'est pas du travail : « laissez décongeler 2 heures » n'a pas de
# verbe du référentiel mais une durée, qui comptait deux heures de cuisine. Un geste dans la même phrase rend
# la main.
_WAITING: Final = re.compile(
    r"\b(laisse[rz]?|laissant|reserve[rz]?|patiente[rz]?)\b.{0,40}\b(repose|reposer|refroidi|refroidir|decongel"
    r"|tiedir|lever|pousser|mariner|macerer|infuser|prendre|figer|durcir|degorger|dessale|tremper|au frais"
    r"|au froid|au refrigerateur|au frigo|a temperature ambiante)"
)
_WAITING_HEADER: Final = re.compile(r"^\s*(repos|attente|temps de (repos|pousse|levee|pause))\b")
# Au froid, on attend, que la phrase dise « laisser » ou non : « mettre dans le frigo 2 heures ».
_IN_THE_COLD: Final = re.compile(
    r"\b(?:au|dans\s+(?:le|un))\s+(?:frigo|refrigerateur|congelateur)\b|\bau\s+(?:frais|froid)\b"
)
_HANDS_STILL_BUSY: Final = re.compile(r"\b(remu|fouett|melang|tourn|surveill|arros|retourn|verifi)")
# « (laisser le refroidir un peu avant de l'incorporer) » dit comment préparer un ingrédient, pas l'étape.
_ASIDE: Final = re.compile(r"\([^)]*\)")
# Ce qui cuit à la poêle ou au gaufrier se retourne ou se sort à point : on le surveille, à la différence de
# ce qui cuit dans l'eau de la casserole. Ce qui se retourne ou se remue sur le feu se surveille, quel que
# soit le verbe (« faire chauffer une poêle… avant de la retourner », « faites-les rissoler en remuant »).
_COOKING_VERB: Final = "cuire"
_ON_THE_HEAT: Final = "plaques"
_PAN: Final = re.compile(r"\b(?:poele|sauteuse|wok|plancha|crepiere|gaufrier|appareil\s+a\s+gaufres)")
_FLIPPED: Final = re.compile(
    r"\b(?:chaque|des\s+(?:deux|2)|les\s+(?:deux|2))\s+(?:cotes?|faces?)\b|\bretourn"
)
# Ce qu'on fait rissoler en remuant se surveille ; ce qu'on « laisse mijoter en remuant » ne se remue que de
# temps en temps.
_STIRRED: Final = re.compile(r"\ben\s+(?:remuant|melangeant|tournant)\b|\bremue[rz]?\b")
_LEFT_TO_COOK: Final = re.compile(r"\blaisse[rz]?\b")
# « Lorsque le rôti est cuit » dit quand vient le geste, pas une cuisson : le participe qui suit un état ne se
# lit pas comme un verbe.
_STATE: Final = re.compile(
    r"\b(?:est|sont|soit|soient|sera|seront|etre|une\s+fois)\s+(?:bien\s+|tres\s+|presque\s+)?\w+"
)
# Après un article, « tranche » ou « mélange » est un nom ; « les trancher » reste un geste.
_DETERMINER: Final = re.compile(
    r"\b(?:le|la|les|l|un|une|des|de|du|d|en|au|aux|ce|ces|cette|sa|ses|son|leurs?|chaque|quelques"
    r"|fines?|grosses?|petites?|belles?|epaisses?)\W*$"
)
_WORD: Final = re.compile(r"\w+")
# « jusqu'à ce que le mélange blanchisse » dit quand s'arrêter : ce qui le suit n'est pas le geste.
_TARGET_STATE: Final = re.compile(r"\bjusqu\W*a\s+ce\s+qu[^.,;:!?]*")
# « Sortez le beurre du réfrigérateur » dit d'où il vient : rien n'y va au froid.
_OUT_OF_THE_COLD: Final = re.compile(r"\b(?:du|hors\s+du)\s+(?:frigo|refrigerateur|congelateur)\b")


@dataclass(frozen=True, slots=True)
class DurationRow:
    """Une ligne de `default_duration`."""

    verb: str
    appliance_type: str | None
    base_minutes: Decimal
    nature: StepNature
    scales_with_weight: bool  # `lineaire_plafonne` : la durée suit les grammes cités, jusqu'au triple


@dataclass(frozen=True, slots=True)
class ReadStep:
    is_action: bool
    verb: str | None  # celui du référentiel
    appliance: str | None  # un code de `appliance_catalog`
    minutes: Decimal | None
    time_origin: TimeOrigin | None  # `written` ou `estimated`, avec une durée seulement
    temperature_c: int | None  # écrite
    nature: StepNature | None


_NOT_AN_ACTION: Final = ReadStep(False, None, None, None, None, None, None)


@dataclass(frozen=True, slots=True)
class _Verb:
    canonical: str
    pattern: re.Pattern[str]
    uses_appliance: bool
    noun_forms: frozenset[str]  # celles d'un verbe en -er qu'un nom partage (« tranche », « tranches »)

    def gesture(self, text: str) -> re.Match[str] | None:
        """Le premier endroit où le verbe se lit comme un geste, pas comme le nom qui porte son radical."""
        for match in self.pattern.finditer(text):
            word = _WORD.match(text, match.start())
            if (
                word is None
                or word[0] not in self.noun_forms
                or not _DETERMINER.search(text, 0, match.start())
            ):
                return match
        return None


class StepReader:
    """Le référentiel des durées, indexé une fois : un verbe composé ou plus long passe avant (« cuire sous
    pression » avant « cuire »)."""

    def __init__(
        self, durations: Sequence[DurationRow], aliases: Mapping[str, str], non_actions: Iterable[str]
    ) -> None:
        self._durations = tuple(durations)
        self._aliases = dict(aliases)
        # Sans minuscules : `\S` deviendrait `\s` ; la casse, l'option la porte.
        self._non_actions = tuple(re.compile(_unaccented(pattern), re.IGNORECASE) for pattern in non_actions)
        with_appliance = {row.verb for row in self._durations if row.appliance_type is not None}
        verbs = dict.fromkeys([*(row.verb for row in self._durations), *self._aliases])
        self._verbs = tuple(
            _Verb(
                canonical=(canonical := self._aliases.get(verb, verb)),
                pattern=_verb_pattern(verb),
                uses_appliance=canonical in with_appliance,
                noun_forms=_noun_forms(verb),
            )
            for verb in sorted(verbs, key=lambda verb: -len(_fold(verb)))
        )

    def read(self, text: str, pieces: int | None = None) -> ReadStep:
        """`pieces` : ce que fait la recette, pour une durée écrite par crêpe ; sans lui, elle en vaut une."""
        if self.says_no_gesture(text):
            return _NOT_AN_ACTION
        folded = _fold(text.strip())
        verb = self._verb(folded)
        written_appliance = next(
            (appliance for pattern, appliance in _WRITTEN_APPLIANCES if pattern.search(folded)), None
        )
        row = self._row(verb, written_appliance)
        written_minutes = _written_minutes(folded, pieces)
        temperature_c = _written_temperature(folded)
        if verb is None and written_minutes is None:
            return ReadStep(False, None, None, None, None, temperature_c, None)
        if written_minutes is not None:
            minutes, origin = written_minutes, TimeOrigin.WRITTEN
        elif row is not None:
            minutes, origin = _default_minutes(row, _written_grams(folded)), TimeOrigin.ESTIMATED
        else:
            minutes, origin = None, None
        appliance = written_appliance or _catalogue_appliance(None if row is None else row.appliance_type)
        if _is_waiting(_ASIDE.sub(" ", folded)):
            nature = StepNature.ALONE
        elif row is None:
            nature = StepNature.HANDS
        elif _is_watched_cooking(row, appliance, folded):
            nature = StepNature.WATCH
        else:
            nature = row.nature
        return ReadStep(
            is_action=True,
            verb=verb,
            appliance=appliance,
            minutes=minutes,
            time_origin=origin,
            temperature_c=temperature_c,
            nature=nature,
        )

    def says_no_gesture(self, text: str) -> bool:
        """Rien, ou une phrase qui ne décrit aucun geste (« Bon appétit ! ») : jamais une étape. Un verbe que
        le référentiel ne connaît pas, lui, peut en être une."""
        folded = _fold(text.strip())
        return not folded or any(pattern.search(folded) for pattern in self._non_actions)

    def _verb(self, folded: str) -> str | None:
        """Le verbe qui mobilise un appareil gagne (« ajoutez le poulet et faites-le dorer » occupe la poêle),
        puis celui de tête de phrase. Deux verbes à appareil en tête : le premier écrit est l'impératif, celui
        qui le suit décrit un aliment (« mixez le cabillaud cuit »)."""
        gestures = _OUT_OF_THE_COLD.sub(" ", _TARGET_STATE.sub(" ", _STATE.sub(" ", folded)))
        head = " ".join(re.split(r"\s+", gestures)[:_HEAD_WORDS])
        found = [verb for verb in self._verbs if verb.gesture(gestures)]
        at_head = [verb for verb in found if verb.gesture(head)]
        chosen = next(
            (
                verb
                for candidates in (
                    _in_written_order([verb for verb in at_head if verb.uses_appliance], head),
                    [verb for verb in found if verb.uses_appliance],
                    at_head,
                    found,
                )
                for verb in candidates
            ),
            None,
        )
        return None if chosen is None else chosen.canonical

    def _row(self, verb: str | None, written_appliance: str | None) -> DurationRow | None:
        """Ce qui est écrit prime sur ce que le référentiel suppose : l'appareil écrit choisit la ligne."""
        rows = [row for row in self._durations if row.verb == verb]
        if written_appliance is not None:
            for row in rows:
                if _catalogue_appliance(row.appliance_type) == written_appliance:
                    return row
        return next((row for row in rows if row.appliance_type is None), rows[0] if rows else None)


def _in_written_order(verbs: Iterable[_Verb], text: str) -> list[_Verb]:
    """Ceux qui se lisent dans `text`, dans l'ordre où ils y sont écrits ; au même endroit, l'ordre reçu (le
    plus long d'abord)."""
    positions = [(match.start(), verb) for verb in verbs if (match := verb.gesture(text))]
    return [verb for _, verb in sorted(positions, key=lambda position_and_verb: position_and_verb[0])]


def _fold(text: str) -> str:
    """Accents et casse retirés : on compare des radicaux, pas des orthographes."""
    return _unaccented(text.lower())


def _unaccented(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return stripped.replace("œ", "oe").replace("Œ", "OE").replace("æ", "ae").replace("Æ", "AE")


def _stem(verb: str) -> str:
    """On ne conjugue pas, on coupe : « émincer » donne « eminc », qui attrape « émincez » et « émincés ».
    Les verbes en -vrir et -frir ne gardent pas le « i » : « couvrir » se conjugue « couvrez »."""
    first = _fold(verb).split()[0]
    if first.endswith("er"):
        return first[:-2]
    return re.sub(r"re$", "", re.sub(r"ir$", "i", re.sub(r"([vf])rir$", r"\1r", first)))


def _short_forms(stem: str, infinitive: str) -> re.Pattern[str]:
    """Un radical court ne se préfixe pas, ses formes s'énumèrent, par groupe ; la fin de mot écarte
    « cuillère » pour « cuire »."""
    if infinitive.endswith("ir"):
        endings = "r|t|ts|s|e|es|ssez|ssent|ssons|ssant"
    elif infinitive.endswith("re"):
        endings = "re|res|t|te|tes|ts|sez|sent|sons|sant|s|ez|e|es"
    else:
        endings = "er|ez|e|es|ee|ees|ant|ons"
    return re.compile(rf"\b{re.escape(stem)}(?:{endings})\b")


def _noun_forms(verb: str) -> frozenset[str]:
    first = _fold(verb).split()[0]
    if not first.endswith("er"):
        return frozenset()
    return frozenset({first[:-1], f"{first[:-1]}s"})


def _verb_pattern(verb: str) -> re.Pattern[str]:
    """« faire revenir » : le premier mot se conjugue, les suivants suivent à deux mots au plus."""
    words = _fold(verb).split()
    stem = _stem(verb)
    if len(words) == 1:
        if len(stem) < _SHORT_STEM:
            return _short_forms(stem, words[0])
        # Un verbe en -er ne s'écrit jamais réduit à son radical : « gratin » est le plat, pas « gratiner ».
        ending = r"\w" if words[0].endswith("er") else ""
        return re.compile(rf"\b{re.escape(stem)}{ending}")
    rest = r"\S*\s+".join(re.escape(re.sub(r"er$", "", word)) for word in words[1:])
    return re.compile(rf"\b{re.escape(stem)}\S*\s+(?:\w+\s+){{0,2}}{rest}")


def _written_minutes(folded: str, pieces: int | None) -> Decimal | None:
    """« 1 h 30 », « 10 à 15 minutes » (le milieu), « 25 min », « une demi-heure », « une nuit » : leur somme,
    ou la durée d'une crêpe autant de fois que la recette en fait."""
    lengths: list[Decimal] = []
    for match in _DURATION.finditer(folded):
        if _NOT_THE_STEP_LENGTH_BEFORE.search(folded, 0, match.start()) or _NOT_THE_STEP_LENGTH_AFTER.match(
            folded, match.end()
        ):
            continue
        minutes = _minutes(match)
        if _PER_PIECE.match(folded, match.end()):
            return minutes * (pieces or 1)
        lengths.append(minutes)
    return sum(lengths, Decimal(0)) if lengths else None


def _minutes(match: re.Match[str]) -> Decimal:
    if match["hours"] is not None:
        return Decimal(int(match["hours"]) * 60 + int(match["and_minutes"]))
    if match["low"] is not None:
        middle = (Decimal(match["low"]) + Decimal(match["high"])) / 2
        return middle * 60 if match["span_unit"].startswith("h") else middle
    if match["amount"] is not None:
        amount = Decimal(match["amount"].replace(",", "."))
        if match["unit"].startswith("h"):
            return amount * 60
        if match["unit"].startswith("sec"):
            return max(_UNIT, (amount / 60).quantize(_UNIT, ROUND_HALF_UP))
        return amount
    return next(minutes for name, minutes in _WORDED_MINUTES.items() if match[name] is not None)


def _written_temperature(folded: str) -> int | None:
    """« 180 °C », « 210 degrés », « th. 6 »."""
    if degrees := _DEGREES.search(folded):
        return int(degrees[1] or degrees[2])
    if thermostat := _THERMOSTAT.search(folded):
        return int(thermostat[1]) * _DEGREES_PER_NOTCH
    return None


def _written_grams(folded: str) -> Decimal | None:
    amounts = [
        Decimal(match[1].replace(",", ".")) * (1000 if match[2].startswith("k") else 1)
        for match in _GRAMS.finditer(folded)
    ]
    return sum(amounts, Decimal(0)) if amounts else None


def _default_minutes(row: DurationRow, grams: Decimal | None) -> Decimal:
    factor = _UNIT
    if row.scales_with_weight and grams:
        factor = min(_MAXIMUM_FACTOR, max(_UNIT, grams / _GRAMS_PER_STEP))
    return (row.base_minutes * factor).quantize(_TENTH, ROUND_HALF_UP)


def _catalogue_appliance(appliance_type: str | None) -> str | None:
    return None if appliance_type is None else _CATALOGUE_APPLIANCES.get(appliance_type, appliance_type)


def _is_waiting(folded: str) -> bool:
    if not (_WAITING.search(folded) or _WAITING_HEADER.search(folded) or _IN_THE_COLD.search(folded)):
        return False
    return not _HANDS_STILL_BUSY.search(folded)


def _is_watched_cooking(row: DurationRow, appliance: str | None, folded: str) -> bool:
    if appliance != _ON_THE_HEAT:
        return False
    if _FLIPPED.search(folded) or (_STIRRED.search(folded) and not _LEFT_TO_COOK.search(folded)):
        return True
    return row.verb == _COOKING_VERB and _PAN.search(folded) is not None
