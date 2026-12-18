#!/usr/bin/env python3
"""Relit les lignes et les étapes du catalogue avec la lecture d'aujourd'hui, puis recalcule leurs valeurs.

Usage :
    POPOTE_ADMIN_DSN=... uv run python ops/relit_les_recettes_heritees.py [--ecrit] [--lot N] [--recette ID…]

Les recettes héritées de l'ancienne appli ont été lues par l'ancienne ingestion, qui reliait souvent une ligne
au mauvais aliment (« Pois chiches (cuits) » à « Pois chiche, sec »). Chaque ligne du catalogue que
l'ingestion a écrite est relue comme le fait l'API (`read_line` puis `recognize`) : l'aliment, la confiance et
la source changent si la lecture d'aujourd'hui dit autre chose, et le poids de référence est repesé quand
l'aliment change. La quantité et l'unité écrites restent. Une ligne qu'une personne a confirmée (`state`
écrit, ou un foyer l'a changée) n'est jamais touchée, ni une ligne résolue autrement (`llm`) ni un titre de
section. Les valeurs par part de chaque recette (`public.recipe_nutrition`) sont ensuite recalculées comme la
fiche les calcule : écrites quand elles sont connues, retirées sinon, car des valeurs tirées d'aliments faux
sont pires qu'aucune.

Chaque étape est relue de même (`StepReader`, comme un brouillon) : l'ancienne ingestion classait une étape
sur un mot de son texte (« Versez… dans un plat à gratin » : gratiner, au four, 8 minutes sans toi) ou, faute
de verbe connu, la disait revenir à la poêle ; le plan et la fiche lisent ce classement. Une étape dont la
lecture d'aujourd'hui reconnaît le verbe en prend le verbe, la charge, l'appareil et la durée : la durée
qu'elle lit écrite remplace l'ancienne, une estimation ne remplace pas une durée écrite. Une étape sans toi
garde aussi à part les gestes écrits avant son attente (« coupez…, enfournez 40 min »). Une étape sans verbe
connu qui attend (« au frigo 2 heures ») en prend la charge, sans toi. Une autre étape sans verbe connu reste
telle quelle, sauf la durée qui lui manque : une minute estimée, comme un geste court, car une seule étape
sans minutes tait le temps de toute la recette. Une étape qu'un foyer a changée, ou dont la durée a été dite
par une personne ou lue par un autre lecteur, reste telle quelle. La température suit l'appareil : celle que
l'étape écrit est relue, et celle d'un appareil que la lecture retire part avec lui (« Plaques, 200 °C »).

Une phrase sans geste qu'une ingestion d'avant a gardée comme une étape (« *Consultez nos astuces… », « Bon
appétit ! ») quitte la recette, comme l'ingestion d'aujourd'hui l'écarte : les étapes qui restent sont
renumérotées et ce qui attendait la note attend ce qu'elle attendait. Elle reste tant qu'une session vivante
tient la recette (son plan désigne les étapes par leur rang), ou si la recette n'aurait plus aucune étape.

Avec `--recette` (autant de fois qu'il le faut), seules les recettes du catalogue nommées sont relues :
`npm run ingest` relit ainsi celles qu'il vient d'écrire, pour que liste et fiche disent les mêmes valeurs.

Sans `--ecrit`, rien n'est écrit : la commande lit tout et dit ce qu'elle changerait. Avec `--ecrit`, chaque
lot de `--lot` recettes (50 par défaut) a sa transaction : il verrouille ses recettes, suspend la garde de la
classe B (`class_b_guard`, qui refuse une ligne du catalogue à confiance élevée hors de l'API interne) le
temps de la transaction seulement, comme `private.repare_les_recettes_heritees` (0660), et n'écrit que ce qui
change. Un lot en échec (verrou, délai) n'empêche pas les autres ; relancer la commande refait ce qui manque,
et ne change plus rien une fois tout relu.
La chaîne de connexion ne se lit que dans l'environnement et n'est jamais affichée : seul son hôte l'est, pour
savoir quelle base on touche. Le bilan ne porte que des nombres.
Codes de sortie : 0 relecture faite (ou à blanc) ; 1 un lot au moins en échec, ou une recette nommée absente
du catalogue de cette base ; 2 erreur d'utilisation ou de connexion.
"""

import argparse
import os
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from decimal import Decimal
from typing import Any, Final, LiteralString
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from popote_api.api.recipe_readings import ALIASES, DURATIONS, NON_ACTIONS, duration_row
from popote_api.api.recipes import serving_values, weight_of
from popote_api.domain.recipes import nutrition
from popote_api.domain.recipes.durations import StepNature, TimeOrigin, load_type_of
from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood, recognize
from popote_api.domain.recipes.ingredient_line import LineShape, heaviest_kilograms, read_line
from popote_api.domain.recipes.quantity import Food, HouseholdWeights, IngredientLine, weigh
from popote_api.domain.recipes.step_reading import ReadStep, StepReader
from popote_api.schemas.recipe_drafts import STEP_MINUTES_MAX

VARIABLE: Final = "POPOTE_ADMIN_DSN"
CONNECT_TIMEOUT_S: Final = 10
DEFAULT_BATCH: Final = 50
# Les sources qu'écrit l'ingestion ; `llm` vient d'un autre lecteur, que celui-ci ne remplace pas.
REREAD_SOURCES: Final = frozenset({None, "reference", "aucune"})
# `confirmee` est dite par une personne, `llm` vient d'un autre lecteur.
REREAD_STEP_SOURCES: Final = frozenset({None, "defaut", "declaree"})
# Ce que dure un geste court du référentiel (ajouter, mettre, verser) : celle d'un geste qu'il ne connaît pas.
UNKNOWN_GESTURE_MINUTES: Final = Decimal(1)

FOODS: Final[LiteralString] = """
select f.id, f.name, f.state, f.ciqual_subgroup, f.nutrients, d.grams_per_ml,
       (select w.grams from public.unit_weight w
         where w.food_id = f.id order by w.confidence desc, w.id limit 1) as reference_piece_grams
  from public.food f
  left join public.density d on d.food_id = f.id
"""
MEASURES: Final[LiteralString] = "select unit_label, ciqual_subgroup, grams from public.unit_conversion"
NAMED_IN_CATALOGUE: Final[LiteralString] = """
select count(*) as found from public.recipe r where r.id = any(%s) and r.owner_household_id is null
"""
CATALOGUE: Final[LiteralString] = """
select r.id from public.recipe r
 where r.owner_household_id is null and r.id > %s
 order by r.id
 limit %s
"""
RECIPES: Final[LiteralString] = """
select r.id, r.yield_servings from public.recipe r
 where r.id = any(%s) and r.owner_household_id is null
 order by r.id
"""
LOCKED_RECIPES: Final[LiteralString] = RECIPES + " for update"
LINES: Final[LiteralString] = """
select i.id, i.recipe_id, i.raw_text, i.qty, i.unit, i.food_id, i.confidence, i.grams_reference, i.state,
       i.resolution_source, i.edited_by_household_id
  from public.recipe_ingredient i
 where i.recipe_id = any(%s)
 order by i.recipe_id, i.ordinal
"""
STEPS: Final[LiteralString] = """
select s.id, s.recipe_id, s.text, s.verb, s.load_type, s.appliance_type, s.duration_min, s.duration_source,
       s.hands_min, s.temperature_c, s.temperature_source, s.edited_by_household_id
  from public.recipe_step s
 where s.recipe_id = any(%s)
 order by s.recipe_id, s.ordinal
"""
STORED_NUTRITION: Final[LiteralString] = """
select recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, kcal_margin, protein_g_margin, coverage
  from public.recipe_nutrition
 where recipe_id = any(%s)
"""
SUSPEND_GUARD: Final[tuple[LiteralString, ...]] = (
    "alter table public.recipe disable trigger class_b_guard",
    "alter table public.recipe_ingredient disable trigger class_b_guard",
    "alter table public.recipe_step disable trigger class_b_guard",
)
RESTORE_GUARD: Final[tuple[LiteralString, ...]] = (
    "alter table public.recipe enable trigger class_b_guard",
    "alter table public.recipe_ingredient enable trigger class_b_guard",
    "alter table public.recipe_step enable trigger class_b_guard",
)
UPDATE_LINE: Final[LiteralString] = """
update public.recipe_ingredient
   set food_id = %(food_id)s, confidence = %(confidence)s, resolution_source = %(source)s,
       grams_reference = %(grams)s
 where id = %(id)s
"""
UPDATE_STEP: Final[LiteralString] = """
update public.recipe_step
   set verb = %(verb)s, load_type = %(load_type)s, appliance_type = %(appliance_type)s,
       duration_min = %(duration_min)s, duration_source = %(duration_source)s, hands_min = %(hands_min)s,
       temperature_c = %(temperature_c)s, temperature_source = %(temperature_source)s
 where id = %(id)s
"""
# Les recettes qu'une session vivante tient : son plan désigne chaque étape par son rang.
HELD: Final[LiteralString] = """
select distinct c.recipe_id
  from public.cook_session_recipe c
  join public.cook_session s on s.id = c.session_id
 where c.recipe_id = any(%s) and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
"""
# Ce qui attendait la note attend désormais ce qu'elle attendait.
BRIDGE_DROPPED_STEP: Final[LiteralString] = """
insert into public.recipe_step_dependency (before_id, after_id)
select into_note.before_id, out_of_note.after_id
  from public.recipe_step_dependency into_note
  join public.recipe_step_dependency out_of_note on out_of_note.before_id = into_note.after_id
 where into_note.after_id = %s
on conflict do nothing
"""
DROP_STEP: Final[LiteralString] = "delete from public.recipe_step where id = %s"
# `(recipe_id, ordinal)` est unique et non différable : les rangs passent d'abord en négatif (comme 0502).
RENUMBER_STEPS: Final[tuple[LiteralString, ...]] = (
    """
update public.recipe_step s
   set ordinal = -ranked.rank
  from (select id, row_number() over (order by ordinal) as rank
          from public.recipe_step
         where recipe_id = %(recipe)s) ranked
 where s.id = ranked.id
""",
    "update public.recipe_step set ordinal = -ordinal where recipe_id = %(recipe)s",
)
WRITE_NUTRITION: Final[LiteralString] = """
insert into public.recipe_nutrition
  (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, kcal_margin, protein_g_margin, coverage)
values (%(recipe_id)s, %(grams)s, %(kcal)s, %(protein_g)s, %(fiber_g)s, %(carb_g)s, %(fat_g)s,
        %(kcal_margin)s, %(protein_g_margin)s, %(coverage)s)
on conflict (recipe_id) do update
   set grams = excluded.grams, kcal = excluded.kcal, protein_g = excluded.protein_g,
       fiber_g = excluded.fiber_g, carb_g = excluded.carb_g, fat_g = excluded.fat_g,
       kcal_margin = excluded.kcal_margin, protein_g_margin = excluded.protein_g_margin,
       coverage = excluded.coverage, computed_at = now()
"""
REMOVE_NUTRITION: Final[LiteralString] = "delete from public.recipe_nutrition where recipe_id = %s"


@dataclass(frozen=True)
class Reading:
    """Ce que la ligne porterait, lue aujourd'hui."""

    food_id: UUID | None
    confidence: Decimal
    source: str
    grams: Decimal | None


@dataclass(frozen=True)
class StepReading:
    """Ce que l'étape porterait, lue aujourd'hui ; les noms sont ceux des colonnes."""

    verb: str | None
    load_type: str | None
    appliance_type: str | None
    duration_min: Decimal | None
    duration_source: str | None
    hands_min: Decimal | None
    temperature_c: int | None
    temperature_source: str | None


STEP_COLUMNS: Final = tuple(field.name for field in fields(StepReading))


@dataclass(frozen=True)
class RecipePlan:
    recipe_id: UUID
    kept_lines: int  # celles qui ne se relisent pas
    changed_lines: Mapping[UUID, Reading]
    changed_foods: int
    kept_steps: int  # celles qui ne se relisent pas
    changed_steps: Mapping[UUID, StepReading]
    dropped_steps: tuple[UUID, ...]  # les notes gardées comme des étapes, qui s'en vont
    held_steps: int  # les notes qui restent, une session tenant la recette
    nutrition: nutrition.StoredValues | None
    nutrition_changes: bool


class References:
    """Les aliments, leur index de reconnaissance, les mesures et la lecture des étapes du référentiel, lus
    une fois."""

    def __init__(
        self, foods: Iterable[Mapping[str, Any]], measures: Iterable[Mapping[str, Any]], steps: StepReader
    ) -> None:
        rows = list(foods)
        self.index = FoodIndex(IndexedFood(row["id"], row["name"], row["state"]) for row in rows)
        self.rows = {row["id"]: row for row in rows}
        self.measures = {(row["unit_label"], row["ciqual_subgroup"]): row["grams"] for row in measures}
        self.steps = steps

    def reading(self, line: Mapping[str, Any]) -> Reading | None:
        """La ligne relue ; `None` si elle ne se relit pas : confirmée, d'une autre source, ou une section."""
        if (
            line["state"] is not None
            or line["edited_by_household_id"] is not None
            or line["resolution_source"] not in REREAD_SOURCES
        ):
            return None
        parsed = read_line(line["raw_text"])
        if parsed.shape is LineShape.SECTION:
            return None
        recognition = recognize(parsed.name, self.index, parsed.forms) if parsed.name else None
        if recognition is None:
            return Reading(food_id=None, confidence=Decimal(0), source="aucune", grams=None)
        food_id = recognition.food_id
        grams = (
            line["grams_reference"]
            if food_id == line["food_id"]
            else self._grams(line["qty"], line["unit"], food_id, recognition.confidence)
        )
        return Reading(food_id=food_id, confidence=recognition.confidence, source="reference", grams=grams)

    def step_reading(self, step: Mapping[str, Any], read: ReadStep) -> StepReading | None:
        """L'étape relue (`read`, sa lecture dans la recette) ; `None` si elle se garde : changée par un
        foyer, durée dite par une personne ou lue par un autre lecteur, ou verbe que la lecture d'aujourd'hui
        ne connaît pas et qui a déjà sa durée."""
        if step["edited_by_household_id"] is not None or step["duration_source"] not in REREAD_STEP_SOURCES:
            return None
        # Sans verbe connu, la lecture ne dit qu'une attente (« au frigo 2 heures ») ; le reste se garde.
        if read.verb is None and read.nature is not StepNature.ALONE:
            return self._unknown_gesture(step)
        minutes, source = step["duration_min"], step["duration_source"]
        # Un geste de quelques secondes compte une minute, comme au brouillon : il n'en garde pas moins sa
        # durée relue (« au bout de ces 3 heures, découvrez » ne dure pas trois heures).
        read_minutes = max(read.minutes, Decimal(1)) if read.minutes else None
        timed = read_minutes is not None and read_minutes <= STEP_MINUTES_MAX
        written = read.time_origin is TimeOrigin.WRITTEN
        # Une durée écrite relue l'emporte sur l'ancienne (« au bout des 25 minutes… mixez 40 secondes ») ;
        # une estimation ne remplace pas une durée écrite, sauf celle que le texte date sans que l'étape la
        # dure (« au bout de 2h gratter ») : l'ancienne lecture l'avait prise pour la durée.
        misread = source == "declaree" and self.steps.writes_a_duration(step["text"])
        if timed and (written or source != "declaree" or misread):
            minutes = read_minutes
            source = "declaree" if written else "defaut"
        temperature, temperature_source = _temperature(
            step, read, self.steps.writes_a_temperature(step["text"])
        )
        return StepReading(
            verb=read.verb,
            load_type=load_type_of(read.nature),
            appliance_type=read.appliance,
            duration_min=minutes,
            duration_source=source,
            hands_min=read.hands_minutes
            if read.hands_minutes is not None and read.hands_minutes <= STEP_MINUTES_MAX
            else None,
            temperature_c=temperature,
            temperature_source=temperature_source,
        )

    def _unknown_gesture(self, step: Mapping[str, Any]) -> StepReading | None:
        """Un geste que le référentiel ne connaît pas (« Faire des dessins avec la fourchette »), sans durée,
        en prend une estimée : une seule étape sans minutes tait le temps de la fiche et de la carte, et le
        catalogue n'a personne à qui la demander. Le reste de l'étape se garde."""
        if step["duration_min"] is not None or self.steps.says_no_gesture(step["text"]):
            return None
        return StepReading(
            verb=step["verb"],
            load_type=step["load_type"],
            appliance_type=step["appliance_type"],
            duration_min=UNKNOWN_GESTURE_MINUTES,
            duration_source="defaut",
            hands_min=step["hands_min"],
            temperature_c=step["temperature_c"],
            temperature_source=step["temperature_source"],
        )

    def _is_note(self, step: Mapping[str, Any]) -> bool:
        """Une phrase sans geste (« *Consultez nos astuces », « Bon appétit ! ») qu'une ingestion d'avant a
        gardée comme une étape, et que personne n'a changée ni dite."""
        return (
            step["edited_by_household_id"] is None
            and step["duration_source"] in REREAD_STEP_SOURCES
            and self.steps.says_no_gesture(step["text"])
        )

    def _grams(
        self, quantity: Decimal | None, unit: str | None, food_id: UUID, confidence: Decimal
    ) -> Decimal | None:
        if quantity is not None and quantity <= 0:
            return None
        row = self.rows[food_id]
        food = Food(
            id=food_id,
            subgroup=row["ciqual_subgroup"],
            grams_per_ml=row["grams_per_ml"],
            reference_piece_grams=row["reference_piece_grams"],
        )
        return weigh(
            IngredientLine(quantity, unit, food, confidence), self.measures, HouseholdWeights()
        ).grams

    def plan(
        self,
        recipe_id: UUID,
        servings: int | None,
        lines: Sequence[Mapping[str, Any]],
        steps: Sequence[Mapping[str, Any]],
        stored_nutrition: nutrition.StoredValues | None,
        held: bool = False,
    ) -> RecipePlan:
        """Ce que la relecture changerait dans la recette ; `held`, une session vivante la tient : ses étapes
        gardent leur rang."""
        kept = changed_foods = 0
        changed: dict[UUID, Reading] = {}
        after: list[Mapping[str, Any]] = []
        for line in lines:
            reading = self.reading(line)
            if reading is None:
                kept += 1
            elif not _same(line, reading):
                changed[line["id"]] = reading
                changed_foods += reading.food_id != line["food_id"]
                line = dict(line) | {
                    "food_id": reading.food_id,
                    "confidence": reading.confidence,
                    "grams_reference": reading.grams,
                }
            after.append(line)
        notes = [step["id"] for step in steps if self._is_note(step)]
        # Une recette sans aucune étape ne se lirait plus : ses notes restent.
        if len(notes) == len(steps):
            notes = []
        dropped = () if held else tuple(notes)
        kept_steps = 0
        changed_steps: dict[UUID, StepReading] = {}
        # Les étapes arrivent dans l'ordre de la recette : chacune se lit après celles qui la précèdent.
        remaining = [step for step in steps if step["id"] not in dropped]
        readings = self.steps.read_in_order(
            [step["text"] for step in remaining],
            servings,
            kilograms=heaviest_kilograms(line["raw_text"] for line in lines),
        )
        for step, read in zip(remaining, readings, strict=True):
            step_reading = self.step_reading(step, read)
            if step_reading is None:
                kept_steps += 1
            elif asdict(step_reading) != {column: step[column] for column in STEP_COLUMNS}:
                changed_steps[step["id"]] = step_reading
        values = self._values(servings, after)
        return RecipePlan(
            recipe_id,
            kept,
            changed,
            changed_foods,
            kept_steps,
            changed_steps,
            dropped,
            len(notes) if held else 0,
            values,
            stored_nutrition != values,
        )

    def _values(
        self, servings: int | None, lines: Sequence[Mapping[str, Any]]
    ) -> nutrition.StoredValues | None:
        """Les valeurs par part, calculées comme la fiche (`api/recipes.py`)."""
        if servings is None:
            return None
        rows = []
        for line in lines:
            food = None if line["food_id"] is None else self.rows.get(line["food_id"])
            rows.append(
                dict(line)
                | {
                    "ciqual_subgroup": None if food is None else food["ciqual_subgroup"],
                    "nutrients": None if food is None else food["nutrients"],
                }
            )
        return nutrition.stored(serving_values([weight_of(row) for row in rows], rows, servings))


def _temperature(
    step: Mapping[str, Any], read: ReadStep, writes_a_temperature: bool
) -> tuple[int | None, str | None]:
    """La température relue : celle que l'étape écrit ; sinon la sienne, si la lecture lui laisse son appareil
    ou qu'un autre lecteur l'a dite. Celle d'un autre appareil part avec lui (« Plaques, 200 °C »), comme la
    température lue dans le texte qu'une lecture d'avant a laissée à l'étape et que celle d'aujourd'hui donne
    à un autre appareil (« Préchauffez le four à 200 °C. Dans une casserole… »)."""
    stored = step["temperature_c"], step["temperature_source"]
    if step["temperature_source"] not in REREAD_STEP_SOURCES:
        return stored
    if read.temperature_c is not None:
        return read.temperature_c, "declaree"
    if step["temperature_source"] == "declaree" and writes_a_temperature:
        return None, None
    return stored if read.appliance == step["appliance_type"] else (None, None)


def _same(line: Mapping[str, Any], reading: Reading) -> bool:
    stored = (line["food_id"], line["confidence"], line["resolution_source"], line["grams_reference"])
    return stored == (reading.food_id, reading.confidence, reading.source, reading.grams)


def read_arguments(argv: Sequence[str]) -> argparse.Namespace | None:
    parser = argparse.ArgumentParser(
        prog="relit_les_recettes_heritees.py",
        description="Relit les lignes et les étapes du catalogue avec la lecture d'aujourd'hui.",
    )
    parser.add_argument("--ecrit", action="store_true", help="écrit les changements (sans : à blanc)")
    parser.add_argument("--lot", type=int, default=DEFAULT_BATCH, help="recettes par transaction (50)")
    parser.add_argument(
        "--recette", action="append", type=UUID, dest="recettes", help="relit cette recette seule (répétable)"
    )
    try:
        arguments = parser.parse_args(argv)
    except SystemExit:
        return None
    return arguments if arguments.lot >= 1 else None


def reread(
    connection: psycopg.Connection[dict[str, Any]],
    batch: int,
    write: bool,
    recipes: Sequence[UUID] | None = None,
) -> Counter[str]:
    """Relit tout le catalogue, ou ses seules recettes `recipes`, lot par lot ; rend le bilan."""
    references = load_references(connection)
    report: Counter[str] = Counter()
    if recipes is not None:
        named = sorted(set(recipes))
        found = connection.execute(NAMED_IN_CATALOGUE, (named,)).fetchone()
        report["missing"] = len(named) - (found["found"] if found else 0)
        for start in range(0, len(named), batch):
            report += reread_batch(connection, references, named[start : start + batch], write)
        return report
    after = UUID(int=0)
    while ids := [row["id"] for row in connection.execute(CATALOGUE, (after, batch)).fetchall()]:
        after = ids[-1]
        report += reread_batch(connection, references, ids, write)
    return report


def load_references(connection: psycopg.Connection[dict[str, Any]]) -> References:
    steps = StepReader(
        [duration_row(row) for row in connection.execute(DURATIONS).fetchall()],
        {row["depuis"]: row["vers"] for row in connection.execute(ALIASES).fetchall()},
        [row["pattern"] for row in connection.execute(NON_ACTIONS).fetchall()],
    )
    return References(connection.execute(FOODS).fetchall(), connection.execute(MEASURES).fetchall(), steps)


def reread_batch(
    connection: psycopg.Connection[dict[str, Any]],
    references: References,
    ids: list[UUID],
    write: bool,
) -> Counter[str]:
    """Relit les recettes du catalogue `ids` dans une transaction ; un verrou ou un délai dépassé l'annule."""
    try:
        with connection.transaction():
            if write:
                connection.execute("set local lock_timeout = '3s'")
                connection.execute("set local statement_timeout = '30s'")
            return _batch(connection, references, ids, write)
    except (
        psycopg.errors.QueryCanceled,
        psycopg.errors.LockNotAvailable,
        psycopg.errors.DeadlockDetected,
    ):
        return Counter({"failed_batches": 1})


def _batch(
    connection: psycopg.Connection[dict[str, Any]],
    references: References,
    ids: list[UUID],
    write: bool,
) -> Counter[str]:
    report: Counter[str] = Counter()
    recipes = connection.execute(LOCKED_RECIPES if write else RECIPES, (ids,)).fetchall()
    present = [recipe["id"] for recipe in recipes]
    if write:
        for statement in SUSPEND_GUARD:
            connection.execute(statement)
    lines: dict[UUID, list[dict[str, Any]]] = {recipe_id: [] for recipe_id in present}
    for line in connection.execute(LINES, (present,)).fetchall():
        lines[line["recipe_id"]].append(line)
    steps: dict[UUID, list[dict[str, Any]]] = {recipe_id: [] for recipe_id in present}
    for step in connection.execute(STEPS, (present,)).fetchall():
        steps[step["recipe_id"]].append(step)
    stored = {
        row.pop("recipe_id"): nutrition.StoredValues(**row)
        for row in connection.execute(STORED_NUTRITION, (present,)).fetchall()
    }
    held = {row["recipe_id"] for row in connection.execute(HELD, (present,)).fetchall()}
    for recipe in recipes:
        plan = references.plan(
            recipe["id"],
            recipe["yield_servings"],
            lines[recipe["id"]],
            steps[recipe["id"]],
            stored.get(recipe["id"]),
            held=recipe["id"] in held,
        )
        report += _counted(len(lines[recipe["id"]]), len(steps[recipe["id"]]), plan)
        if write:
            _apply(connection, plan)
    if write:
        for statement in RESTORE_GUARD:
            connection.execute(statement)
    return report


def _counted(lines: int, steps: int, plan: RecipePlan) -> Counter[str]:
    return Counter(
        {
            "recipes": 1,
            "lines": lines,
            "kept": plan.kept_lines,
            "foods_changed": plan.changed_foods,
            "other_changes": len(plan.changed_lines) - plan.changed_foods,
            "steps": steps,
            "steps_kept": plan.kept_steps,
            "steps_changed": len(plan.changed_steps),
            "steps_dropped": len(plan.dropped_steps),
            "steps_held": plan.held_steps,
            "recipes_changed": int(bool(plan.changed_lines or plan.changed_steps or plan.dropped_steps)),
            "nutrition_written": int(plan.nutrition_changes and plan.nutrition is not None),
            "nutrition_removed": int(plan.nutrition_changes and plan.nutrition is None),
        }
    )


def _apply(connection: psycopg.Connection[dict[str, Any]], plan: RecipePlan) -> None:
    for line_id, reading in plan.changed_lines.items():
        connection.execute(
            UPDATE_LINE,
            {
                "id": line_id,
                "food_id": reading.food_id,
                "confidence": reading.confidence,
                "source": reading.source,
                "grams": reading.grams,
            },
        )
    for step_id in plan.dropped_steps:
        connection.execute(BRIDGE_DROPPED_STEP, (step_id,))
        connection.execute(DROP_STEP, (step_id,))
    if plan.dropped_steps:
        for statement in RENUMBER_STEPS:
            connection.execute(statement, {"recipe": plan.recipe_id})
    for step_id, step_reading in plan.changed_steps.items():
        connection.execute(UPDATE_STEP, {"id": step_id, **asdict(step_reading)})
    if not plan.nutrition_changes:
        return
    if plan.nutrition is None:
        connection.execute(REMOVE_NUTRITION, (plan.recipe_id,))
    else:
        connection.execute(WRITE_NUTRITION, {"recipe_id": plan.recipe_id, **asdict(plan.nutrition)})


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    arguments = read_arguments(argv)
    dsn = environ.get(VARIABLE, "")
    if arguments is None or not dsn:
        print(
            f"Usage : {VARIABLE}=... relit_les_recettes_heritees.py [--ecrit] [--lot N] [--recette ID…]",
            file=sys.stderr,
        )
        return 2
    try:
        host = conninfo_to_dict(dsn).get("host") or "locale"
        print(f"Base : {host}.")
        with psycopg.connect(
            dsn,
            connect_timeout=CONNECT_TIMEOUT_S,
            autocommit=True,
            prepare_threshold=None,
            row_factory=dict_row,
        ) as connection:
            report = reread(connection, arguments.lot, arguments.ecrit, arguments.recettes)
    except psycopg.Error as error:
        # Le message de psycopg peut citer l'hôte ou l'utilisateur de la chaîne : seule sa classe est dite.
        print(f"Échec de la relecture ({type(error).__name__}).", file=sys.stderr)
        return 2
    print("Écrit." if arguments.ecrit else "À blanc : rien n'est écrit.")
    print(
        f"Recettes lues : {report['recipes']} ; changées : {report['recipes_changed']} ;"
        f" lots en échec : {report['failed_batches']}."
    )
    if arguments.recettes is not None:
        print(f"Recettes nommées absentes du catalogue : {report['missing']}.")
    print(
        f"Lignes lues : {report['lines']} ; gardées telles quelles (confirmées, autre source, sections) :"
        f" {report['kept']} ; aliment changé : {report['foods_changed']} ;"
        f" confiance ou poids seuls changés : {report['other_changes']}."
    )
    print(
        f"Étapes lues : {report['steps']} ; gardées telles quelles (verbe inconnu, changées ou dites) :"
        f" {report['steps_kept']} ; relues autrement : {report['steps_changed']} ;"
        f" notes retirées : {report['steps_dropped']} ; notes gardées, une session tenant la recette :"
        f" {report['steps_held']}."
    )
    print(
        f"Valeurs par part écrites : {report['nutrition_written']} ;"
        f" retirées (inconnues désormais) : {report['nutrition_removed']}."
    )
    return 1 if report["failed_batches"] or report["missing"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
