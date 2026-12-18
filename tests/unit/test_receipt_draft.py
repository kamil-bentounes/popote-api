"""Le brouillon d'un ticket lu (plan Cuisiner C8c) : rapprocher, douter, ramener les unités.

Aliments inventés, sauf pour le ticket de la vérification, rejoué contre le référentiel CIQUAL du dépôt.
"""

import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest

from popote_api.domain.receipt import Receipt, ReceiptLine
from popote_api.domain.receipt_draft import DraftContent, draft_of
from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood, recognize
from popote_api.domain.recipes.ingredient_line import read_line

MILK = IndexedFood(uuid4(), "Lait demi-écrémé", None)
RICE = IndexedFood(uuid4(), "Riz basmati", "cru")
INDEX = FoodIndex([MILK, RICE])
ON_THE_LIST = {f"food:{MILK.id}": "Lait demi-écrémé"}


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
    on_the_list = {f"food:{food.id}": food.name for food in expected}

    draft = draft_of(receipt(*(line(label, 100) for label in printed), total_cents=500), index, on_the_list)

    assert [item.label for item in draft.lines] == printed
    assert [(item.food_id, item.line_key, item.needs_check) for item in draft.lines] == [
        (food.id, f"food:{food.id}", False) for food in expected
    ]


def test_un_libelle_fait_seulement_d_un_poids_reste_a_verifier() -> None:
    draft = draft_of(receipt(line("1KG", 240), total_cents=240), INDEX, ON_THE_LIST)

    assert (draft.lines[0].label, draft.lines[0].food_id, draft.lines[0].needs_check) == ("1KG", None, True)


def test_une_remise_de_fidelite_garde_le_ticket_juste() -> None:
    read = receipt(
        line("BEURRE DOUX", 259),
        line("CAROTTES 1KG", 149),
        line("REMISE CARTE FIDELITE", -200),
        line("AVANTAGE FIDELITE -10% LAIT", -50),
        total_cents=158,
    )

    draft = draft_of(read, INDEX, ON_THE_LIST)

    assert [(item.label, item.price_cents) for item in draft.lines][2:] == [("Remise", -200), ("Remise", -50)]
    assert draft.needs_check is False


def test_parmi_les_aliments_surs_la_ligne_prend_celui_que_la_liste_attend() -> None:
    raw = IndexedFood(uuid4(), "Haricot vert, cru", None)
    cooked = IndexedFood(uuid4(), "Haricot vert, cuit", None)
    index = FoodIndex([raw, cooked])

    for on_the_list in (raw, cooked):
        draft = draft_of(
            receipt(line("HARICOTS VERTS", 300), total_cents=300),
            index,
            {f"food:{on_the_list.id}": "Haricots verts"},
        )
        assert (draft.lines[0].food_id, draft.lines[0].line_key) == (on_the_list.id, f"food:{on_the_list.id}")


def test_un_aliment_de_la_liste_dont_la_lecture_doute_ne_passe_pas_devant() -> None:
    pate = IndexedFood(uuid4(), "Pâté de campagne", None)
    draft = draft_of(
        receipt(line("PATE PIZZA", 300), total_cents=300), FoodIndex([pate]), {f"food:{pate.id}": "Pâté"}
    )

    assert (draft.lines[0].food_id, draft.lines[0].line_key, draft.lines[0].needs_check) == (None, None, True)


# Vérification finale (verif-banc, tour 4) : la liste portait « Steak haché », « Farine » et « Crème fraîche
# fluide 25 cl », écrits à la main (clés `label:`) ; aucune ligne du ticket ne s'y rapprochait, même renommée.
def test_une_ligne_ecrite_a_la_main_sur_la_liste_se_rapproche_par_son_nom() -> None:
    on_the_list = {
        "label:steak haché": "Steak haché",
        "label:farine": "Farine",
        "label:crème fraîche fluide 25 cl": "Crème fraîche fluide 25 cl",
        "label:lait": "Lait",
    }
    draft = draft_of(
        receipt(
            line("STEAK HACHE 5% X2", 589),
            line("FARINE T55 1KG", 95),
            line("CREME FRAICHE FLUIDE 25CL", 139),
            line("Crème fraîche fluide", 139),
            line("LAIT DE COCO", 189),
            total_cents=1151,
        ),
        INDEX,
        on_the_list,
    )

    assert [(item.line_key, item.needs_check) for item in draft.lines] == [
        ("label:steak haché", False),
        ("label:farine", False),
        ("label:crème fraîche fluide 25 cl", False),
        ("label:crème fraîche fluide 25 cl", False),
        (None, True),
    ]


def test_la_ligne_de_l_aliment_passe_avant_celle_du_meme_nom() -> None:
    draft = draft_of(
        receipt(line("Lait demi-écrémé", 115), line("Riz basmati", 240, 1, "kg"), total_cents=355),
        INDEX,
        {"label:lait demi-écrémé": "Lait demi-écrémé", f"food:{MILK.id}": "Lait", "label:riz": "Riz basmati"},
    )

    assert [(item.food_id, item.line_key) for item in draft.lines] == [
        (MILK.id, f"food:{MILK.id}"),
        (RICE.id, "label:riz"),
    ]


@pytest.fixture(scope="module")
def ciqual() -> FoodIndex:
    foods = json.loads(
        (Path(__file__).resolve().parents[2] / "seed" / "ciqual.json").read_text(encoding="utf-8")
    )
    return FoodIndex(
        IndexedFood(uuid5(NAMESPACE_URL, f"ciqual:{food['code']}"), food["nom"], food["etat"])
        for food in foods
    )


# Vérification du 18/12 : le ticket « Marché Plus » contre une liste faite de ces lignes de recette ; cinq
# lignes sur sept restaient « à vérifier », ou tombaient sur un autre aliment que celui de la liste.
@pytest.mark.parametrize(
    ("printed", "listed"),
    [
        ("HARICOTS VERTS EXTRA FINS 500G", "400 g de haricots verts"),
        ("HARICOTS VERTS TRÈS FINS", "400 g de haricots verts"),
        ("POIS CHICHES BTE 4/4", "1 boîte de pois chiches"),
        ("PETITS POIS BTE 1/2", "1 boîte de petits pois"),
        ("LAIT 1/2 ECREME", "50 cl de lait demi-écrémé"),
        ("TAHIN", "2 c. à soupe de tahin"),
        ("Tahin", "2 c. à soupe de tahin"),
        ("CHOCOLAT NOIR DESSERT", "100 g de chocolat noir"),
        ("PAVE SAUMON", "4 pavés de saumon, la peau retirée"),
        ("Pavés de saumon", "4 pavés de saumon, la peau retirée"),
        ("PDT 2.5KG", "1 kg de pommes de terre"),
        ("COQUILLETTES 500G", "250 g de coquillettes"),
        ("PATES COQUILLETTES", "250 g de coquillettes"),
        ("PENNE RIGATE", "250 g de penne"),
    ],
)
def test_le_ticket_reconnait_sur_la_liste_l_aliment_qu_elle_attend(
    ciqual: FoodIndex, printed: str, listed: str
) -> None:
    written = read_line(listed)
    recognized = recognize(written.name, ciqual, written.forms)
    assert recognized is not None
    # La liste garde l'aliment que la personne a confirmé, le premier proposé.
    expected = recognized.candidates[0]

    draft = draft_of(
        receipt(line(printed, 300), total_cents=300), ciqual, {f"food:{expected.food_id}": written.name}
    )

    assert (draft.lines[0].food_id, draft.lines[0].line_key, draft.lines[0].needs_check) == (
        expected.food_id,
        f"food:{expected.food_id}",
        False,
    ), expected.name
