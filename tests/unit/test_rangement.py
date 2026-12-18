"""Où ranger et ce que la session a pris au placard (spec Cuisiner § 12.2 à § 12.4 ; plan C7a ; T5)."""

from datetime import date
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest

from popote_api.domain.rangement import (
    Batch,
    Consume,
    MoreThanThere,
    Need,
    NotFreezable,
    OffTheCard,
    PantryCard,
    PantryLine,
    Placement,
    SetTo,
    Stock,
    comparable_unit,
    cooked_on_allowed,
    debits,
    freeze_allowed,
    freezer_until,
    fridge_until,
    last_freezer_day,
    last_fridge_day,
    meal_days,
    pantry_card,
    propose,
    warnings_for,
)


def _id(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"popote:{name}")


SAM, LEA = _id("sam"), _id("lea")
CHILI, CURRY, GRATIN = _id("chili"), _id("curry"), _id("gratin")
ONION, RICE, SALT, GARLIC = _id("oignon"), _id("riz"), _id("sel"), _id("ail")
COCONUT_MILK = _id("lait-de-coco")
WHOLE_MILK, SEMI_SKIMMED_MILK, SKIMMED_MILK = _id("lait-entier"), _id("lait-demi-ecreme"), _id("lait-ecreme")
SALMON_LINE = _id("4 pavés de saumon")
SUNDAY = date(2026, 12, 13)


class TestTheDates:
    @pytest.mark.parametrize(
        ("cooked_on", "allowed"),
        [
            (SUNDAY, True),
            (date(2026, 12, 10), True),
            (date(2026, 12, 9), False),
            (date(2026, 12, 14), False),
        ],
    )
    def test_cooked_on_is_today_or_up_to_three_days_back(self, cooked_on: date, allowed: bool) -> None:
        assert cooked_on_allowed(cooked_on, today=SUNDAY) is allowed

    @pytest.mark.parametrize(
        ("cooked_on", "allowed"),
        [(SUNDAY, True), (date(2026, 12, 11), True), (date(2026, 12, 10), False)],
    )
    def test_freezing_is_offered_up_to_two_days_after_cooking(self, cooked_on: date, allowed: bool) -> None:
        """Spec Semaine et Frigo § 4.2 : « Congeler n'est offert que jusqu'au jour de cuisson + 2 jours »."""
        assert freeze_allowed(cooked_on, today=SUNDAY) is allowed

    def test_cooked_on_sunday_is_eaten_before_thursday_or_frozen_three_months(self) -> None:
        assert fridge_until(SUNDAY) == date(2026, 12, 17)
        assert freezer_until(SUNDAY) == date(2027, 3, 13)

    def test_the_last_day_to_eat_a_container_is_the_eve_of_its_limit(self) -> None:
        """Cuit le dimanche, la barquette se périme jeudi à 0 h : à manger mercredi au plus tard."""
        assert last_fridge_day(SUNDAY) == date(2026, 12, 16)
        assert last_freezer_day(SUNDAY) == date(2027, 3, 12)

    def test_the_fridge_covers_the_meals_from_today_to_the_eve_of_the_limit(self) -> None:
        assert meal_days(SUNDAY, today=SUNDAY) == (SUNDAY, date(2026, 12, 16))
        # Cuit il y a trois jours : le frigo reste offert, pour aujourd'hui seulement (T6).
        assert meal_days(date(2026, 12, 10), today=SUNDAY) == (SUNDAY, SUNDAY)


class TestTheProposal:
    def test_each_person_keeps_in_the_fridge_the_meals_planned_and_freezes_the_rest(self) -> None:
        batches = [Batch(CHILI, SAM, 3, True), Batch(CHILI, LEA, 2, True)]

        planned = {SAM: 1, LEA: 2}

        proposal = propose(batches, planned)

        assert proposal == (
            Placement(CHILI, SAM, fridge=1, freezer=2),
            Placement(CHILI, LEA, fridge=2, freezer=0),
        )
        assert warnings_for(batches, proposal, planned) == ()

    def test_without_anything_planned_each_person_keeps_two_alternating_the_recipes(self) -> None:
        batches = [
            Batch(CHILI, SAM, 3, True),
            Batch(CURRY, SAM, 2, True),
            Batch(CHILI, LEA, 2, True),
            Batch(CURRY, LEA, 3, True),
        ]

        assert propose(batches, planned={}) == (
            Placement(CHILI, SAM, fridge=1, freezer=2),
            Placement(CURRY, SAM, fridge=1, freezer=1),
            Placement(CHILI, LEA, fridge=1, freezer=1),
            Placement(CURRY, LEA, fridge=1, freezer=2),
        )

    def test_alternating_goes_round_the_recipes_until_the_meals_are_covered(self) -> None:
        batches = [Batch(CHILI, SAM, 1, True), Batch(CURRY, SAM, 4, True)]

        assert propose(batches, planned={SAM: 4}) == (
            Placement(CHILI, SAM, fridge=1, freezer=0),
            Placement(CURRY, SAM, fridge=3, freezer=1),
        )

    def test_more_meals_planned_than_containers_keeps_everything_in_the_fridge(self) -> None:
        assert propose([Batch(CHILI, SAM, 2, True)], planned={SAM: 6}) == (
            Placement(CHILI, SAM, fridge=2, freezer=0),
        )

    @pytest.mark.parametrize("freezable", [False, None])
    def test_a_recipe_that_does_not_freeze_stays_in_the_fridge_with_a_warning(
        self, freezable: bool | None
    ) -> None:
        batches = [
            Batch(GRATIN, SAM, 2, freezable),
            Batch(CHILI, SAM, 2, True),
            Batch(GRATIN, LEA, 1, freezable),
        ]

        planned = {SAM: 1, LEA: 1}

        proposal = propose(batches, planned)

        assert proposal == (
            Placement(GRATIN, SAM, fridge=2, freezer=0),
            Placement(CHILI, SAM, fridge=0, freezer=2),
            Placement(GRATIN, LEA, fridge=1, freezer=0),
        )
        assert warnings_for(batches, proposal, planned) == (
            NotFreezable(GRATIN, count=3, known=freezable is False),
        )

    def test_a_recipe_that_does_not_freeze_but_is_eaten_in_time_needs_no_warning(self) -> None:
        batches = [Batch(GRATIN, SAM, 2, False), Batch(CHILI, SAM, 2, True)]

        proposal = propose(batches, planned={SAM: 3})

        assert proposal == (
            Placement(GRATIN, SAM, fridge=2, freezer=0),
            Placement(CHILI, SAM, fridge=1, freezer=1),
        )
        assert warnings_for(batches, proposal, planned={SAM: 3}) == ()

    def test_nothing_to_store_proposes_nothing(self) -> None:
        assert propose([], planned={SAM: 2}) == ()


class TestTheWarningsOfTheChosenPlaces:
    """Un jeton déplacé (critère 38) : l'avertissement compte ce qui reste au frigo, pas la proposition."""

    def test_a_container_that_does_not_freeze_moved_to_the_freezer_leaves_the_fridge(self) -> None:
        batches = [Batch(GRATIN, SAM, 4, False), Batch(CHILI, SAM, 2, True)]
        placements = (Placement(GRATIN, SAM, fridge=3, freezer=1), Placement(CHILI, SAM, fridge=0, freezer=2))

        assert warnings_for(batches, placements, planned={}) == (NotFreezable(GRATIN, count=3, known=True),)

    def test_no_more_in_the_fridge_than_the_meals_needs_no_warning(self) -> None:
        batches = [Batch(GRATIN, SAM, 4, None)]

        assert warnings_for(batches, (Placement(GRATIN, SAM, fridge=2, freezer=2),), planned={}) == ()

    def test_a_recipe_that_freezes_kept_in_the_fridge_needs_no_warning(self) -> None:
        batches = [Batch(CHILI, SAM, 4, True)]

        assert warnings_for(batches, (Placement(CHILI, SAM, fridge=4, freezer=0),), planned={}) == ()


class TestThePantryCard:
    def test_pieces_are_rounded_down_on_the_sum_of_the_session(self) -> None:
        needs = [
            Need(ONION, grams=None, count=Decimal("1.5"), unit=None),
            Need(ONION, grams=None, count=Decimal("1.5"), unit=None),
        ]

        card = pantry_card(needs, [Stock(ONION, "Oignons", Decimal(5), None)])

        assert card == PantryCard(
            (PantryLine(ONION, "Oignons", "count", Decimal(5), Decimal(2)),), uncountable=0
        )

    def test_half_a_piece_removes_nothing(self) -> None:
        card = pantry_card(
            [Need(ONION, None, Decimal("0.5"), None)], [Stock(ONION, "Oignons", Decimal(5), "u")]
        )

        assert card.lines == (PantryLine(ONION, "Oignons", "count", Decimal(5), Decimal(5)),)

    def test_grams_add_up_over_every_line_of_the_food_and_never_go_below_zero(self) -> None:
        needs = [Need(RICE, Decimal(300), None, None), Need(RICE, Decimal(250), None, None)]
        stock = [Stock(RICE, "Riz", Decimal(400), "g"), Stock(RICE, "Riz entamé", Decimal(100), "g")]

        assert pantry_card(needs, stock).lines == (PantryLine(RICE, "Riz", "mass", Decimal(500), Decimal(0)),)

    def test_grams_are_taken_to_the_gram_on_the_sum_of_the_session(self) -> None:
        """Deux tiers de recette : 533,33… g pris sur 550 g. Le placard se pèse au gramme : il en reste 17,
        pas 16,666666666666668."""
        needs = [Need(RICE, Decimal(800) / 3, None, None), Need(RICE, Decimal(800) / 3, None, None)]

        card = pantry_card(needs, [Stock(RICE, "Courgettes", Decimal(550), "g")])

        assert card.lines == (PantryLine(RICE, "Courgettes", "mass", Decimal(550), Decimal(17)),)

    def test_millilitres_count_as_grams(self) -> None:
        card = pantry_card([Need(RICE, Decimal(200), None, None)], [Stock(RICE, "Lait", Decimal(1000), "ml")])

        assert card.lines == (PantryLine(RICE, "Lait", "mass", Decimal(1000), Decimal(800), volume=True),)

    @pytest.mark.parametrize("grams", ["768", "412"])
    def test_a_volume_the_recipe_writes_is_taken_as_written(self, grams: str) -> None:
        """« 40 cl de lait de coco » pesé par la densité de l'aliment : le placard, compté un millilitre pour
        un gramme comme la liste, perd 40 cl, ni plus ni moins."""
        need = Need(COCONUT_MILK, Decimal(grams), None, None, millilitres=Decimal(400))

        card = pantry_card([need], [Stock(COCONUT_MILK, "Lait de coco", Decimal(70), "cl")])

        assert card.lines == (
            PantryLine(COCONUT_MILK, "Lait de coco", "mass", Decimal(700), Decimal(300), volume=True),
        )

    def test_all_of_a_volume_taken_leaves_nothing(self) -> None:
        need = Need(COCONUT_MILK, Decimal(768), None, None, millilitres=Decimal(400))

        card = pantry_card([need], [Stock(COCONUT_MILK, "Lait de coco", Decimal(40), "cl")])

        assert card.lines == (
            PantryLine(COCONUT_MILK, "Lait de coco", "mass", Decimal(400), Decimal(0), volume=True),
        )

    def test_a_volume_without_a_weight_is_still_counted(self) -> None:
        need = Need(COCONUT_MILK, None, None, None, millilitres=Decimal(250))

        card = pantry_card([need], [Stock(COCONUT_MILK, "Lait de coco", Decimal(1), "l")])

        assert card == PantryCard(
            (PantryLine(COCONUT_MILK, "Lait de coco", "mass", Decimal(1000), Decimal(750), volume=True),),
            uncountable=0,
        )

    def test_a_pantry_in_grams_and_centilitres_is_not_said_in_volume(self) -> None:
        need = Need(COCONUT_MILK, Decimal(768), None, None, millilitres=Decimal(400))
        stock = [
            Stock(COCONUT_MILK, "Lait de coco", Decimal(200), "g"),
            Stock(COCONUT_MILK, "Lait de coco", Decimal(40), "cl"),
        ]

        assert pantry_card([need], stock).lines == (
            PantryLine(COCONUT_MILK, "Lait de coco", "mass", Decimal(600), Decimal(200)),
        )

    @pytest.mark.parametrize(
        ("quantity", "unit", "grams"),
        [
            ("250000", "mg", "250"),
            ("0.5", "kg", "500"),
            ("40", "cl", "400"),
            ("2", "dl", "200"),
            ("1.5", "l", "1500"),
        ],
    )
    def test_every_measure_the_list_knows_counts_in_grams(self, quantity: str, unit: str, grams: str) -> None:
        """La liste range un liquide en centilitres : le placard le pèse comme elle."""
        card = pantry_card(
            [Need(RICE, Decimal(100), None, None)], [Stock(RICE, "Lait de coco", Decimal(quantity), unit)]
        )

        assert card.lines == (
            PantryLine(
                RICE,
                "Lait de coco",
                "mass",
                Decimal(grams),
                Decimal(grams) - 100,
                volume=unit not in {"mg", "kg"},
            ),
        )

    def test_lines_of_one_food_in_litres_and_centilitres_add_up(self) -> None:
        stock = [Stock(RICE, "Lait", Decimal(1), "l"), Stock(RICE, "Lait", Decimal(20), "cl")]

        assert pantry_card([Need(RICE, Decimal(400), None, None)], stock).lines == (
            PantryLine(RICE, "Lait", "mass", Decimal(1200), Decimal(800), volume=True),
        )

    @pytest.mark.parametrize(
        ("needs", "stock"),
        [
            pytest.param(
                [Need(SALT, None, None, None)], [Stock(SALT, "Sel", Decimal(500), "g")], id="sans quantité"
            ),
            pytest.param(
                [Need(SALT, Decimal(5), None, None)],
                [Stock(SALT, "Sel", None, None)],
                id="placard sans quantité",
            ),
            pytest.param(
                [Need(SALT, Decimal(5), None, None)], [Stock(SALT, "Sel", Decimal(1), "pot")], id="un pot"
            ),
            pytest.param(
                [Need(SALT, Decimal(5), None, None)],
                [Stock(SALT, "Sel", Decimal(500), "g"), Stock(SALT, "Sel", Decimal(2), None)],
                id="deux mesures",
            ),
            pytest.param(
                [Need(SALT, Decimal(5), None, None)],
                [Stock(SALT, "Sel", Decimal(2), "u")],
                id="pièces et grammes",
            ),
            pytest.param(
                [Need(SALT, Decimal(5), None, None), Need(SALT, None, Decimal(1), None)],
                [Stock(SALT, "Sel", Decimal(500), "g")],
                id="une ligne qui ne se pèse pas",
            ),
        ],
    )
    def test_what_cannot_be_counted_is_left_and_counted_as_such(
        self, needs: list[Need], stock: list[Stock]
    ) -> None:
        assert pantry_card(needs, stock) == PantryCard((), uncountable=1)

    def test_a_line_to_confirm_is_counted_and_debited_as_such(self) -> None:
        """« 4 pavés de saumon », à confirmer : la liste a fait entrer 6 pavés sous sa ligne de recette."""
        card = pantry_card(
            [Need(SALMON_LINE, None, Decimal(4), None, to_confirm=True)],
            [Stock(SALMON_LINE, "Pavés de saumon", Decimal(6), "u")],
        )

        assert card.lines == (
            PantryLine(SALMON_LINE, "Pavés de saumon", "count", Decimal(6), Decimal(2), to_confirm=True),
        )
        assert debits(card, {}) == [Consume(SALMON_LINE, "count", Decimal(4), to_confirm=True)]
        assert debits(card, {SALMON_LINE: Decimal(1)}) == [
            SetTo(SALMON_LINE, "count", Decimal(1), to_confirm=True)
        ]

    def test_a_food_the_pantry_does_not_hold_is_not_on_the_card(self) -> None:
        assert pantry_card([Need(RICE, Decimal(300), None, None)], []) == PantryCard((), uncountable=0)

    @pytest.mark.parametrize("written", ["pièce", "Pièces", "piece", "unité", "unités", "pcs", " u "])
    def test_pieces_written_in_the_fridge_count_as_pieces(self, written: str) -> None:
        """Le Frigo laisse écrire l'unité : « 3 pièces » d'oignons se comptent comme « 3 oignons »."""
        card = pantry_card(
            [Need(ONION, None, Decimal(1), None)], [Stock(ONION, "Oignons", Decimal(3), written)]
        )

        assert card.lines == (PantryLine(ONION, "Oignons", "count", Decimal(3), Decimal(2)),)

    def test_cloves_written_in_the_plural_count_against_the_cloves_of_the_recipe(self) -> None:
        """« 3 gousses » au placard, « 3 gousses » d'une recette aux trois quarts : il en reste 1."""
        card = pantry_card(
            [Need(GARLIC, Decimal(12), Decimal("2.25"), "gousse")],
            [Stock(GARLIC, "Ail", Decimal(3), "gousses")],
        )

        assert card.lines == (PantryLine(GARLIC, "Ail", "count", Decimal(3), Decimal(1), "gousse"),)

    @pytest.mark.parametrize(
        ("needs", "stock"),
        [
            pytest.param(
                [Need(GARLIC, Decimal(12), Decimal(3), "gousse")],
                [Stock(GARLIC, "Ail", Decimal(3), None)],
                id="des gousses contre des têtes",
            ),
            pytest.param(
                [Need(GARLIC, Decimal(12), Decimal(3), "gousse"), Need(GARLIC, Decimal(5), None, None)],
                [Stock(GARLIC, "Ail", Decimal(3), "gousse")],
                id="une ligne en grammes",
            ),
            pytest.param(
                [Need(GARLIC, Decimal(12), Decimal(3), "gousse")],
                [Stock(GARLIC, "Ail", Decimal(3), "gousse"), Stock(GARLIC, "Ail", Decimal(1), "tête")],
                id="deux unités au placard",
            ),
        ],
    )
    def test_a_count_in_another_unit_is_left(self, needs: list[Need], stock: list[Stock]) -> None:
        assert pantry_card(needs, stock) == PantryCard((), uncountable=1)

    def test_a_mass_written_in_words_or_capitals_counts_in_grams(self) -> None:
        stock = [Stock(RICE, "Riz", Decimal("0.5"), "Kilos"), Stock(RICE, "Riz", Decimal(100), "grammes")]

        assert pantry_card([Need(RICE, Decimal(200), None, None)], stock).lines == (
            PantryLine(RICE, "Riz", "mass", Decimal(600), Decimal(400)),
        )

    def test_a_line_without_quantity_beside_a_counted_one_is_ignored(self) -> None:
        stock = [Stock(RICE, "Riz", Decimal(500), "g"), Stock(RICE, "Riz", None, None)]

        assert pantry_card([Need(RICE, Decimal(300), None, None)], stock).lines == (
            PantryLine(RICE, "Riz", "mass", Decimal(500), Decimal(200)),
        )

    def test_a_variant_of_the_food_is_counted_and_named_as_itself(self) -> None:
        """Le lait demi-écrémé du frigo compte pour le lait entier de la recette : la ligne le nomme, pour que
        le débit le retire."""
        stock = [Stock(WHOLE_MILK, "Lait demi-écrémé", Decimal("1.5"), "l", variant_id=SEMI_SKIMMED_MILK)]

        card = pantry_card([Need(WHOLE_MILK, Decimal(515), None, None, millilitres=Decimal(500))], stock)

        assert card == PantryCard(
            (
                PantryLine(
                    SEMI_SKIMMED_MILK, "Lait demi-écrémé", "mass", Decimal(1500), Decimal(1000), volume=True
                ),
            ),
            uncountable=0,
        )

    def test_the_food_itself_is_taken_before_a_variant(self) -> None:
        stock = [
            Stock(WHOLE_MILK, "Lait demi-écrémé", Decimal(1), "l", variant_id=SEMI_SKIMMED_MILK),
            Stock(WHOLE_MILK, "Lait entier", Decimal(1), "l"),
        ]

        card = pantry_card([Need(WHOLE_MILK, Decimal(515), None, None, millilitres=Decimal(500))], stock)

        assert card.lines == (
            PantryLine(WHOLE_MILK, "Lait entier", "mass", Decimal(1000), Decimal(500), volume=True),
        )

    def test_two_variants_of_the_food_are_left_to_the_cook(self) -> None:
        """Ni l'un ni l'autre n'est sûr d'avoir servi : la carte ne débite aucun des deux."""
        stock = [
            Stock(WHOLE_MILK, "Lait demi-écrémé", Decimal(1), "l", variant_id=SEMI_SKIMMED_MILK),
            Stock(WHOLE_MILK, "Lait écrémé", Decimal(1), "l", variant_id=SKIMMED_MILK),
        ]

        card = pantry_card([Need(WHOLE_MILK, Decimal(515), None, None, millilitres=Decimal(500))], stock)

        assert card == PantryCard((), uncountable=1)


class TestTheComparableUnit:
    @pytest.mark.parametrize(
        ("written", "unit"),
        [
            (None, None),
            ("", None),
            ("u", None),
            ("Pièces", None),
            ("unite", None),
            ("pc.", None),
            ("gousses", "gousse"),
            ("Pots", "pot"),
            ("Boîtes", "boîte"),
            ("boites", "boîte"),
            ("Bocaux", "bocal"),
            ("noix", "noix"),
            ("c. à s.", "c. à s"),
            ("G", "g"),
            ("kgs", "kg"),
            ("gramme", "g"),
            ("litres", "l"),
            ("centilitre", "cl"),
        ],
    )
    def test_a_unit_is_compared_in_lower_case_singular_and_by_its_symbol(
        self, written: str | None, unit: str | None
    ) -> None:
        assert comparable_unit(written) == unit


class TestTheDebits:
    CARD = PantryCard(
        (
            PantryLine(ONION, "Oignons", "count", Decimal(5), Decimal(2)),
            PantryLine(RICE, "Riz", "mass", Decimal(500), Decimal(500)),
            PantryLine(GARLIC, "Ail", "count", Decimal(3), Decimal(1), "gousse"),
        ),
        uncountable=0,
    )

    def test_what_the_session_took_is_consumed(self) -> None:
        assert debits(self.CARD, {}) == [
            Consume(ONION, "count", Decimal(3)),
            Consume(GARLIC, "count", Decimal(2), "gousse"),
        ]

    def test_a_correction_sets_what_remains(self) -> None:
        assert debits(self.CARD, {ONION: Decimal(4), RICE: Decimal(200), GARLIC: Decimal(0)}) == [
            SetTo(ONION, "count", Decimal(4)),
            SetTo(RICE, "mass", Decimal(200)),
            SetTo(GARLIC, "count", Decimal(0), "gousse"),
        ]

    def test_a_correction_for_a_food_off_the_card_is_refused(self) -> None:
        with pytest.raises(OffTheCard):
            debits(self.CARD, {SALT: Decimal(1)})

    def test_more_left_than_there_was_is_refused(self) -> None:
        # « Il en reste 6 » de 5 oignons : la carte ne retire rien, elle n'ajoute pas au placard.
        with pytest.raises(MoreThanThere):
            debits(self.CARD, {ONION: Decimal(6)})

    def test_all_that_there_was_can_be_left(self) -> None:
        assert debits(self.CARD, {ONION: Decimal(5)}) == [
            SetTo(ONION, "count", Decimal(5)),
            Consume(GARLIC, "count", Decimal(2), "gousse"),
        ]

    def test_a_debit_is_written_for_the_base(self) -> None:
        assert Consume(ONION, "count", Decimal(3)).as_json() == {
            "kind": "consume",
            "food_id": str(ONION),
            "measure": "count",
            "unit": None,
            "remove": "3",
        }
        assert SetTo(RICE, "mass", Decimal("12.5")).as_json() == {
            "kind": "set_to",
            "food_id": str(RICE),
            "measure": "mass",
            "unit": None,
            "remaining": "12.5",
        }
        assert Consume(GARLIC, "count", Decimal(2), "gousse").as_json()["unit"] == "gousse"

    def test_the_debit_of_a_line_to_confirm_names_the_line_not_a_food(self) -> None:
        assert SetTo(SALMON_LINE, "count", Decimal(1), to_confirm=True).as_json() == {
            "kind": "set_to",
            "ingredient_id": str(SALMON_LINE),
            "measure": "count",
            "unit": None,
            "remaining": "1",
        }
