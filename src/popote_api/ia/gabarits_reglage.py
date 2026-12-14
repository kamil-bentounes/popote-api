"""Le bloc `reglage` (plan Foyer et réglages, G22 ; spec Foyer § 9.4) : sa charge, et le récapitulatif que le
serveur en écrit.

La charge garde l'action typée (l'une des quatre de `private.applique_un_reglage`, 0541), et `de`, `a` et
`effet` tels que `public.ia_recapitule_un_reglage` (0542) les a rendus : la validation compare ce `de` au
réglage du moment, à l'octet près. Le récapitulatif vient d'un gabarit appliqué à ces seules valeurs, jamais
d'un texte du modèle : une recette, un produit ou un libellé de banque ne peut pas habiller un autre réglage.
"""

from collections.abc import Mapping
from datetime import date
from typing import Annotated, Any, Final, Literal, LiteralString, get_args
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from popote_api.ia.charge import OTHER_MEMBER
from popote_api.ia.segments import Segment, merge
from popote_api.infra.db import Base

# Les couleurs des membres, de la place 1 à la place 6 (`MEMBER_TONES` de popote-web).
Color = Literal["jaune", "menthe", "ciel", "rose", "orange", "lilas"]
COLORS: Final[tuple[Color, ...]] = get_args(Color)
Subject = Literal["fridge", "week", "budget", "household"]
SUBJECT_NAMES: Final[Mapping[Subject, str]] = {
    "fridge": "du frigo",
    "week": "de la semaine",
    "budget": "du budget",
    "household": "de Popote et du foyer",
}
WHICH_SUBJECTS: Final = "Lesquelles ? Frigo, Semaine, Budget, ou Popote et le foyer."
COLOR_TAKEN: Final = f"{OTHER_MEMBER} a déjà cette couleur. Choisis-en une autre."
COLOR_JUST_TAKEN: Final = "Cette couleur vient d'être prise. Choisis-en une autre."
ALREADY_SET: Final = "C'est déjà réglé ainsi."
SUMMARIZE: Final[LiteralString] = "select public.ia_recapitule_un_reglage(%s) as recap"


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SetGoals(_Closed):
    kind: Literal["set_goals"]
    energy_kcal: int
    protein_g: int
    effective_from: date


class SetNotificationSubject(_Closed):
    kind: Literal["set_notification_subject"]
    subject: Subject
    enabled: bool


class SetMealsToFill(_Closed):
    kind: Literal["set_meals_to_fill"]
    lunch: bool
    dinner: bool


class SetColor(_Closed):
    kind: Literal["set_color"]
    color_slot: Annotated[int, Field(ge=1, le=len(COLORS))]


SettingAction = Annotated[
    SetGoals | SetNotificationSubject | SetMealsToFill | SetColor, Field(discriminator="kind")
]


class SettingContent(_Closed):
    """La charge d'un bloc `reglage`. `de`, `a`, `effet` : tels que la base les a rendus, sans retouche."""

    action: SettingAction
    de: dict[str, Any] | None
    a: dict[str, Any]
    effet: dict[str, Any] | None
    summary: list[Segment]
    can_validate: bool


async def summarize(base: Base, person: UUID, demand: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """L'action complète, avec `de`, `a` et `effet`, lue sous la personne ; `None` pour un objectif dont une
    valeur manque, ou reprise hors des bornes d'aujourd'hui."""
    async with base.personne(person) as cursor:
        await cursor.execute(SUMMARIZE, (Jsonb(dict(demand)),))
        row = await cursor.fetchone()
    return None if row is None else row["recap"]


def compose_setting(recap: Mapping[str, Any]) -> SettingContent | str:
    """Le bloc d'un récapitulatif, ou la phrase qui le remplace : une couleur prise, un réglage déjà là."""
    action = _ACTIONS.validate_python(recap["action"])
    refusal = _refusal(action, recap, recomposing=False)
    return refusal if refusal is not None else _content(action, recap, refusal)


def recompose_setting(recap: Mapping[str, Any]) -> SettingContent:
    """La version suivante d'un bloc déjà montré : il reste, et une phrase de refus le rend non validable."""
    action = _ACTIONS.validate_python(recap["action"])
    return _content(action, recap, _refusal(action, recap, recomposing=True))


def _content(action: SettingAction, recap: Mapping[str, Any], refusal: str | None) -> SettingContent:
    return SettingContent(
        action=action,
        de=recap["de"],
        a=recap["a"],
        effet=recap["effet"],
        summary=[Segment(t="txt", v=refusal)] if refusal is not None else _summary(action, recap),
        can_validate=refusal is None,
    )


_ACTIONS: Final = TypeAdapter[SettingAction](SettingAction)
_GOALS: Final = (("Énergie", "energy_kcal", "kcal"), ("Protéines", "protein_g", "g"))
_MEALS: Final[Mapping[tuple[bool, bool], tuple[str, str]]] = {
    (True, True): ("le midi et le soir", "du midi et du soir"),
    (True, False): ("le midi", "du midi"),
    (False, True): ("le soir", "du soir"),
    (False, False): ("aucun", "d'aucun"),
}


def _refusal(action: SettingAction, recap: Mapping[str, Any], *, recomposing: bool) -> str | None:
    if isinstance(action, SetColor) and recap["effet"]["taken"]:
        return COLOR_JUST_TAKEN if recomposing else COLOR_TAKEN
    if recap["de"] == recap["a"]:
        return ALREADY_SET
    return None


def _summary(action: SettingAction, recap: Mapping[str, Any]) -> list[Segment]:
    before, after = recap["de"], recap["a"]
    match action:
        case SetGoals():
            segments: list[Segment] = []
            for label, key, unit in _GOALS:
                old = None if before is None else before[key]
                if old == after[key]:
                    continue
                if segments:
                    segments.append(Segment(t="txt", v=", "))
                    label = label.lower()
                segments.append(Segment(t="gras", v=f"{label} : {_number(after[key])} {unit}"))
                if old is not None:
                    segments.append(Segment(t="txt", v=f" au lieu de {_number(old)}"))
            when = "dès aujourd'hui" if recap["effet"]["first_time"] else "à partir de demain"
            return merge([*segments, Segment(t="txt", v=f", {when}.")])
        case SetNotificationSubject(subject=subject, enabled=enabled):
            state = "allumées" if enabled else "coupées"
            return [
                Segment(t="gras", v=f"Notifications {SUBJECT_NAMES[subject]} : {state}"),
                Segment(t="txt", v="."),
            ]
        case SetMealsToFill(lunch=lunch, dinner=dinner):
            return [
                Segment(t="gras", v=f"Repas à remplir : {_MEALS[lunch, dinner][0]}"),
                Segment(t="txt", v=f" au lieu {_MEALS[before['lunch'], before['dinner']][1]}."),
            ]
        case SetColor(color_slot=slot):
            old_slot = before["color_slot"]
            instead = "" if old_slot is None else f" au lieu de {COLORS[old_slot - 1]}"
            return [
                Segment(t="gras", v=f"Ta couleur : {COLORS[slot - 1]}"),
                Segment(t="txt", v=f"{instead}."),
            ]


def _number(value: int) -> str:
    """Les milliers séparés d'une espace fine insécable : « 2 200 »."""
    return f"{value:,}".replace(",", "\u202f")
