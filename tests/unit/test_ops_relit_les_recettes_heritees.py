"""Tests de ops/relit_les_recettes_heritees.py, sans base : la relecture d'une ligne et d'une étape héritées,
et ce qu'elle écrirait. Le passage sur une vraie base (verrous, garde, idempotence) est dans le test
d'intégration."""

import sys
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from popote_api.domain.recipes import nutrition
from popote_api.domain.recipes.durations import StepNature
from popote_api.domain.recipes.step_reading import DurationRow, StepReader

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import relit_les_recettes_heritees as script

DRY = uuid4()
COOKED = uuid4()
OIL = uuid4()
NUTRIENTS = {"proteines_g": 20, "glucides_g": 50, "lipides_g": 5, "fibres_g": 10, "energie_kcal": 330}
FOODS = [
    {
        "id": DRY,
        "name": "Pois chiche, sec",
        "state": "cru",
        "ciqual_subgroup": "légumineuses",
        "nutrients": NUTRIENTS,
        "grams_per_ml": None,
        "reference_piece_grams": None,
    },
    {
        "id": COOKED,
        "name": "Pois chiche, bouilli/cuit à l'eau",
        "state": "cuit",
        "ciqual_subgroup": "légumineuses",
        "nutrients": {"proteines_g": 8, "glucides_g": 18, "lipides_g": 3, "fibres_g": 8, "energie_kcal": 147},
        "grams_per_ml": None,
        "reference_piece_grams": None,
    },
    {
        "id": OIL,
        "name": "Huile d'olive vierge extra",
        "state": "cru",
        "ciqual_subgroup": "huiles et graisses végétales",
        "nutrients": {"lipides_g": 100, "energie_kcal": 900},
        "grams_per_ml": Decimal("0.91"),
        "reference_piece_grams": None,
    },
]
MEASURES = [{"unit_label": "c. à soupe", "ciqual_subgroup": None, "grams": Decimal(15)}]
DURATIONS = [
    DurationRow("verser", None, Decimal(1), StepNature.HANDS, scales_with_weight=False),
    DurationRow("gratiner", "four", Decimal(8), StepNature.ALONE, scales_with_weight=False),
    DurationRow("cuire", "casserole", Decimal(12), StepNature.ALONE, scales_with_weight=False),
    DurationRow("enfourner", "four", Decimal(25), StepNature.ALONE, scales_with_weight=False),
    DurationRow("préchauffer", "four", Decimal(12), StepNature.ALONE, scales_with_weight=False),
    DurationRow("découvrir", None, Decimal("0.5"), StepNature.HANDS, scales_with_weight=False),
    DurationRow("faire revenir", "poele", Decimal(6), StepNature.WATCH, scales_with_weight=False),
]
RECIPE = uuid4()


@pytest.fixture(scope="module")
def references() -> script.References:
    return script.References(FOODS, MEASURES, StepReader(DURATIONS, {}, [r"^bon app[ée]tit"]))


def legacy(raw: str, **columns: Any) -> dict[str, Any]:
    """Une ligne telle que l'ancienne ingestion l'a écrite : ni état, ni foyer, source `reference`."""
    return {
        "id": uuid4(),
        "recipe_id": RECIPE,
        "raw_text": raw,
        "qty": Decimal(100),
        "unit": "g",
        "food_id": DRY,
        "confidence": Decimal("0.900"),
        "grams_reference": Decimal(100),
        "state": None,
        "resolution_source": "reference",
        "edited_by_household_id": None,
    } | columns


def legacy_step(text: str, **columns: Any) -> dict[str, Any]:
    """Une étape telle que l'ancienne ingestion l'a classée : « plat à gratin » la disait gratinée au four."""
    return {
        "id": uuid4(),
        "recipe_id": RECIPE,
        "text": text,
        "verb": "gratiner",
        "load_type": "passif",
        "appliance_type": "four",
        "duration_min": Decimal(8),
        "duration_source": "defaut",
        "hands_min": None,
        "temperature_c": None,
        "temperature_source": None,
        "edited_by_household_id": None,
    } | columns


def kept_without_duration(text: str) -> dict[str, Any]:
    """Une étape que l'ingestion garde sans en connaître le verbe : aux mains, sans durée."""
    return legacy_step(
        text, verb=None, load_type="actif", appliance_type=None, duration_min=None, duration_source=None
    )


def _reread(
    references: script.References, step: dict[str, Any], servings: int | None
) -> script.StepReading | None:
    return references.step_reading(step, references.steps.read(step["text"], servings))


def applied(line: dict[str, Any], reading: script.Reading) -> dict[str, Any]:
    return line | {
        "food_id": reading.food_id,
        "confidence": reading.confidence,
        "resolution_source": reading.source,
        "grams_reference": reading.grams,
    }


class TestReading:
    def test_a_line_written_cooked_leaves_the_dry_food_for_the_cooked_one(
        self, references: script.References
    ) -> None:
        reading = references.reading(legacy("100 g Pois chiches (cuits)"))

        assert reading is not None
        assert (reading.food_id, reading.source, reading.grams) == (COOKED, "reference", Decimal(100))
        assert reading.confidence >= Decimal("0.8")

    def test_the_weight_is_measured_again_for_the_new_food(self, references: script.References) -> None:
        line = legacy("2 c. à soupe d'huile d'olive", qty=Decimal(2), unit="c. à soupe", grams_reference=None)

        reading = references.reading(line)

        assert reading is not None
        assert (reading.food_id, reading.grams) == (OIL, Decimal("27.30"))  # 2 cuillères de 15 ml à 0,91 g/ml

    def test_the_stored_weight_stays_when_the_food_does_not_change(
        self, references: script.References
    ) -> None:
        line = legacy("100 g Pois chiches (cuits)", food_id=COOKED, grams_reference=Decimal(95))

        reading = references.reading(line)

        assert reading is not None
        assert reading.grams == Decimal(95)

    def test_a_line_nothing_recognizes_loses_its_food(self, references: script.References) -> None:
        reading = references.reading(legacy("1 c. à café de poudre de chili"))

        assert reading == script.Reading(food_id=None, confidence=Decimal(0), source="aucune", grams=None)

    @pytest.mark.parametrize(
        "columns",
        [
            {"state": "recognized"},
            {"state": "to_confirm"},
            {"edited_by_household_id": uuid4()},
            {"resolution_source": "llm"},
        ],
        ids=["state-recognized", "state-to-confirm", "edited-by-a-household", "other-source"],
    )
    def test_a_line_a_person_or_another_reader_settled_is_never_reread(
        self, references: script.References, columns: dict[str, Any]
    ) -> None:
        assert references.reading(legacy("100 g Pois chiches (cuits)", **columns)) is None

    def test_a_section_title_is_not_an_ingredient(self, references: script.References) -> None:
        line = legacy("Pour la sauce :", qty=None, unit=None, food_id=None, confidence=None)

        assert references.reading(line) is None


class TestStepReading:
    def test_a_step_classified_by_a_word_of_its_text_takes_the_verb_it_says(
        self, references: script.References
    ) -> None:
        step = legacy_step("Versez le tout dans un plat à gratin. Tassez.")

        assert _reread(references, step, None) == script.StepReading(
            verb="verser",
            load_type="actif",
            appliance_type=None,
            duration_min=Decimal(1),
            duration_source="defaut",
            hands_min=None,
            temperature_c=None,
            temperature_source=None,
        )

    def test_a_written_duration_replaces_an_estimated_one(self, references: script.References) -> None:
        step = legacy_step("Faites cuire 10 minutes.", verb="faire revenir", load_type="bloquant")

        reading = _reread(references, step, None)

        assert reading is not None
        assert (reading.duration_min, reading.duration_source) == (Decimal(10), "declaree")

    def test_a_duration_the_recipe_wrote_stays(self, references: script.References) -> None:
        step = legacy_step("Versez dans le plat.", duration_min=Decimal(3), duration_source="declaree")

        reading = _reread(references, step, None)

        assert reading is not None
        assert reading == script.StepReading(
            "verser", "actif", None, Decimal(3), "declaree", None, None, None
        )

    def test_the_gestures_written_before_a_wait_are_kept_apart(self, references: script.References) -> None:
        """La cuisson ne les efface plus : verser, puis 30 minutes sans toi (verif-monde-recettes, 17/12)."""
        step = legacy_step("Versez dans le plat et enfournez 30 minutes.", duration_min=Decimal(30))

        reading = _reread(references, step, None)

        assert reading == script.StepReading(
            "enfourner", "passif", "four", Decimal(30), "declaree", Decimal(1), None, None
        )

    def test_a_written_duration_read_again_replaces_the_one_misread(
        self, references: script.References
    ) -> None:
        """L'ancienne lecture prenait la durée de l'étape d'avant (verif-monde-recettes)."""
        step = legacy_step(
            "Au bout des 25 minutes, versez le lait et laissez cuire 5 minutes.",
            duration_min=Decimal(25),
            duration_source="declaree",
        )

        reading = _reread(references, step, None)

        assert reading is not None
        assert (reading.duration_min, reading.duration_source) == (Decimal(5), "declaree")

    def test_a_duration_the_text_writes_but_does_not_last_is_estimated_again(
        self, references: script.References
    ) -> None:
        """« Au bout de 2h gratter » : l'ancienne lecture comptait deux heures à gratter le granité, la
        lecture d'aujourd'hui n'y lit qu'un geste (verif-monde-recettes, tour 4)."""
        step = legacy_step(
            "Au bout de 2h, versez le mélange.",
            verb=None,
            load_type="actif",
            appliance_type=None,
            duration_min=Decimal(120),
            duration_source="declaree",
        )

        reading = _reread(references, step, None)

        assert reading is not None
        assert (reading.verb, reading.duration_min, reading.duration_source) == (
            "verser",
            Decimal(1),
            "defaut",
        )

    def test_a_dated_duration_read_again_as_a_gesture_of_seconds_counts_a_minute(
        self, references: script.References
    ) -> None:
        """« Au bout de ces 3 heures, découvrez » : la lecture d'aujourd'hui y lit une demi-minute, que la
        relecture laissait aux trois heures écrites du Chapon (verif-monde-recettes, tour 6). Comme le
        brouillon, elle arrondit à une minute."""
        step = legacy_step(
            "Au bout de ces 3 heures, découvrez (ou sortez du sac).",
            verb=None,
            load_type="actif",
            appliance_type=None,
            duration_min=Decimal(180),
            duration_source="declaree",
        )

        reading = _reread(references, step, None)

        assert reading == script.StepReading(
            "découvrir", "actif", None, Decimal(1), "defaut", None, None, None
        )

    def test_a_duration_written_per_crepe_counts_every_crepe(self, references: script.References) -> None:
        step = legacy_step("Cuire ainsi toutes les crêpes à feu doux. Compter 2 minutes par crêpe.")

        reading = _reread(references, step, 15)

        assert reading is not None
        assert (reading.duration_min, reading.duration_source) == (Decimal(30), "declaree")

    def test_a_step_without_a_known_verb_that_waits_is_no_longer_hands_on(
        self, references: script.References
    ) -> None:
        """La mousse « très rapide » comptait ses deux heures de frigo en gestes (verif-monde-recettes)."""
        step = legacy_step(
            "Mettre dans des ramequins puis dans le frigo pendant au moins 2 heures.",
            verb=None,
            load_type="actif",
            appliance_type=None,
            duration_min=Decimal(120),
            duration_source="declaree",
        )

        assert _reread(references, step, None) == script.StepReading(
            verb=None,
            load_type="passif",
            appliance_type=None,
            duration_min=Decimal(120),
            duration_source="declaree",
            hands_min=None,
            temperature_c=None,
            temperature_source=None,
        )

    @pytest.mark.parametrize(
        "text",
        ["Faire des dessins avec la fourchette.", "Pendant les deux dernières heures, laissez à découvert."],
    )
    def test_a_gesture_without_a_known_verb_nor_a_duration_takes_an_estimated_minute(
        self, references: script.References, text: str
    ) -> None:
        """Une seule étape sans minutes taisait le temps de la fiche et de la carte (verif-monde-recettes,
        Tourte solognote, Chapon de Noël) : le catalogue n'a personne à qui demander la durée."""
        assert _reread(references, kept_without_duration(text), None) == script.StepReading(
            verb=None,
            load_type="actif",
            appliance_type=None,
            duration_min=Decimal(1),
            duration_source="defaut",
            hands_min=None,
            temperature_c=None,
            temperature_source=None,
        )

    def test_a_sentence_without_a_gesture_takes_no_minute(self, references: script.References) -> None:
        assert _reread(references, kept_without_duration("Bon appétit !"), None) is None

    def test_the_oven_temperature_leaves_a_step_read_again_on_the_burners(
        self, references: script.References
    ) -> None:
        """La première lecture donnait l'étape, et ses 200 °C, au four préchauffé en passant ; relue sur les
        plaques, l'étape les gardait : « Plaques, 200 °C » (Saumon crousti, verif-monde-recettes, tour 7)."""
        step = legacy_step(
            "Préchauffez le four à 200°C. Dans une casserole d'eau bouillante salée, faites cuire le riz.",
            verb="préchauffer",
            duration_min=Decimal(12),
            temperature_c=200,
            temperature_source="declaree",
        )

        reading = _reread(references, step, None)

        assert reading is not None
        assert (reading.appliance_type, reading.temperature_c, reading.temperature_source) == (
            "plaques",
            None,
            None,
        )

    def test_a_written_temperature_today_s_reading_gives_to_another_appliance_leaves(
        self, references: script.References
    ) -> None:
        """Une relecture d'avant avait laissé l'étape sur les plaques avec les 200 °C du four : l'appareil ne
        change plus, la température lue dans le texte n'est pas la sienne (Saumon crousti, verif-banc,
        tour 4)."""
        step = legacy_step(
            "Préchauffez le four à 200°C. Dans une casserole d'eau bouillante salée, faites cuire le riz.",
            verb="cuire",
            appliance_type="plaques",
            duration_min=Decimal(12),
            temperature_c=200,
            temperature_source="declaree",
        )

        reading = _reread(references, step, None)

        assert reading is not None
        assert (reading.temperature_c, reading.temperature_source) == (None, None)

    def test_a_temperature_the_step_read_again_does_not_contradict_stays(
        self, references: script.References
    ) -> None:
        step = legacy_step(
            "Enfournez pour 25 minutes.",
            verb="enfourner",
            duration_min=Decimal(25),
            duration_source="declaree",
            temperature_c=180,
            temperature_source="defaut",
        )

        reading = _reread(references, step, None)

        assert reading is not None
        assert (reading.appliance_type, reading.temperature_c, reading.temperature_source) == (
            "four",
            180,
            "defaut",
        )

    @pytest.mark.parametrize(
        "columns",
        [
            {"text": "Tassez bien."},
            {"text": "Tassez bien pendant 2 minutes."},
            {"text": "Bon appétit !"},
            {"edited_by_household_id": uuid4()},
            {"duration_source": "confirmee"},
            {"duration_source": "llm"},
        ],
        ids=[
            "unknown-verb",
            "unknown-verb-timed",
            "not-an-action",
            "edited-by-a-household",
            "said-by-a-person",
            "other-source",
        ],
    )
    def test_a_step_today_s_reader_does_not_know_or_a_person_settled_is_kept(
        self, references: script.References, columns: dict[str, Any]
    ) -> None:
        assert _reread(references, legacy_step("Versez dans le plat.") | columns, None) is None


class TestPlan:
    def test_the_plan_changes_the_wrong_food_and_writes_the_values_it_gives(
        self, references: script.References
    ) -> None:
        line = legacy("100 g Pois chiches (cuits)")

        plan = references.plan(RECIPE, 1, [line], [], None)

        assert list(plan.changed_lines) == [line["id"]]
        assert (plan.changed_foods, plan.kept_lines, plan.nutrition_changes) == (1, 0, True)
        assert plan.nutrition is not None
        assert (plan.nutrition.grams, plan.nutrition.kcal) == (100, 147)

    def test_a_second_pass_changes_nothing(self, references: script.References) -> None:
        line = legacy("100 g Pois chiches (cuits)")
        first = references.plan(RECIPE, 1, [line], [], None)

        second = references.plan(
            RECIPE, 1, [applied(line, first.changed_lines[line["id"]])], [], first.nutrition
        )

        assert (second.changed_lines, second.nutrition_changes) == ({}, False)

    def test_values_drawn_from_a_line_no_longer_sure_are_removed(self, references: script.References) -> None:
        stored = nutrition.StoredValues(*[Decimal(1)] * 8)

        plan = references.plan(RECIPE, 1, [legacy("1 c. à café de poudre de chili")], [], stored)

        assert (plan.nutrition, plan.nutrition_changes) == (None, True)

    def test_a_recipe_without_servings_keeps_no_values(self, references: script.References) -> None:
        plan = references.plan(RECIPE, None, [legacy("100 g Pois chiches (cuits)")], [], None)

        assert (plan.nutrition, plan.nutrition_changes) == (None, False)

    def test_a_confirmed_line_is_kept_and_still_counts_in_the_values(
        self, references: script.References
    ) -> None:
        confirmed = legacy("100 g Pois chiches (cuits)", state="recognized", edited_by_household_id=uuid4())

        plan = references.plan(RECIPE, 1, [confirmed], [], None)

        assert (plan.changed_lines, plan.kept_lines) == ({}, 1)
        assert plan.nutrition is not None
        assert plan.nutrition.kcal == 330

    def test_the_plan_rewrites_the_misread_steps_and_keeps_the_others(
        self, references: script.References
    ) -> None:
        misread = legacy_step("Versez le tout dans un plat à gratin. Tassez.")
        unknown = legacy_step("Tassez bien.")

        plan = references.plan(RECIPE, None, [], [misread, unknown], None)

        assert list(plan.changed_steps) == [misread["id"]]
        assert plan.kept_steps == 1

    def test_each_step_is_read_after_the_ones_before(self, references: script.References) -> None:
        """« Cuire 45 minutes » après « Préchauffer le four » cuit au four, pas sur les plaques (l.560), à la
        température du four préchauffé."""
        preheat = legacy_step(
            "Préchauffer le four à 180 °C.",
            verb="préchauffer",
            duration_min=Decimal(12),
            temperature_c=180,
            temperature_source="declaree",
        )
        bake = legacy_step(
            "Cuire 45 minutes.",
            verb="cuire",
            appliance_type="plaques",
            duration_min=Decimal(45),
            duration_source="declaree",
        )

        plan = references.plan(RECIPE, None, [], [preheat, bake], None)

        assert plan.changed_steps == {
            bake["id"]: script.StepReading(
                verb="enfourner",
                load_type="passif",
                appliance_type="four",
                duration_min=Decimal(45),
                duration_source="declaree",
                hands_min=None,
                temperature_c=180,
                temperature_source="declaree",
            )
        }

    def test_the_temperature_of_an_oven_preheated_in_passing_goes_to_the_step_that_bakes(
        self, references: script.References
    ) -> None:
        """Le Cassoulet disait « Plaques, 150 °C » à côté de « Four » (verif-monde-recettes, tour 7)."""
        browned = legacy_step(
            "Faites revenir la poitrine dans une casserole chaude. Préchauffez le four à 150°C.",
            verb="faire revenir",
            load_type="bloquant",
            duration_min=Decimal(6),
            temperature_c=150,
            temperature_source="declaree",
        )
        baked = legacy_step(
            "Enfournez pour 3 heures.",
            verb="enfourner",
            duration_min=Decimal(180),
            duration_source="declaree",
        )

        plan = references.plan(RECIPE, None, [], [browned, baked], None)

        temperatures = {
            step_id: (reading.appliance_type, reading.temperature_c, reading.temperature_source)
            for step_id, reading in plan.changed_steps.items()
        }
        assert temperatures == {
            browned["id"]: ("plaques", None, None),
            baked["id"]: ("four", 150, "declaree"),
        }

    def test_a_note_kept_as_a_step_leaves_the_recipe(self, references: script.References) -> None:
        """« *Consultez nos astuces pour cette étape », gardée par une ingestion d'avant, restait une étape
        numérotée et sans minutes, qui taisait le temps de toute la recette (Riz sauté, Chapon de Noël,
        verif-monde-recettes, tour 7) : l'ingestion d'aujourd'hui ne la garde pas, la relecture non plus."""
        note = kept_without_duration("Bon appétit !")

        plan = references.plan(
            RECIPE, None, [], [legacy_step("Versez le lait."), note, legacy_step("Versez la crème.")], None
        )

        assert (plan.dropped_steps, plan.held_steps) == ((note["id"],), 0)
        assert note["id"] not in plan.changed_steps

    def test_a_note_stays_while_a_session_holds_the_recipe(self, references: script.References) -> None:
        """Le plan d'une session lit chaque étape par son rang : la retirer décalerait les suivantes."""
        note = kept_without_duration("Bon appétit !")

        plan = references.plan(RECIPE, None, [], [legacy_step("Versez le lait."), note], None, held=True)

        assert (plan.dropped_steps, plan.held_steps) == ((), 1)

    @pytest.mark.parametrize(
        "columns", [{"edited_by_household_id": uuid4()}, {"duration_source": "confirmee"}]
    )
    def test_a_note_a_household_or_a_person_settled_stays(
        self, references: script.References, columns: dict[str, Any]
    ) -> None:
        note = kept_without_duration("Bon appétit !") | columns

        plan = references.plan(RECIPE, None, [], [legacy_step("Versez le lait."), note], None)

        assert (plan.dropped_steps, plan.held_steps) == ((), 0)

    def test_a_recipe_made_only_of_notes_keeps_them(self, references: script.References) -> None:
        """Une recette sans aucune étape ne se lirait plus : ses notes restent."""
        plan = references.plan(RECIPE, None, [], [kept_without_duration("Bon appétit !")], None)

        assert plan.dropped_steps == ()

    def test_a_second_pass_on_the_steps_changes_nothing(self, references: script.References) -> None:
        step = legacy_step("Versez le tout dans un plat à gratin. Tassez.")
        first = references.plan(RECIPE, None, [], [step], None)
        reread = asdict(first.changed_steps[step["id"]])

        second = references.plan(RECIPE, None, [], [step | reread], None)

        assert (second.changed_steps, second.kept_steps) == ({}, 0)


class TestCommand:
    SECRET = "mot-de-passe-qui-ne-sort-jamais"

    @pytest.mark.parametrize(
        "argv",
        [["--lot", "0"], ["--lot", "deux"], ["--inconnue"], ["--recette", "pas-un-id"], ["--recette"]],
    )
    def test_a_wrong_argument_is_refused_before_connecting(
        self, argv: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert script.main(argv, {script.VARIABLE: "postgresql://ailleurs.invalide/postgres"}) == 2
        assert "Base" not in capsys.readouterr().out

    def test_the_recipes_to_reread_are_named_one_by_one(self) -> None:
        first, second = uuid4(), uuid4()

        arguments = script.read_arguments(["--recette", str(first), "--recette", str(second)])

        whole_catalogue = script.read_arguments([])
        assert arguments is not None and arguments.recettes == [first, second]
        assert whole_catalogue is not None and whole_catalogue.recettes is None

    def test_without_a_connection_string_it_says_how_to_call_it(self) -> None:
        assert script.main([], {}) == 2

    def test_the_connection_string_never_shows_only_its_host(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dsn = f"postgresql://popote:{self.SECRET}@127.0.0.1:1/postgres?connect_timeout=2"

        assert script.main([], {script.VARIABLE: dsn}) == 2

        output = capsys.readouterr()
        assert "127.0.0.1" in output.out
        assert self.SECRET not in output.out + output.err
        assert "popote" not in output.err
