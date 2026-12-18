"""ops/relit_les_recettes_heritees.py sur une vraie base : une recette héritée du catalogue, ses lignes et ses
étapes relues.

Le test ne relit que ses propres recettes (`reread_batch`) : relire tout le catalogue en écriture toucherait
celles des tests qui tournent en même temps. Seule la passe à blanc, qui n'écrit rien, parcourt tout.
"""

import sys
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))
import relit_les_recettes_heritees as script

pytestmark = [
    pytest.mark.integration,
    # Les aliments de test d'un voisin entraient dans les références et prenaient la ligne à relier.
    pytest.mark.serie("lit tout le catalogue des aliments et coupe les gardes des recettes"),
]

Connection = psycopg.Connection[dict[str, Any]]
WRONG = "100 g Pois chiches (cuits)"
LINE = """
select i.food_id, i.confidence, i.resolution_source, i.grams_reference, f.name, f.state as food_state
  from public.recipe_ingredient i left join public.food f on f.id = i.food_id
 where i.id = %s
"""
STEP = """
select verb, load_type, appliance_type, duration_min, duration_source, temperature_c, gesture_min, hands_min
  from public.recipe_step
 where id = %s
"""


@dataclass(frozen=True)
class Legacy:
    recipe: UUID
    wrong: UUID  # « Pois chiches (cuits) » relié au pois chiche sec par l'ancienne ingestion
    confirmed: UUID  # la même ligne, qu'une personne a confirmée telle quelle
    misread: UUID  # « Versez… dans un plat à gratin » que l'ancienne ingestion disait gratiner, seul, au four


def _connect() -> Connection:
    return psycopg.connect(DSN_ADMIN, autocommit=True, row_factory=dict_row, prepare_threshold=None)


@pytest.fixture
def admin() -> Iterator[Connection]:
    with _connect() as connection:
        yield connection


@pytest.fixture
def legacy(admin: Connection) -> Iterator[Legacy]:
    recipe = uuid4()
    dry = admin.execute(
        # Par son code : un test parallèle crée un aliment de test du même nom, que la recette héritée
        # retiendrait alors, et qu'il ne pourrait plus supprimer.
        "select id from public.food where source = 'ciqual' and source_code = '20516'"
    ).fetchone()
    assert dry is not None, "le référentiel CIQUAL n'est pas chargé (npm run seed)"
    admin.execute(
        "insert into public.recipe (id, title, origin, owner_household_id, yield_servings, visibility,"
        " source_url) values (%s, 'Houmous hérité', 'importee', null, 2, 'privee', %s)",
        (recipe, f"https://exemple.test/{recipe}"),
    )
    try:
        ids = [
            admin.execute(
                "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit,"
                " grams_reference, confidence, state, resolution_source)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
                (recipe, ordinal, raw, food, quantity, unit, grams, confidence, state, source),
            ).fetchone()["id"]  # type: ignore[index]
            for ordinal, raw, food, quantity, unit, grams, confidence, state, source in [
                (1, WRONG, dry["id"], 100, "g", 100, Decimal("0.900"), None, "reference"),
                (2, WRONG, dry["id"], 100, "g", 100, Decimal("0.900"), "recognized", "reference"),
            ]
        ]
        misread = admin.execute(
            "insert into public.recipe_step (recipe_id, ordinal, text, verb, load_type, appliance_type,"
            " duration_min, duration_source, gesture_min) values (%s, 1, %s, 'gratiner', 'passif', 'four', 8,"
            " 'defaut', 1) returning id",
            (recipe, "Versez le tout dans un plat à gratin."),
        ).fetchone()["id"]  # type: ignore[index]
        admin.execute(
            "insert into public.recipe_nutrition (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
            " kcal_margin, protein_g_margin, coverage) values (%s, 1, 1, 1, 1, 1, 1, 0, 0, 1)",
            (recipe,),
        )
        yield Legacy(recipe, *ids, misread)
    finally:
        admin.execute("delete from public.recipe where id = %s", (recipe,))


def _line(admin: Connection, line: UUID) -> dict[str, Any]:
    row = admin.execute(LINE, (line,)).fetchone()
    assert row is not None
    return row


def _step(admin: Connection, step: UUID) -> dict[str, Any]:
    row = admin.execute(STEP, (step,)).fetchone()
    assert row is not None
    return row


def _nutrition(admin: Connection, recipe: UUID) -> dict[str, Any] | None:
    return admin.execute(
        "select grams, kcal from public.recipe_nutrition where recipe_id = %s", (recipe,)
    ).fetchone()


def _state(admin: Connection, legacy: Legacy) -> tuple[Any, ...]:
    return _line(admin, legacy.wrong), _step(admin, legacy.misread), _nutrition(admin, legacy.recipe)


def _guards_enabled(admin: Connection) -> bool:
    row = admin.execute(
        "select bool_and(tgenabled = 'O') as enabled from pg_trigger"
        " where tgname = 'class_b_guard' and tgrelid in ('public.recipe'::regclass,"
        " 'public.recipe_ingredient'::regclass, 'public.recipe_step'::regclass)"
    ).fetchone()
    return bool(row and row["enabled"])


def test_writing_relinks_the_wrong_line_and_recomputes_the_values(admin: Connection, legacy: Legacy) -> None:
    confirmed_before = _line(admin, legacy.confirmed)
    version_before = admin.execute(
        "select version from public.recipe where id = %s", (legacy.recipe,)
    ).fetchone()

    report = script.reread_batch(admin, script.load_references(admin), [legacy.recipe], write=True)

    relinked = _line(admin, legacy.wrong)
    assert relinked["name"].startswith("Pois chiche") and relinked["food_state"] == "cuit"
    assert relinked["confidence"] >= Decimal("0.8") and relinked["resolution_source"] == "reference"
    assert relinked["grams_reference"] == Decimal(100)
    assert _line(admin, legacy.confirmed) == confirmed_before
    nutrition = _nutrition(admin, legacy.recipe)
    assert nutrition is not None and nutrition["grams"] == Decimal(100)  # deux lignes de 100 g, deux parts
    assert _step(admin, legacy.misread) == {
        "verb": "verser",
        "load_type": "actif",
        "appliance_type": None,
        "duration_min": Decimal(1),
        "duration_source": "defaut",
        "temperature_c": None,
        "gesture_min": Decimal(1),
        "hands_min": None,
    }
    assert report == {
        "recipes": 1,
        "recipes_changed": 1,
        "lines": 2,
        "kept": 1,
        "foods_changed": 1,
        "nutrition_written": 1,
        "steps": 1,
        "steps_changed": 1,
    }
    version_after = admin.execute(
        "select version from public.recipe where id = %s", (legacy.recipe,)
    ).fetchone()
    assert version_before is not None and version_after is not None
    assert version_after["version"] > version_before["version"]  # l'ETag de la fiche change
    assert _guards_enabled(admin)


def test_the_gestures_written_before_a_wait_are_written_apart(admin: Connection, legacy: Legacy) -> None:
    """« Versez…, enfournez 30 minutes » : verser reste à tes mains, la cuisson est sans toi (verif-monde)."""
    admin.execute(
        "update public.recipe_step set text = 'Versez le tout dans un plat et enfournez 30 minutes.',"
        " duration_min = 30, duration_source = 'declaree' where id = %s",
        (legacy.misread,),
    )

    script.reread_batch(admin, script.load_references(admin), [legacy.recipe], write=True)

    step = _step(admin, legacy.misread)
    assert (step["verb"], step["load_type"], step["duration_min"], step["hands_min"]) == (
        "enfourner",
        "passif",
        Decimal(30),
        Decimal(1),
    )


def test_a_second_pass_writes_nothing(admin: Connection, legacy: Legacy) -> None:
    references = script.load_references(admin)
    script.reread_batch(admin, references, [legacy.recipe], write=True)
    after_first = _state(admin, legacy)

    report = script.reread_batch(admin, references, [legacy.recipe], write=True)

    assert _state(admin, legacy) == after_first
    assert report == {"recipes": 1, "lines": 2, "kept": 1, "steps": 1}


def test_a_dry_run_writes_nothing_and_says_what_it_would_change(admin: Connection, legacy: Legacy) -> None:
    before = _state(admin, legacy)

    report = script.reread_batch(admin, script.load_references(admin), [legacy.recipe], write=False)

    assert _state(admin, legacy) == before
    assert (report["foods_changed"], report["steps_changed"], report["nutrition_written"]) == (1, 1, 1)


def test_a_recipe_someone_holds_fails_its_batch_and_stays_as_it_was(
    admin: Connection, legacy: Legacy
) -> None:
    before = (_line(admin, legacy.wrong), _step(admin, legacy.misread))

    with _connect() as other, other.transaction():
        other.execute("select id from public.recipe where id = %s for update", (legacy.recipe,))
        report = script.reread_batch(admin, script.load_references(admin), [legacy.recipe], write=True)

    assert report == {"failed_batches": 1}
    assert (_line(admin, legacy.wrong), _step(admin, legacy.misread)) == before
    assert _guards_enabled(admin)


def test_the_command_runs_dry_by_default(
    admin: Connection, legacy: Legacy, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _line(admin, legacy.wrong)

    assert script.main(["--lot", "7"], {script.VARIABLE: DSN_ADMIN}) == 0

    assert "À blanc" in capsys.readouterr().out
    assert _line(admin, legacy.wrong) == before


def test_the_command_rereads_and_writes_only_the_recipes_it_names(
    admin: Connection, legacy: Legacy, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["--ecrit", "--recette", str(legacy.recipe)]

    assert script.main(argv, {script.VARIABLE: DSN_ADMIN}) == 0

    assert "Recettes lues : 1 ; changées : 1 ;" in capsys.readouterr().out
    assert _line(admin, legacy.wrong)["food_state"] == "cuit"
    assert _guards_enabled(admin)


def test_a_named_recipe_missing_from_the_catalogue_fails_the_command(
    admin: Connection, legacy: Legacy, capsys: pytest.CaptureFixture[str]
) -> None:
    # Une base autre que celle de l'ingestion n'a pas ses recettes : la relecture ne dit pas « fait ».
    argv = ["--ecrit", "--recette", str(legacy.recipe), "--recette", str(uuid4())]

    assert script.main(argv, {script.VARIABLE: DSN_ADMIN}) == 1

    assert "absentes du catalogue : 1" in capsys.readouterr().out


@pytest.fixture
def with_a_note(admin: Connection, legacy: Legacy) -> tuple[UUID, UUID]:
    """La note de jow gardée comme deuxième étape, entre celle du fixture et une dernière, et reliée."""
    note, served = (
        admin.execute(
            "insert into public.recipe_step (recipe_id, ordinal, text) values (%s, %s, %s) returning id",
            (legacy.recipe, ordinal, text),
        ).fetchone()["id"]  # type: ignore[index]
        for ordinal, text in [
            (2, "*Consultez nos astuces pour réussir cette étape."),
            (3, "Parsemez de persil haché."),
        ]
    )
    admin.execute(
        "insert into public.recipe_step_dependency (before_id, after_id) values (%s, %s), (%s, %s)",
        (legacy.misread, note, note, served),
    )
    return note, served


def _steps(admin: Connection, recipe: UUID) -> list[tuple[int, str]]:
    rows = admin.execute(
        "select ordinal, text from public.recipe_step where recipe_id = %s order by ordinal", (recipe,)
    ).fetchall()
    return [(row["ordinal"], row["text"]) for row in rows]


def test_a_note_kept_as_a_step_leaves_the_recipe_and_its_arcs_are_bridged(
    admin: Connection, legacy: Legacy, with_a_note: tuple[UUID, UUID]
) -> None:
    """La note de jow était une étape numérotée, sans minutes : la carte taisait son temps (l.771-772)."""
    _, served = with_a_note

    report = script.reread_batch(admin, script.load_references(admin), [legacy.recipe], write=True)

    assert _steps(admin, legacy.recipe) == [
        (1, "Versez le tout dans un plat à gratin."),
        (2, "Parsemez de persil haché."),
    ]
    arcs = admin.execute(
        "select before_id, after_id from public.recipe_step_dependency where before_id = %s",
        (legacy.misread,),
    ).fetchall()
    assert arcs == [{"before_id": legacy.misread, "after_id": served}]
    card = admin.execute(
        "select for_you_min, in_all_min from public.recipe where id = %s", (legacy.recipe,)
    ).fetchone()
    assert card is not None and card["for_you_min"] is not None and card["in_all_min"] is not None
    assert report["steps_dropped"] == 1
    assert _guards_enabled(admin)


def test_a_note_stays_while_a_session_holds_the_recipe(
    admin: Connection, legacy: Legacy, with_a_note: tuple[UUID, UUID]
) -> None:
    """Le plan d'une session désigne chaque étape par son rang : renuméroter égarerait la cuisine."""
    household, session = uuid4(), uuid4()
    admin.execute("insert into public.household (id, name) values (%s, 'Relecture')", (household,))
    try:
        admin.execute(
            "insert into public.cook_session (id, household_id, target_servings, created_on)"
            " values (%s, %s, 2, current_date)",
            (session, household),
        )
        admin.execute(
            "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)"
            " values (%s, %s, 'Houmous hérité', 2, 1)",
            (session, legacy.recipe),
        )
        before = _steps(admin, legacy.recipe)

        report = script.reread_batch(admin, script.load_references(admin), [legacy.recipe], write=True)

        assert _steps(admin, legacy.recipe) == before
        assert (report["steps_dropped"], report["steps_held"]) == (0, 1)
    finally:
        admin.execute("delete from public.cook_session where id = %s", (session,))
        admin.execute("delete from public.household where id = %s", (household,))
