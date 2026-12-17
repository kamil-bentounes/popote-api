"""Le brouillon d'un ticket lu (plan Cuisiner C8c) : rapprocher, douter, ramener les unités.

Aliments inventés.
"""

from uuid import uuid4

from popote_api.domain.receipt import Receipt, ReceiptLine
from popote_api.domain.receipt_draft import DraftContent, draft_of
from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood

MILK = IndexedFood(uuid4(), "Lait demi-écrémé", None)
RICE = IndexedFood(uuid4(), "Riz basmati", "cru")
INDEX = FoodIndex([MILK, RICE])
ON_THE_LIST = frozenset({f"food:{MILK.id}"})


def line(
    label: str, price_cents: int | None, quantity: float | None = None, unit: str | None = None
) -> ReceiptLine:
    return ReceiptLine(label=label, quantity=quantity, unit=unit, price_cents=price_cents)


def receipt(*lines: ReceiptLine, total_cents: int | None) -> Receipt:
    return Receipt(store="Épicerie du coin", lines=list(lines), total_cents=total_cents)


def test_une_ligne_sure_porte_son_aliment_et_la_ligne_de_la_liste_qui_l_attend() -> None:
    draft = draft_of(
        receipt(line("Lait demi-écrémé", 115), line("Riz basmati", 240), total_cents=355), INDEX, ON_THE_LIST
    )

    milk, rice = draft.lines
    assert (milk.food_id, milk.line_key, milk.needs_check) == (MILK.id, f"food:{MILK.id}", False)
    assert milk.confidence >= 0.8
    assert (rice.food_id, rice.line_key, rice.needs_check) == (RICE.id, None, False)
    assert draft.needs_check is False


def test_ce_dont_la_lecture_doute_est_a_verifier() -> None:
    draft = draft_of(
        receipt(line("Article divers", 300), line("Lait demi-écrémé", None), total_cents=300),
        INDEX,
        ON_THE_LIST,
    )

    unknown, unpriced = draft.lines
    assert (unknown.food_id, unknown.confidence, unknown.line_key) == (None, 0, None)
    assert unknown.needs_check
    assert (unpriced.food_id, unpriced.needs_check) == (MILK.id, True)


def test_un_total_qui_ne_tombe_pas_juste_rend_le_ticket_a_verifier() -> None:
    assert draft_of(receipt(line("Riz basmati", 240), total_cents=400), INDEX, ON_THE_LIST).needs_check
    assert draft_of(receipt(line("Riz basmati", 240), total_cents=None), INDEX, ON_THE_LIST).needs_check


def test_les_poids_et_les_volumes_prennent_l_unite_dont_le_prix_s_apprend() -> None:
    draft = draft_of(
        receipt(
            line("Riz basmati", 240, 1, " KG"),
            line("Jus de pomme", 199, 75, "cl"),
            line("Lait demi-écrémé", 115, 2, "brique"),
            total_cents=554,
        ),
        INDEX,
        ON_THE_LIST,
    )

    assert [(item.quantity, item.unit) for item in draft.lines] == [(1, "kg"), (0.75, "l"), (2, "brique")]


def test_le_brouillon_rend_le_ticket_que_la_personne_corrige() -> None:
    read = receipt(line("Riz basmati", 240, 1, "kg"), line("Article divers", -50), total_cents=190)
    draft = draft_of(read, INDEX, ON_THE_LIST)

    assert draft.receipt() == read
    assert DraftContent.model_validate(draft.model_dump(mode="json")) == draft


def test_le_poids_le_nombre_et_les_mentions_imprimes_n_empechent_pas_de_reconnaitre_l_aliment() -> None:
    eggplant = IndexedFood(uuid4(), "Aubergine, crue", None)
    egg = IndexedFood(uuid4(), "Oeuf, cru", None)
    oil = IndexedFood(uuid4(), "Huile d'olive vierge extra", None)
    butter = IndexedFood(uuid4(), "Beurre à 82% MG, doux", None)
    skimmed = IndexedFood(uuid4(), "Lait écrémé, UHT", None)
    half_skimmed = IndexedFood(uuid4(), "Lait demi-écrémé, UHT", None)
    index = FoodIndex([eggplant, egg, oil, butter, skimmed, half_skimmed])
    printed = [
        "AUBERGINE VRAC",
        "OEUFS PLEIN AIR X6",
        "HUILE OLIVE V.E. 1L",
        "BEURRE DOUX 250G",
        "LAIT 1/2 ECREME 6X1L",
    ]
    expected = [eggplant, egg, oil, butter, half_skimmed]
    on_the_list = frozenset(f"food:{food.id}" for food in expected)

    draft = draft_of(receipt(*(line(label, 100) for label in printed), total_cents=500), index, on_the_list)

    assert [item.label for item in draft.lines] == printed
    assert [(item.food_id, item.line_key, item.needs_check) for item in draft.lines] == [
        (food.id, f"food:{food.id}", False) for food in expected
    ]


def test_un_libelle_fait_seulement_d_un_poids_reste_a_verifier() -> None:
    draft = draft_of(receipt(line("1KG", 240), total_cents=240), INDEX, ON_THE_LIST)

    assert (draft.lines[0].label, draft.lines[0].food_id, draft.lines[0].needs_check) == ("1KG", None, True)
