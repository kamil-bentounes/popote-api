#!/usr/bin/env python3
"""Relit les lignes du catalogue avec la reconnaissance d'aujourd'hui, puis recalcule leurs valeurs.

Usage :
    POPOTE_ADMIN_DSN=... uv run python ops/relit_les_recettes_heritees.py [--ecrit] [--lot N]

Les recettes héritées de l'ancienne appli ont été lues par l'ancienne ingestion, qui reliait souvent une ligne
au mauvais aliment (« Pois chiches (cuits) » à « Pois chiche, sec »). Chaque ligne du catalogue que
l'ingestion a écrite est relue comme le fait l'API (`read_line` puis `recognize`) : l'aliment, la confiance et
la source changent si la lecture d'aujourd'hui dit autre chose, et le poids de référence est repesé quand
l'aliment change. La quantité et l'unité écrites restent. Une ligne qu'une personne a confirmée (`state`
écrit, ou un foyer l'a changée) n'est jamais touchée, ni une ligne résolue autrement (`llm`) ni un titre de
section. Les valeurs par part de chaque recette (`public.recipe_nutrition`) sont ensuite recalculées comme la
fiche les calcule : écrites quand elles sont connues, retirées sinon, car des valeurs tirées d'aliments faux
sont pires qu'aucune.

Sans `--ecrit`, rien n'est écrit : la commande lit tout et dit ce qu'elle changerait. Avec `--ecrit`, chaque
lot de `--lot` recettes (50 par défaut) a sa transaction : il verrouille ses recettes, suspend la garde de la
classe B (`class_b_guard`, qui refuse une ligne du catalogue à confiance élevée hors de l'API interne) le
temps de la transaction seulement, comme `private.repare_les_recettes_heritees` (0660), et n'écrit que ce qui
change. Un lot en échec (verrou, délai) n'empêche pas les autres ; relancer la commande refait ce qui manque,
et ne change plus rien une fois tout relu.
La chaîne de connexion ne se lit que dans l'environnement et n'est jamais affichée : seul son hôte l'est, pour
savoir quelle base on touche. Le bilan ne porte que des nombres.
Codes de sortie : 0 relecture faite (ou à blanc) ; 1 un lot au moins en échec ; 2 erreur d'utilisation ou de
connexion.
"""

import argparse
import os
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, LiteralString
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from popote_api.api.recipes import weight_of
from popote_api.domain.recipes import nutrition
from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood, recognize
from popote_api.domain.recipes.ingredient_line import LineShape, read_line
from popote_api.domain.recipes.quantity import Food, HouseholdWeights, IngredientLine, weigh

VARIABLE: Final = "POPOTE_ADMIN_DSN"
CONNECT_TIMEOUT_S: Final = 10
DEFAULT_BATCH: Final = 50
# Les sources qu'écrit l'ingestion ; `llm` vient d'un autre lecteur, que celui-ci ne remplace pas.
REREAD_SOURCES: Final = frozenset({None, "reference", "aucune"})

FOODS: Final[LiteralString] = """
select f.id, f.name, f.state, f.ciqual_subgroup, f.nutrients, d.grams_per_ml,
       (select w.grams from public.unit_weight w
         where w.food_id = f.id order by w.confidence desc, w.id limit 1) as reference_piece_grams
  from public.food f
  left join public.density d on d.food_id = f.id
"""
MEASURES: Final[LiteralString] = "select unit_label, ciqual_subgroup, grams from public.unit_conversion"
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
STORED_NUTRITION: Final[LiteralString] = """
select recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, kcal_margin, protein_g_margin, coverage
  from public.recipe_nutrition
 where recipe_id = any(%s)
"""
SUSPEND_GUARD: Final[tuple[LiteralString, ...]] = (
    "alter table public.recipe disable trigger class_b_guard",
    "alter table public.recipe_ingredient disable trigger class_b_guard",
)
RESTORE_GUARD: Final[tuple[LiteralString, ...]] = (
    "alter table public.recipe enable trigger class_b_guard",
    "alter table public.recipe_ingredient enable trigger class_b_guard",
)
UPDATE_LINE: Final[LiteralString] = """
update public.recipe_ingredient
   set food_id = %(food_id)s, confidence = %(confidence)s, resolution_source = %(source)s,
       grams_reference = %(grams)s
 where id = %(id)s
"""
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
NUTRITION_COLUMNS: Final = (
    "grams",
    "kcal",
    "protein_g",
    "fiber_g",
    "carb_g",
    "fat_g",
    "kcal_margin",
    "protein_g_margin",
    "coverage",
)


@dataclass(frozen=True)
class Reading:
    """Ce que la ligne porterait, lue aujourd'hui."""

    food_id: UUID | None
    confidence: Decimal
    source: str
    grams: Decimal | None


@dataclass(frozen=True)
class RecipePlan:
    recipe_id: UUID
    kept_lines: int  # celles qui ne se relisent pas
    changed_lines: Mapping[UUID, Reading]
    changed_foods: int
    nutrition: Mapping[str, float] | None
    nutrition_changes: bool


class References:
    """Les aliments, leur index de reconnaissance et les mesures du référentiel, lus une fois."""

    def __init__(self, foods: Iterable[Mapping[str, Any]], measures: Iterable[Mapping[str, Any]]) -> None:
        rows = list(foods)
        self.index = FoodIndex(IndexedFood(row["id"], row["name"], row["state"]) for row in rows)
        self.rows = {row["id"]: row for row in rows}
        self.measures = {(row["unit_label"], row["ciqual_subgroup"]): row["grams"] for row in measures}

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
        stored_nutrition: Mapping[str, Any] | None,
    ) -> RecipePlan:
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
        values = self._values(servings, after)
        return RecipePlan(
            recipe_id, kept, changed, changed_foods, values, not _same_values(stored_nutrition, values)
        )

    def _values(self, servings: int | None, lines: Sequence[Mapping[str, Any]]) -> dict[str, float] | None:
        """Les valeurs par part, calculées comme la fiche (`api/recipes.py`)."""
        if servings is None:
            return None
        weighed = []
        for line in lines:
            food = None if line["food_id"] is None else self.rows.get(line["food_id"])
            row = dict(line) | {"ciqual_subgroup": None if food is None else food["ciqual_subgroup"]}
            nutrients = (
                None if food is None or food["nutrients"] is None else nutrition.per_100g(food["nutrients"])
            )
            weighed.append((weight_of(row), nutrients))
        return nutrition.stored_values(nutrition.values_per_serving(weighed, servings))


def _same(line: Mapping[str, Any], reading: Reading) -> bool:
    stored = (line["food_id"], line["confidence"], line["resolution_source"], line["grams_reference"])
    return stored == (reading.food_id, reading.confidence, reading.source, reading.grams)


def _same_values(stored: Mapping[str, Any] | None, computed: Mapping[str, float] | None) -> bool:
    if stored is None or computed is None:
        return stored is None and computed is None
    return all(Decimal(str(stored[column])) == Decimal(str(computed[column])) for column in NUTRITION_COLUMNS)


def read_arguments(argv: Sequence[str]) -> argparse.Namespace | None:
    parser = argparse.ArgumentParser(
        prog="relit_les_recettes_heritees.py",
        description="Relit les lignes du catalogue avec la reconnaissance d'aujourd'hui.",
    )
    parser.add_argument("--ecrit", action="store_true", help="écrit les changements (sans : à blanc)")
    parser.add_argument("--lot", type=int, default=DEFAULT_BATCH, help="recettes par transaction (50)")
    try:
        arguments = parser.parse_args(argv)
    except SystemExit:
        return None
    return arguments if arguments.lot >= 1 else None


def reread(connection: psycopg.Connection[dict[str, Any]], batch: int, write: bool) -> Counter[str]:
    """Relit tout le catalogue, lot par lot ; rend le bilan."""
    references = load_references(connection)
    report: Counter[str] = Counter()
    after = UUID(int=0)
    while ids := [row["id"] for row in connection.execute(CATALOGUE, (after, batch)).fetchall()]:
        after = ids[-1]
        report += reread_batch(connection, references, ids, write)
    return report


def load_references(connection: psycopg.Connection[dict[str, Any]]) -> References:
    return References(connection.execute(FOODS).fetchall(), connection.execute(MEASURES).fetchall())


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
    stored = {row["recipe_id"]: row for row in connection.execute(STORED_NUTRITION, (present,)).fetchall()}
    for recipe in recipes:
        plan = references.plan(
            recipe["id"], recipe["yield_servings"], lines[recipe["id"]], stored.get(recipe["id"])
        )
        report += _counted(len(lines[recipe["id"]]), plan)
        if write:
            _apply(connection, plan)
    if write:
        for statement in RESTORE_GUARD:
            connection.execute(statement)
    return report


def _counted(lines: int, plan: RecipePlan) -> Counter[str]:
    return Counter(
        {
            "recipes": 1,
            "lines": lines,
            "kept": plan.kept_lines,
            "foods_changed": plan.changed_foods,
            "other_changes": len(plan.changed_lines) - plan.changed_foods,
            "recipes_changed": int(bool(plan.changed_lines)),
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
    if not plan.nutrition_changes:
        return
    if plan.nutrition is None:
        connection.execute(REMOVE_NUTRITION, (plan.recipe_id,))
    else:
        connection.execute(WRITE_NUTRITION, {"recipe_id": plan.recipe_id, **plan.nutrition})


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    arguments = read_arguments(argv)
    dsn = environ.get(VARIABLE, "")
    if arguments is None or not dsn:
        print(f"Usage : {VARIABLE}=... relit_les_recettes_heritees.py [--ecrit] [--lot N]", file=sys.stderr)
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
            report = reread(connection, arguments.lot, arguments.ecrit)
    except psycopg.Error as error:
        # Le message de psycopg peut citer l'hôte ou l'utilisateur de la chaîne : seule sa classe est dite.
        print(f"Échec de la relecture ({type(error).__name__}).", file=sys.stderr)
        return 2
    print("Écrit." if arguments.ecrit else "À blanc : rien n'est écrit.")
    print(
        f"Recettes lues : {report['recipes']} ; changées : {report['recipes_changed']} ;"
        f" lots en échec : {report['failed_batches']}."
    )
    print(
        f"Lignes lues : {report['lines']} ; gardées telles quelles (confirmées, autre source, sections) :"
        f" {report['kept']} ; aliment changé : {report['foods_changed']} ;"
        f" confiance ou poids seuls changés : {report['other_changes']}."
    )
    print(
        f"Valeurs par part écrites : {report['nutrition_written']} ;"
        f" retirées (inconnues désormais) : {report['nutrition_removed']}."
    )
    return 1 if report["failed_batches"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
