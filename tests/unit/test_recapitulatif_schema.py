"""Le récapitulatif de « Ranger » (W18a, S10) : le brouillon du modèle est fermé et borné, le serveur décide
du reste (« connu », le stock d'avant, les quantités écartées, la coupe à 30 lignes)."""

from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from popote_api.schemas.recapitulatif import (
    RECAP_ITEMS_MAX,
    KnownProduct,
    Matches,
    PhotoDraft,
    RecapDraft,
    StockLine,
    StockPhotoRecap,
    StockRecap,
    photo_recap_of,
    recap_of,
)

NOTHING = Matches(products={}, stock={})


def dish(**fields: Any) -> dict[str, Any]:
    return {
        "type": "dish",
        "label": "Lasagnes",
        "parts": 4,
        "place": "fridge",
        "kcal_per_part": 650,
        "protein_per_part": 32.0,
    } | fields


def product(**fields: Any) -> dict[str, Any]:
    return {"type": "product", "name": "Yaourts", "quantity": 4, "unit": "pot", "place": "fridge"} | fields


def stock_change(**fields: Any) -> dict[str, Any]:
    after = {"quantity": 200, "unit": "g"}
    return {"type": "stock_change", "name": "Café", "place": "pantry", "after": after} | fields


def recap(*items: dict[str, Any], matches: Matches = NOTHING) -> dict[str, Any]:
    return recap_of(RecapDraft.model_validate({"items": list(items)}), matches).model_dump(mode="json")


def refused(item: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RecapDraft.model_validate({"items": [item]})


def test_au_dela_de_30_lignes_le_recapitulatif_garde_les_30_premieres_et_le_dit() -> None:
    draft = RecapDraft.model_validate({"items": [product(name=f"Produit {n}") for n in range(31)]})

    result = recap_of(draft, NOTHING)

    assert [item.name for item in result.items] == [f"Produit {n}" for n in range(30)]  # type: ignore[union-attr]
    assert result.warnings == ["truncated"]


def test_30_lignes_passent_sans_avertissement() -> None:
    result = recap(*[product(name=f"Produit {n}") for n in range(RECAP_ITEMS_MAX)])

    assert len(result["items"]) == 30
    assert result["warnings"] == []


def test_le_recapitulatif_refuse_31_lignes() -> None:
    line = recap(product())["items"][0]

    with pytest.raises(ValidationError):
        StockRecap.model_validate({"understood": True, "items": [line] * 31, "warnings": ["truncated"]})


@pytest.mark.parametrize(
    "item",
    [
        dish(label="L" * 81),
        product(name="P" * 81),
        stock_change(name="C" * 81),
        dish(label=" \x00 "),
        dish(kcal_per_part=5001),
        dish(kcal_per_part=-1),
        dish(protein_per_part=500.1),
        dish(parts=0),
        dish(parts=51),
        dish(place="pantry"),
        product(place="cellar"),
        product(unit="u" * 21),
        product(colour="red"),
        product(values="known"),
        stock_change(product_id=str(uuid4())),
        stock_change(before={"quantity": 500, "unit": "g"}),
        {"type": "recipe", "name": "Tarte"},
    ],
    ids=[
        "label-81",
        "nom-81",
        "changement-81",
        "label-vide",
        "kcal-5001",
        "kcal-negatives",
        "proteines-500.1",
        "zero-part",
        "51-parts",
        "plat-au-placard",
        "lieu-inconnu",
        "unite-21",
        "cle-inconnue",
        "connu-declare-par-le-modele",
        "produit-designe-par-le-modele",
        "avant-donne-par-le-modele",
        "type-inconnu",
    ],
)
def test_le_brouillon_du_modele_est_ferme_et_borne(item: dict[str, Any]) -> None:
    refused(item)


def test_les_bornes_elles_memes_passent() -> None:
    result = recap(
        dish(label="L" * 80, parts=50, kcal_per_part=5000, protein_per_part=500), product(quantity=1000)
    )

    assert [item["type"] for item in result["items"]] == ["dish", "product"]
    assert result["items"][1]["quantity"] == 1000


def test_un_nom_perd_ses_caracteres_de_controle_et_ses_blancs_du_bord() -> None:
    assert recap(product(name="  Pâtes\x07 "))["items"][0]["name"] == "Pâtes"


@pytest.mark.parametrize("quantity", [1001, 0, -2, 0.05, None])
def test_une_quantite_hors_bornes_est_ecartee_et_la_ligne_demande_combien(quantity: float | None) -> None:
    line = recap(product(quantity=quantity))["items"][0]

    assert line["quantity"] is None
    assert line["unit"] == "pot"


def test_une_quantite_se_garde_au_millieme() -> None:
    assert recap(product(quantity=0.33333))["items"][0]["quantity"] == 0.333


def test_le_recapitulatif_refuse_une_quantite_de_1001() -> None:
    line = recap(product())["items"][0] | {"quantity": 1001}

    with pytest.raises(ValidationError):
        StockRecap.model_validate({"understood": True, "items": [line], "warnings": []})


def test_connu_seulement_si_le_serveur_trouve_le_produit_dans_nos_produits() -> None:
    matches = Matches(products={"Yaourts": KnownProduct(kcal=120, protein=4.2)}, stock={})

    known, unknown = recap(product(), product(name="Kéfir"), matches=matches)["items"]

    assert known["values"] == "known"
    assert unknown["values"] == "none"


def test_un_plat_inconnu_garde_les_valeurs_estimees_du_modele() -> None:
    line = recap(dish(protein_per_part=32.04))["items"][0]

    assert (line["values"], line["kcal_per_part"], line["protein_per_part"]) == ("estimated", 650, 32.0)


def test_un_plat_connu_prend_les_valeurs_de_nos_produits_pas_celles_du_modele() -> None:
    matches = Matches(products={"Lasagnes": KnownProduct(kcal=540, protein=27.5)}, stock={})

    line = recap(dish(kcal_per_part=4000, protein_per_part=1), matches=matches)["items"][0]

    assert (line["values"], line["kcal_per_part"], line["protein_per_part"]) == ("known", 540, 27.5)


@pytest.mark.parametrize(
    "known", [KnownProduct(kcal=5001, protein=20), KnownProduct(kcal=900, protein=500.1)]
)
def test_un_plat_dont_l_unite_connue_depasse_une_part_garde_les_valeurs_du_modele(
    known: KnownProduct,
) -> None:
    line = recap(dish(), matches=Matches(products={"Lasagnes": known}, stock={}))["items"][0]

    assert (line["values"], line["kcal_per_part"], line["protein_per_part"]) == ("estimated", 650, 32.0)


def test_le_recapitulatif_refuse_connu_sans_produit_de_nos_produits() -> None:
    line = recap(product())["items"][0] | {"values": "known"}

    with pytest.raises(ValidationError):
        StockRecap.model_validate(
            {"understood": True, "items": [line], "warnings": []}, context={"products": {}}
        )


def test_un_changement_de_stock_prend_le_produit_et_l_avant_dans_le_stock() -> None:
    product_id = uuid4()
    matches = Matches(products={}, stock={("Café", "pantry"): StockLine(product_id, 3, 500, "g")})

    line = recap(stock_change(), matches=matches)["items"][0]

    assert line == {
        "type": "stock_change",
        "name": "Café",
        "place": "pantry",
        "product_id": str(product_id),
        "product_version": 3,
        "before": {"quantity": 500, "unit": "g"},
        "after": {"quantity": 200, "unit": "g"},
    }


def test_un_produit_que_le_stock_n_a_pas_dans_ce_lieu_est_une_ligne_pas_trouve() -> None:
    matches = Matches(products={}, stock={("Café", "fridge"): StockLine(uuid4(), 1, 500, "g")})

    line = recap(stock_change(), matches=matches)["items"][0]

    assert (line["product_id"], line["product_version"], line["before"]) == (None, None, None)


def test_fini_est_un_apres_nul() -> None:
    matches = Matches(products={}, stock={("Riz", "pantry"): StockLine(uuid4(), 2, 1, "paquet")})

    line = recap(stock_change(name="Riz", after=None), matches=matches)["items"][0]

    assert (line["before"], line["after"]) == ({"quantity": 1, "unit": "paquet"}, None)


def test_un_apres_hors_bornes_demande_combien_et_ne_vaut_jamais_fini() -> None:
    line = recap(stock_change(after={"quantity": 5000, "unit": "g"}))["items"][0]

    assert line["after"] == {"quantity": None, "unit": "g"}


def test_le_recapitulatif_refuse_un_produit_sans_sa_version_ou_sans_son_avant() -> None:
    line = recap(stock_change())["items"][0] | {"product_id": str(uuid4())}

    with pytest.raises(ValidationError):
        StockRecap.model_validate({"understood": True, "items": [line], "warnings": []})


def test_une_phrase_ou_rien_n_est_reconnu_n_est_pas_une_erreur() -> None:
    assert recap() == {"understood": False, "items": [], "warnings": []}


def test_le_recapitulatif_refuse_compris_sans_ligne_et_l_inverse() -> None:
    line = recap(product())["items"][0]

    for understood, items in ((True, []), (False, [line])):
        with pytest.raises(ValidationError):
            StockRecap.model_validate({"understood": understood, "items": items, "warnings": []})


# La photo (S11, W18c) : des produits seuls, vus ou devinés, jamais cochés, « déjà là » dit par le serveur.


def seen(**fields: Any) -> dict[str, Any]:
    return {
        "name": "Skyr",
        "quantity": 4,
        "unit": "pot",
        "place": "fridge",
        "confidence": "sure",
    } | fields


def photo_recap(*items: dict[str, Any], matches: Matches = NOTHING) -> dict[str, Any]:
    return photo_recap_of(PhotoDraft.model_validate({"items": list(items)}), matches).model_dump(mode="json")


def test_une_ligne_vue_sur_une_photo_est_un_produit_jamais_coche_d_avance() -> None:
    (line,) = photo_recap(seen())["items"]

    assert line == {
        "type": "product",
        "name": "Skyr",
        "quantity": 4.0,
        "unit": "pot",
        "place": "fridge",
        "values": "none",
        "confidence": "sure",
        "already_there": False,
    }


def test_une_ligne_devinee_le_reste() -> None:
    (line,) = photo_recap(seen(name="Sauce tomate", confidence="guess"))["items"]

    assert line["confidence"] == "guess"


@pytest.mark.parametrize(
    "item",
    [
        seen(type="dish"),
        seen(parts=4),
        seen(checked=True),
        seen(confidence="certain"),
        seen(name="S" * 81),
        seen(place="garage"),
    ],
)
def test_le_brouillon_d_une_photo_est_ferme_et_n_a_ni_plat_ni_case_cochee(item: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PhotoDraft.model_validate({"items": [item]})


def test_deja_la_et_connu_sont_dits_par_le_serveur_dans_le_lieu_de_la_ligne() -> None:
    matches = Matches(
        products={"Skyr": KnownProduct(kcal=90, protein=15.0)},
        stock={("Skyr", "fridge"): StockLine(product_id=uuid4(), version=1, quantity=2, unit="pot")},
    )

    lines = photo_recap(seen(), seen(place="freezer"), matches=matches)["items"]

    assert [(line["values"], line["already_there"]) for line in lines] == [("known", True), ("known", False)]


def test_une_photo_de_31_choses_en_garde_30_et_le_dit() -> None:
    result = photo_recap(*[seen(name=f"Produit {n}") for n in range(RECAP_ITEMS_MAX + 1)])

    assert [line["name"] for line in result["items"]] == [f"Produit {n}" for n in range(RECAP_ITEMS_MAX)]
    assert result["warnings"] == ["truncated"]


def test_le_recapitulatif_d_une_photo_refuse_31_lignes() -> None:
    line = photo_recap(seen())["items"][0]

    with pytest.raises(ValidationError):
        StockPhotoRecap.model_validate({"understood": True, "items": [line] * 31, "warnings": ["truncated"]})


def test_une_photo_ou_rien_n_est_lisible_n_est_pas_une_erreur() -> None:
    assert photo_recap() == {"understood": False, "items": [], "warnings": []}


@pytest.mark.parametrize("quantity", [0, -2, 1001])
def test_une_quantite_invraisemblable_sur_une_photo_demande_combien(quantity: float) -> None:
    (line,) = photo_recap(seen(quantity=quantity))["items"]

    assert line["quantity"] is None


@pytest.mark.parametrize(
    "item",
    [
        seen(name="Carte 4970 1012 3456 7890"),
        seen(name="Carte 4970\u202f1012\u202f3456\u202f7890"),
        seen(name="Client 1234\u00a05678"),
        seen(name="Fidélité 12345678"),
        seen(name="3017620422003"),
        seen(name="Lait", unit="1234-5678"),
        seen(name="Pâtes 13.12.2026"),
    ],
)
def test_une_ligne_qui_porte_un_long_numero_n_est_jamais_rendue(item: dict[str, Any]) -> None:
    result = photo_recap(seen(name="Beurre"), item)

    assert [line["name"] for line in result["items"]] == ["Beurre"]


def test_un_numero_court_reste_dans_le_nom() -> None:
    (line,) = photo_recap(seen(name="Riz 1000 g, lot 1234567"))["items"]

    assert line["name"] == "Riz 1000 g, lot 1234567"


def test_des_lignes_toutes_retirees_ne_sont_pas_comprises() -> None:
    assert photo_recap(seen(name="Carte 4970101234567890"))["understood"] is False


def test_au_dela_de_30_lignes_les_numeros_sont_retires_avant_la_coupe() -> None:
    items = [seen(name="Fidélité 12345678")] + [seen(name=f"Produit {n}") for n in range(RECAP_ITEMS_MAX)]

    result = photo_recap(*items)

    assert len(result["items"]) == RECAP_ITEMS_MAX
    assert result["warnings"] == []
