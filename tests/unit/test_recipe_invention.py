"""Ce que le serveur vérifie d'une recette inventée avant de la montrer (spec Cuisiner § 8.5, § 4.7) : pur."""

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from popote_api.domain.allergens import Allergen, AllergenContent
from popote_api.domain.recipes.durations import StepNature
from popote_api.domain.recipes.invention import (
    Held,
    HouseholdLimits,
    InventedLine,
    InventedStep,
    Invention,
    NotHeld,
    Scope,
    Stocked,
    Why,
    judge,
    missing_from_pantry,
    stocked_grams,
)
from popote_api.domain.recipes.nutrition import Amount, ServingValues, UnknownValues
from popote_api.domain.recipes.quantity import Food, HouseholdWeights, LineState

SPINACH = Food(UUID(int=1), "légumes")
HAM = Food(UUID(int=2), "charcuteries")
CREAM = Food(UUID(int=3), "crèmes")
GRUYERE = Food(UUID(int=4), "fromages")
PEANUT = Food(UUID(int=5), "fruits à coque")
SALT = Food(UUID(int=6), "sels")
PEPPER = Food(UUID(int=7), "épices")
WATER = Food(UUID(int=8), "eaux")
FLOUR = Food(UUID(int=9), "farines")

NOTHING = AllergenContent(frozenset(), frozenset())
ALLERGENS: Mapping[UUID, AllergenContent] = {
    food.id: NOTHING for food in (SPINACH, HAM, CREAM, GRUYERE, SALT, PEPPER, WATER, FLOUR)
} | {
    PEANUT.id: AllergenContent(frozenset({Allergen.PEANUT}), frozenset()),
    CREAM.id: AllergenContent(frozenset({Allergen.MILK}), frozenset()),
    GRUYERE.id: AllergenContent(frozenset({Allergen.MILK}), frozenset()),
}


def _amount(value: str) -> Amount:
    return Amount(Decimal(value), Decimal(value), Decimal(value))


def _values(kcal: str = "460", grams: str = "350") -> ServingValues:
    return ServingValues(
        kcal=_amount(kcal),
        protein_g=_amount("31"),
        fiber_g=_amount("4"),
        carb_g=_amount("12"),
        fat_g=_amount("30"),
        salt_g=_amount("1.8"),
        grams=_amount(grams),
    )


def _line(
    food: Food | None,
    state: LineState = LineState.RECOGNIZED,
    text: str = "200 g d'un aliment",
    grams: str | None = None,
) -> InventedLine:
    return InventedLine(food, state, text, None if grams is None else Decimal(grams))


STEP = InventedStep(StepNature.HANDS, 10, "Mélanger 10 min.")
GRATIN = Invention(
    lines=(_line(SPINACH), _line(HAM), _line(CREAM), _line(GRUYERE), _line(SALT, LineState.SEASONING)),
    steps=(STEP, InventedStep(StepNature.ALONE, 25, "Enfourner 25 min.")),
    values=_values(),
)


def _household(
    pantry: tuple[Food, ...] = (SPINACH, HAM, CREAM, GRUYERE),
    allergies: frozenset[Allergen] = frozenset(),
    allergens: Mapping[UUID, AllergenContent] = ALLERGENS,
    held: Mapping[Food, str] | None = None,
) -> HouseholdLimits:
    """`held` : les grammes que le stock tient de ces aliments ; des autres, la quantité n'est pas dite."""
    grams = {food.id: Decimal(value) for food, value in (held or {}).items()}
    return HouseholdLimits({food.id: grams.get(food.id) for food in pantry}, allergies, allergens)


def test_tout_au_frigo_tient_et_n_a_rien_a_acheter() -> None:
    assert judge(GRATIN, Scope.FRIDGE, _household()) == Held(to_buy=())


def test_avec_le_frigo_seul_un_ingredient_absent_ne_tient_pas_et_se_nomme() -> None:
    household = _household(pantry=(SPINACH, HAM, CREAM))
    assert judge(GRATIN, Scope.FRIDGE, household) == NotHeld(Why.NEEDS_INGREDIENT, GRUYERE.id)


def test_le_sel_les_epices_les_herbes_et_l_eau_sont_toujours_a_portee() -> None:
    invention = replace(
        GRATIN,
        lines=(
            _line(SPINACH),
            _line(SALT, LineState.SEASONING),
            _line(PEPPER, LineState.SEASONING),
            _line(Food(uuid4(), "herbes"), LineState.SEASONING),
            _line(WATER),
        ),
    )
    assert judge(invention, Scope.FRIDGE, _household(pantry=(SPINACH,))) == Held(to_buy=())


def test_une_pincee_d_un_aliment_du_marche_n_echappe_pas_au_frigo() -> None:
    invention = replace(GRATIN, lines=(_line(SPINACH), _line(GRUYERE, LineState.SEASONING)))
    household = _household(pantry=(SPINACH,))
    assert judge(invention, Scope.FRIDGE, household) == NotHeld(Why.NEEDS_INGREDIENT, GRUYERE.id)


def test_plus_trois_accepte_trois_courses_et_les_rend_dans_l_ordre_sans_doublon() -> None:
    invention = replace(GRATIN, lines=(*GRATIN.lines, _line(CREAM)))
    household = _household(pantry=(SPINACH,))
    assert judge(invention, Scope.PLUS3, household) == Held(to_buy=(HAM.id, CREAM.id, GRUYERE.id))


def test_plus_trois_refuse_une_quatrieme_course_et_nomme_la_premiere() -> None:
    invention = replace(GRATIN, lines=(*GRATIN.lines, _line(FLOUR)))
    household = _household(pantry=(SPINACH,))
    assert judge(invention, Scope.PLUS3, household) == NotHeld(Why.NEEDS_INGREDIENT, HAM.id)


# Spec § 8.5 : « ce qui n'est pas tenu est dit ». Une envie qui nomme ce que le périmètre n'a pas ne se tient
# pas par un autre plat : le refus le nomme, sans reprise.
def test_avec_le_frigo_seul_l_aliment_absent_que_l_envie_nomme_refuse_sans_reprise() -> None:
    household = _household(pantry=(SPINACH, HAM, CREAM))
    invention = replace(GRATIN, lines=(_line(SPINACH), _line(CREAM), _line(GRUYERE), _line(HAM)))
    verdict = judge(replace(invention, wished=(HAM.id, GRUYERE.id)), Scope.FRIDGE, household)
    assert verdict == NotHeld(Why.NEEDS_INGREDIENT, GRUYERE.id, wished=True)


def test_l_aliment_que_l_envie_nomme_et_que_le_frigo_a_reprend_avec_ce_qui_manque_d_autre() -> None:
    household = _household(pantry=(SPINACH, HAM, CREAM))
    verdict = judge(replace(GRATIN, wished=(HAM.id,)), Scope.FRIDGE, household)
    assert verdict == NotHeld(Why.NEEDS_INGREDIENT, GRUYERE.id)


def test_avec_trois_courses_l_aliment_que_l_envie_nomme_en_est_une_et_la_reprise_nomme_une_autre() -> None:
    invention = replace(GRATIN, lines=(*GRATIN.lines, _line(FLOUR)), wished=(HAM.id,))
    household = _household(pantry=(SPINACH,))
    assert judge(invention, Scope.PLUS3, household) == NotHeld(Why.NEEDS_INGREDIENT, CREAM.id)


def test_libre_tient_sans_rien_au_frigo_et_dit_tout_ce_qu_il_faut_acheter() -> None:
    verdict = judge(GRATIN, Scope.FREE, _household(pantry=()))
    assert verdict == Held(to_buy=(SPINACH.id, HAM.id, CREAM.id, GRUYERE.id))


def test_ce_qu_il_faut_acheter_se_relit_sans_juger_dans_l_ordre_sans_doublon_ni_ce_qui_est_a_portee() -> None:
    lines = [_line(food) for food in (SPINACH, SALT, GRUYERE, WATER, HAM, GRUYERE)] + [_line(None)]
    assert missing_from_pantry(lines, {SPINACH.id: None}) == (GRUYERE.id, HAM.id)


# Le frigo a 300 g de pommes de terre et 25 g de fromage, la recette en demande 800 g et 200 g : « tout ce
# qu'il faut » était faux (défaut P2C-2).
POTATOES = replace(
    GRATIN,
    lines=(_line(SPINACH, grams="800"), _line(GRUYERE, grams="200"), _line(SALT, LineState.SEASONING)),
)


def test_avec_le_frigo_seul_un_aliment_qu_il_n_a_pas_en_quantite_ne_tient_pas_et_se_nomme() -> None:
    household = _household(pantry=(SPINACH, GRUYERE), held={SPINACH: "300", GRUYERE: "25"})
    assert judge(POTATOES, Scope.FRIDGE, household) == NotHeld(Why.NEEDS_INGREDIENT, SPINACH.id)


def test_avec_trois_courses_ce_qui_manque_en_quantite_est_a_acheter() -> None:
    household = _household(pantry=(SPINACH, GRUYERE), held={GRUYERE: "25"})
    assert judge(POTATOES, Scope.PLUS3, household) == Held(to_buy=(GRUYERE.id,))


def test_les_lignes_d_un_meme_aliment_s_ajoutent_et_juste_assez_suffit() -> None:
    invention = replace(GRATIN, lines=(_line(SPINACH, grams="200"), _line(SPINACH, grams="100")))
    assert judge(invention, Scope.FRIDGE, _household(held={SPINACH: "300"})) == Held(to_buy=())
    assert judge(invention, Scope.FRIDGE, _household(held={SPINACH: "299"})) == NotHeld(
        Why.NEEDS_INGREDIENT, SPINACH.id
    )


def test_une_quantite_que_le_stock_ne_dit_pas_suffit_toujours() -> None:
    assert judge(POTATOES, Scope.FRIDGE, _household(pantry=(SPINACH, GRUYERE))) == Held(to_buy=())


def test_une_pincee_d_un_aliment_du_marche_demande_qu_il_soit_la_pas_combien() -> None:
    invention = replace(GRATIN, lines=(_line(SPINACH, grams="100"), _line(GRUYERE, LineState.SEASONING)))
    household = _household(pantry=(SPINACH, GRUYERE), held={SPINACH: "100", GRUYERE: "1"})
    assert judge(invention, Scope.FRIDGE, household) == Held(to_buy=())


POTATO = Food(UUID(int=15), "pommes de terre et autres tubercules", Decimal("0.5"), Decimal("150"))


@pytest.mark.parametrize(
    ("stock", "weights", "grams"),
    [
        ((Stocked(Decimal(300), "g"), Stocked(Decimal(200), "g")), HouseholdWeights(), "500"),
        ((Stocked(Decimal(100), "ml"),), HouseholdWeights(), "50"),
        ((Stocked(Decimal(2), "u"),), HouseholdWeights(piece_grams={POTATO.id: Decimal(120)}), "240"),
        ((Stocked(Decimal(2), None),), HouseholdWeights(), "330"),
        ((Stocked(Decimal(2), "pièces"),), HouseholdWeights(), "330"),
        ((), HouseholdWeights(), "0"),
    ],
    ids=[
        "grammes ajoutés",
        "volume par la densité",
        "pièce pesée par le foyer",
        "pièce de référence",
        "pièces écrites au Frigo",
        "rien",
    ],
)
def test_le_stock_d_un_aliment_se_pese_au_plus_haut(
    stock: tuple[Stocked, ...], weights: HouseholdWeights, grams: str
) -> None:
    assert stocked_grams(stock, POTATO, weights) == Decimal(grams)


@pytest.mark.parametrize(
    "stock",
    [
        (Stocked(Decimal(300), "g"), Stocked(None, None)),
        (Stocked(Decimal(1), "ml"),),
        (Stocked(Decimal(1), "botte"),),
    ],
    ids=["une ligne sans quantité", "un volume sans densité", "une unité qui ne se pèse pas"],
)
def test_un_stock_qui_ne_se_pese_pas_entier_ne_dit_pas_de_quantite(stock: tuple[Stocked, ...]) -> None:
    assert stocked_grams(stock, SPINACH, HouseholdWeights()) is None


def test_un_allergene_du_foyer_ne_tient_jamais_meme_en_libre() -> None:
    invention = replace(GRATIN, lines=(*GRATIN.lines, _line(PEANUT)))
    household = _household(pantry=(), allergies=frozenset({Allergen.PEANUT}))
    assert judge(invention, Scope.FREE, household) == NotHeld(Why.ALLERGEN, PEANUT.id)


def test_un_allergene_dans_un_assaisonnement_compte_aussi() -> None:
    invention = replace(GRATIN, lines=(_line(SPINACH), _line(PEANUT, LineState.SEASONING)))
    household = _household(allergies=frozenset({Allergen.PEANUT}))
    assert judge(invention, Scope.FREE, household) == NotHeld(Why.ALLERGEN, PEANUT.id)


def test_un_aliment_dont_on_ne_sait_pas_ce_qu_il_contient_ne_tient_pas_avec_une_allergie() -> None:
    unknown = Food(uuid4(), "plats composés")
    invention = replace(GRATIN, lines=(_line(SPINACH), _line(unknown)))
    household = _household(allergies=frozenset({Allergen.MILK}))
    assert judge(invention, Scope.FREE, household) == NotHeld(Why.ALLERGEN, unknown.id)


def test_un_allergene_qu_on_ne_peut_pas_exclure_ne_tient_pas() -> None:
    sauce = Food(uuid4(), "sauces")
    allergens = {**ALLERGENS, sauce.id: AllergenContent(frozenset(), frozenset({Allergen.MUSTARD}))}
    invention = replace(GRATIN, lines=(_line(SPINACH), _line(sauce)))
    household = _household(allergies=frozenset({Allergen.MUSTARD}), allergens=allergens)
    assert judge(invention, Scope.FREE, household) == NotHeld(Why.ALLERGEN, sauce.id)


MILK = Food(UUID(int=10), "laits")
CAKE = Food(UUID(int=11), "gâteaux et pâtisseries")
SOY_SAUCE = Food(UUID(int=12), "sauces")
MUSSEL = Food(UUID(int=13), "mollusques et crustacés crus")
COMPOSITE = AllergenContent(frozenset(), frozenset(Allergen))
NAMED_ALLERGENS: Mapping[UUID, AllergenContent] = {
    **ALLERGENS,
    MILK.id: AllergenContent(frozenset({Allergen.MILK}), frozenset()),
    CAKE.id: COMPOSITE,
    SOY_SAUCE.id: AllergenContent(frozenset({Allergen.SOY}), frozenset(Allergen) - {Allergen.SOY}),
    MUSSEL.id: AllergenContent(frozenset({Allergen.MOLLUSC}), frozenset({Allergen.SHELLFISH})),
}
WITHOUT_DAIRY = replace(GRATIN, lines=(_line(SPINACH), _line(HAM), _line(SALT, LineState.SEASONING)))


def _named(*foods: Food) -> Invention:
    return replace(WITHOUT_DAIRY, named=tuple(food.id for food in foods))


def test_un_allergene_qu_une_etape_ou_le_titre_nomme_sans_ligne_ne_tient_pas() -> None:
    household = _household(allergies=frozenset({Allergen.MILK}), allergens=NAMED_ALLERGENS)
    assert judge(_named(MILK), Scope.FREE, household) == NotHeld(Why.ALLERGEN, MILK.id)


def test_un_aliment_simple_nomme_se_juge_comme_une_ligne_meme_inverifiable() -> None:
    household = _household(allergies=frozenset({Allergen.SHELLFISH}), allergens=NAMED_ALLERGENS)
    assert judge(_named(MUSSEL), Scope.FREE, household) == NotHeld(Why.ALLERGEN, MUSSEL.id)


def test_un_aliment_nomme_dont_on_ne_sait_rien_ne_tient_pas() -> None:
    unknown = Food(uuid4(), "plats composés")
    household = _household(allergies=frozenset({Allergen.MILK}), allergens=NAMED_ALLERGENS)
    assert judge(_named(unknown), Scope.FREE, household) == NotHeld(Why.ALLERGEN, unknown.id)


# « Démoulez le gâteau » nomme le plat qu'on fait, dont les lignes disent la composition : ce qu'on ne peut
# pas exclure d'un gâteau moyen ne refuse pas, ce qu'une sauce soja contient sûrement, si.
def test_un_plat_compose_nomme_ne_refuse_que_ce_qu_il_contient_surement() -> None:
    household = _household(allergies=frozenset({Allergen.SOY, Allergen.MILK}), allergens=NAMED_ALLERGENS)
    assert judge(_named(CAKE), Scope.FREE, household) == Held(to_buy=())
    assert judge(_named(CAKE, SOY_SAUCE), Scope.FREE, household) == NotHeld(Why.ALLERGEN, SOY_SAUCE.id)


def test_une_ligne_qui_contient_l_allergene_est_nommee_avant_le_texte() -> None:
    household = _household(allergies=frozenset({Allergen.MILK}), allergens=NAMED_ALLERGENS)
    assert judge(replace(GRATIN, named=(MILK.id,)), Scope.FREE, household) == NotHeld(Why.ALLERGEN, CREAM.id)


def test_un_aliment_nomme_n_est_ni_une_course_ni_un_ingredient_du_frigo() -> None:
    household = _household(pantry=(SPINACH, HAM), allergens=NAMED_ALLERGENS)
    assert judge(_named(MILK), Scope.FRIDGE, household) == Held(to_buy=())


def test_sans_allergie_dite_le_lait_passe() -> None:
    assert judge(GRATIN, Scope.FREE, _household()) == Held(to_buy=())


def test_l_allergene_passe_avant_le_frigo() -> None:
    household = _household(pantry=(), allergies=frozenset({Allergen.MILK}))
    assert judge(GRATIN, Scope.FRIDGE, household) == NotHeld(Why.ALLERGEN, CREAM.id)


LARDONS = Food(UUID(int=14), "charcuteries et assimilés")


def _vegetarian(household: HouseholdLimits, *flesh: Food) -> HouseholdLimits:
    return replace(household, vegetarian=True, flesh=frozenset(food.id for food in flesh))


def test_un_foyer_vegetarien_refuse_une_ligne_de_viande_et_la_nomme() -> None:
    assert judge(GRATIN, Scope.FREE, _vegetarian(_household(), HAM)) == NotHeld(Why.DIET, HAM.id)


def test_un_foyer_vegetarien_refuse_la_viande_qu_une_etape_nomme_sans_ligne() -> None:
    vegetarian = replace(GRATIN, lines=(_line(SPINACH), _line(GRUYERE)), named=(LARDONS.id,))
    assert judge(vegetarian, Scope.FREE, _vegetarian(_household(), LARDONS)) == NotHeld(Why.DIET, LARDONS.id)


def test_la_ligne_de_viande_est_nommee_avant_celle_que_le_texte_nomme() -> None:
    invention = replace(GRATIN, named=(LARDONS.id,))
    assert judge(invention, Scope.FREE, _vegetarian(_household(), LARDONS, HAM)) == NotHeld(Why.DIET, HAM.id)


def test_sans_foyer_vegetarien_la_viande_passe() -> None:
    household = replace(_household(), flesh=frozenset({HAM.id}))
    assert judge(GRATIN, Scope.FREE, household) == Held(to_buy=())


def test_l_allergene_passe_avant_le_regime_et_le_regime_avant_le_frigo() -> None:
    allergic = _household(allergies=frozenset({Allergen.MILK}))
    assert judge(GRATIN, Scope.FREE, _vegetarian(allergic, HAM)) == NotHeld(Why.ALLERGEN, CREAM.id)
    assert judge(GRATIN, Scope.FRIDGE, _vegetarian(_household(pantry=()), HAM)) == NotHeld(Why.DIET, HAM.id)


@pytest.mark.parametrize(
    "state", [LineState.TO_CONFIRM, LineState.HOW_MUCH, LineState.NO_QUANTITY, LineState.NOT_RECOGNIZED]
)
def test_une_ligne_que_le_serveur_ne_peut_pas_peser_ou_reconnaitre_est_incomplete(state: LineState) -> None:
    invention = replace(GRATIN, lines=(_line(SPINACH), _line(PEANUT, state, "4 cacahuètes")))
    household = _household(allergies=frozenset({Allergen.PEANUT}))
    assert judge(invention, Scope.FREE, household) == NotHeld(Why.INCOMPLETE, unread="4 cacahuètes")


def test_une_ligne_sans_aliment_est_incomplete() -> None:
    invention = replace(GRATIN, lines=(_line(SPINACH), _line(None, LineState.SEASONING, "1 brin de zorglub")))
    assert judge(invention, Scope.FREE, _household()) == NotHeld(Why.INCOMPLETE, unread="1 brin de zorglub")


@pytest.mark.parametrize(
    "step",
    [InventedStep(None, 10, "Zorgluber 10 min."), InventedStep(StepNature.WATCH, None, "Zorgluber.")],
    ids=["sans nature", "sans durée"],
)
def test_une_etape_sans_nature_ou_sans_duree_est_incomplete(step: InventedStep) -> None:
    invention = replace(GRATIN, steps=(STEP, step))
    assert judge(invention, Scope.FREE, _household()) == NotHeld(Why.INCOMPLETE, unread=step.text)


def test_l_incomplet_cite_la_premiere_ligne_non_lue_avant_les_etapes() -> None:
    invention = replace(
        GRATIN,
        lines=(
            _line(SPINACH, LineState.HOW_MUCH, "4 pommes"),
            _line(None, LineState.NOT_RECOGNIZED, "du zorglub"),
        ),
        steps=(InventedStep(StepNature.HANDS, None, "Disperser."),),
    )
    assert judge(invention, Scope.FREE, _household()) == NotHeld(Why.INCOMPLETE, unread="4 pommes")


@pytest.mark.parametrize(
    "invention",
    [
        replace(GRATIN, lines=()),
        replace(GRATIN, steps=()),
        replace(GRATIN, values=None),
        replace(GRATIN, values=UnknownValues(LineState.NOT_RECOGNIZED, 1)),
    ],
    ids=["sans ingrédient", "sans étape", "sans parts sûres", "valeurs inconnues"],
)
def test_sans_ingredient_sans_etape_ou_sans_valeurs_calculees_est_incomplete(invention: Invention) -> None:
    assert judge(invention, Scope.FREE, _household()) == NotHeld(Why.INCOMPLETE)


@pytest.mark.parametrize(
    ("kcal", "grams"),
    [("99", "350"), ("1801", "350"), ("460", "79"), ("460", "1201")],
    ids=["trop peu d'énergie", "trop d'énergie", "part trop légère", "part trop lourde"],
)
def test_une_part_hors_des_bornes_du_serveur_est_invraisemblable(kcal: str, grams: str) -> None:
    invention = replace(GRATIN, values=_values(kcal=kcal, grams=grams))
    assert judge(invention, Scope.FREE, _household()) == NotHeld(Why.IMPLAUSIBLE)


@pytest.mark.parametrize(("kcal", "grams"), [("100", "80"), ("1800", "1200")])
def test_les_bornes_elles_memes_tiennent(kcal: str, grams: str) -> None:
    invention = replace(GRATIN, values=_values(kcal=kcal, grams=grams))
    assert judge(invention, Scope.FREE, _household()) == Held(to_buy=())


def test_le_frigo_passe_avant_l_invraisemblable() -> None:
    invention = replace(GRATIN, values=_values(kcal="3000"))
    household = _household(pantry=(SPINACH, HAM, CREAM))
    assert judge(invention, Scope.FRIDGE, household) == NotHeld(Why.NEEDS_INGREDIENT, GRUYERE.id)
