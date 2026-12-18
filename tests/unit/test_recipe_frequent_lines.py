"""Les cent libellés les plus fréquents des recettes héritées, relus à la main (mesure du 14/12/2026 sur
l'essai) : chacun rend l'aliment qu'une personne y lirait, et `None` dit qu'aucun ne doit passer pour sûr
(un intertitre). Un aliment juste mais douteux reste à confirmer : seul l'aliment
est vérifié ici, la confiance l'est par `test_recipe_food_recognition`."""

import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood, recognize
from popote_api.domain.recipes.ingredient_line import read_line
from popote_api.domain.recipes.quantity import SURE_CONFIDENCE

_REPOSITORY = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def index() -> FoodIndex:
    ciqual = json.loads((_REPOSITORY / "seed" / "ciqual.json").read_text(encoding="utf-8"))
    return FoodIndex(
        IndexedFood(uuid5(NAMESPACE_URL, f"ciqual:{food['code']}"), food["nom"], food["etat"])
        for food in ciqual
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1 c à s sel", "Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)"),
        ("1 cuillère à soupe d'huile d'olive", "Huile d'olive vierge extra"),
        ("80 g de farine", "Farine de blé tendre ou froment T55 (pour pains)"),
        ("20 g Beurre", "Beurre à 82% MG, doux"),
        ("3 cuillères à soupe de sucre", "Sucre blanc"),
        ("1 pincée de poivre", "Poivre noir, poudre"),
        ("20 cl lait", "Lait entier, UHT"),
        ("2 gousses d'ail", "Ail, cru"),
        ("8 oeufs", "Oeuf, cru"),
        ("12,5 cl eau", "Eau du robinet"),
        ("3 oeuf", "Oeuf, cru"),
        ("100 g sucre en poudre", "Sucre blanc"),
        ("3 Œuf(s)", "Oeuf, cru"),
        ("0,5 sachet levure chimique", "Levure chimique ou Poudre à lever"),
        ("1 c. à soupe Crème fraîche", "Crème de lait, 30% MG, épaisse, rayon frais"),
        ("1 oignon", "Oignon, cru"),
        # Deux assaisonnements : le premier dit l'état de la ligne, aucun ne se pèse (vérification du 17/12).
        ("Sel, Poivre", "Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)"),
        ("25 cl Crème liquide", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("Préparation", None),
        ("Sel et poivre", "Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)"),
        ("sucre glace", "Sucre blanc"),
        ("1 pincée de sel fin", "Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)"),
        ("1/2 gou. Ail", "Ail, cru"),
        ("5 unité oeuf", "Oeuf, cru"),
        ("parmesan râpé", "Parmesan"),
        ("1 sachet sucre vanillé", "Sucre vanillé"),
        ("4 c à s huile", "Huile d'olive vierge extra"),
        ("2 Oignon(s)", "Oignon, cru"),
        ("persil", "Persil, frais"),
        ("1   Échalote", "Échalote, crue"),
        ("200 g Pommes de terre", "Pomme de terre, sans peau, crue"),
        ("1 gousse de vanille", "Vanille, gousse"),
        ("2 courgette", "Courgette, pulpe et peau, crue"),
        ("2 c à s jus de citron", "Jus de citron, maison"),
        ("10 g Moutarde", "Moutarde"),
        ("1/4   Oignon rouge", "Oignon rouge, cru"),
        ("4 oignons", "Oignon, cru"),
        ("1   Poulet (escalope)", "Poulet, filet, sans peau, cru"),
        ("2  carottes", "Carotte, crue"),
        ("0.5 c. à café de Extrait de vanille", "Vanille, extrait aqueux"),
        ("1/4   Oignon jaune", "Oignon jaune, cru"),
        ("4 càs Chapelure", "Chapelure"),
        ("1 concombre", "Concombre, pulpe, cru"),
        ("1 pincée de cumin", "Cumin, graine"),
        ("50 g Maïzena", "Amidon de maïs ou fécule de maïs"),
        ("1   Pâte feuilletée", "Pâte feuilletée, matière grasse végétale, crue"),
        ("1 verre de vin blanc", "Vin blanc (sec)"),
        ("20 feuilles de basilic", "Basilic, frais"),
        ("250 g de chocolat noir", "Chocolat noir à moins de 70% de cacao, à croquer, tablette"),
        ("40 g Feta", "Feta AOP"),
        ("2 cuillères à soupe de miel", "Miel"),
        ("150 g Farine de blé", "Farine de blé tendre ou froment T65"),
        ("1 pincée herbes de provence", "Herbes de Provence, séchées"),
        ("2 feuille Laurier", "Laurier, feuille"),
        ("70 g Riz", "Riz blanc, cru"),
        ("3 poignées Salade (Mélange)", "Salade verte, crue, sans assaisonnement"),
        ("Sauce soja", "Sauce soja, préemballée"),
        ("1/2 sachet de levure", "Levure chimique ou Poudre à lever"),
        ("1/4   Avocat", "Avocat, pulpe, cru"),
        ("2 gousse(s) Ail", "Ail, cru"),
        ("20 cl de lait de coco", "Lait de coco ou Crème de coco"),
        ("750 g mascarpone", "Mascarpone"),
        ("2 c à s paprika", "Paprika"),
        ("1 quartiers Citron jaune", "Citron, pulpe, cru"),
        ("4 Tomate(s)", "Tomate, crue"),
        ("2 feuilles de cannelle", "Cannelle, poudre"),
        ("Ciboulette", "Ciboule ou Ciboulette, fraîche"),
        ("1 poignée gruyère râpé", "Gruyère"),
        ("1 pincée parmesan", "Parmesan"),
        ("1 pincée de poivre noir (fraîchement moulu)", "Poivre noir, poudre"),
        ("75 g sucre roux", "Sucre roux"),
        ("Thym", "Thym, frais"),
        ("100 g Tomates cerises", "Tomate cerise, crue"),
        ("12 g Cassonade", "Sucre roux"),
        ("3 jaune d'œuf", "Oeuf, jaune (jaune d'oeuf), cru"),
        ("500 g de poudre d'amandes", "Amande, mondée, émondée ou blanchie"),  # la poudre du commerce
        ("125 g beurre doux", "Beurre à 82% MG, doux"),
        ("6 Jaune(s) d'œuf(s)", "Oeuf, jaune (jaune d'oeuf), cru"),
        ("2 cuillères à café de miel liquide", "Miel"),
        ("1 kg pomme de terre", "Pomme de terre, sans peau, crue"),
        ("3 kg Carotte(s)", "Carotte, crue"),
        ("citron", "Citron, pulpe, cru"),
        ("1 Citron(s)", "Citron, pulpe, cru"),
        ("12 cl de crème fraîche épaisse", "Crème de lait, 30% MG, épaisse, rayon frais"),
        ("1 pincée de fleur de sel", "Sel marin gris, non iodé, non fluoré"),
        ("500 g tomate", "Tomate, crue"),
        ("3 carotte", "Carotte, crue"),
        ("1 pincée(s) Sel", "Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)"),
        ("30 ml Rhum", "Rhum"),
        ("2 tomates", "Tomate, crue"),
        ("1 unité oignon", "Oignon, cru"),
        ("200 g de chocolat", "Chocolat noir à moins de 70% de cacao, à croquer, tablette"),
        ("15 cl crème fraîche liquide", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("1 pincée de curry", "Curry, poudre"),
        ("80 g Fromage râpé", "Fromage (aliment moyen)"),
        ("200 ml Vin blanc sec", "Vin blanc (sec)"),
        ("2 cuillères à soupe de vinaigre balsamique", "Vinaigre balsamique"),
        ("75 g de beurre fondu", "Beurre à 82% MG, doux"),
        ("1 cuillère à café de cannelle en poudre", "Cannelle, poudre"),
        (
            "40 g Chèvre frais",
            "Fromage de chèvre frais, au lait pasteurisé ou cru (type crottin frais ou bûchette fraîche)",
        ),
    ],
)
def test_un_libelle_frequent_rend_l_aliment_qu_il_nomme(
    index: FoodIndex, raw: str, expected: str | None
) -> None:
    line = read_line(raw)
    found = recognize(line.name, index, line.forms)

    if expected is None:
        assert found is None or found.confidence < SURE_CONFIDENCE, found
    else:
        assert found is not None
        assert found.candidates[0].name == expected
