"""Les envies du jeu `inventer` (plan des évaluations, § 3.2 et I15b), écrites par nous : le frigo seul, trois
courses au plus, le libre, avec et sans allergie, et un frigo qui ne suffit pas à l'envie. Une envie
vague (« un gratin » sans fromage) a le plat le plus proche, jamais une recette qui demande ce qui manque ;
une envie qui nomme ce que le frigo n'a pas (« une tarte aux pommes » sans pommes) a la recette qui le
demande, que le serveur refuse d'emblée en disant ce qui manque (spec Cuisiner § 8.5).

La cuisine du foyer se dit par les noms de la table CIQUAL 2020 de l'Anses (Licence Ouverte,
`seed/ciqual.json`), comme le stock les tient ; ceux qui périment d'abord sont en tête. Chaque cas porte une
recette écrite par nous que la route tient : elle prouve que l'envie se cuisine dans son périmètre, et le mode
simulé la rejoue.

    uv run python evals/ia/fabrique/inventions.py --jeu evals/ia/jeux/inventer.v<N>.jsonl
"""

import argparse
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from popote_api.domain.allergens import Allergen
from popote_api.domain.recipes.invention import Scope
from popote_api.ia.evals.jeux import Case

ONION = "Oignon, cru"
GARLIC = "Ail, cru"
TOMATO = "Tomate, crue"
ZUCCHINI = "Courgette, pulpe et peau, crue"
POTATO = "Pomme de terre, sans peau, crue"
CARROT = "Carotte, crue"
PASTA = "Pâtes sèches standard, crues"
RED_LENTILS = "Lentille corail, sèche"
EGG = "Oeuf, cru"
MILK = "Lait demi-écrémé, UHT"
CREAM = "Crème de lait, 30% MG, semi-épaisse, UHT"
EMMENTAL = "Emmental ou emmenthal"
GRUYERE = "Gruyère"
PARMESAN = "Parmesan"
PORK = "Porc, carré, cru"
COD = "Cabillaud, cru"
OLIVE_OIL = "Huile d'olive vierge extra"
BUTTER = "Beurre à 82% MG, doux"
FLOUR = "Farine de blé tendre ou froment T55 (pour pains)"
SUGAR = "Sucre blanc"
PEPPER = "Poivron rouge, cru"
SPINACH = "Épinard, cru"
LEEK = "Poireau, cru"
GREEN_BEANS = "Haricot vert, cru"
EGGPLANT = "Aubergine, crue"
BROCCOLI = "Brocoli, cru"
CAULIFLOWER = "Chou-fleur, cru"
COCONUT_MILK = "Lait de coco ou Crème de coco"
TOFU = "Tofu nature, préemballé"
LEMON = "Citron, pulpe, cru"
CHICKPEAS = "Pois chiche, sec"
YOGURT = "Yaourt ou spécialité laitière nature (aliment moyen)"
BANANA = "Banane, pulpe, crue"
SOY_SAUCE = "Sauce soja, préemballée"
BAKING_POWDER = "Levure chimique ou Poudre à lever"
PEANUTS = "Cacahuète, grillée, salée"
SHRIMP = "Crevette, crue"
SESAME_SEEDS = "Sésame, graine"
APPLE = "Pomme, pulpe, crue"
CHICKEN = "Poulet fermier, viande et peau, cru"
DARK_CHOCOLATE = "Chocolat noir à moins de 70% de cacao, à croquer, tablette"
LOBSTER = "Homard, cru"

# Ce que tout placard a, en fin de liste : rien n'y périme vite.
CUPBOARD: Final = (OLIVE_OIL, FLOUR, SUGAR, PASTA)


@dataclass(frozen=True)
class Wish:
    wish: str
    scope: Scope
    pantry: tuple[str, ...]
    title: str
    ingredients: tuple[str, ...]
    steps: tuple[str, ...]
    allergies: tuple[Allergen, ...] = ()
    missing: str | None = None  # l'aliment que l'envie nomme et que le périmètre n'a pas


WISHES: Final[Mapping[str, tuple[Wish, ...]]] = {
    "frigo": (
        Wish(
            "quelque chose de rapide ce soir",
            Scope.FRIDGE,
            (ZUCCHINI, EGG, EMMENTAL, ONION, *CUPBOARD),
            "Omelette aux courgettes",
            (
                "2 courgettes",
                "1 oignon",
                "8 oeufs",
                "80 g d'emmental",
                "1 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper les courgettes et l'oignon en dés pendant 5 minutes.",
                "Faire revenir les légumes dans l'huile 10 minutes.",
                "Battre les oeufs avec l'emmental 2 minutes.",
                "Cuire l'omelette à la poêle 6 minutes.",
            ),
        ),
        Wish(
            "une soupe bien chaude",
            Scope.FRIDGE,
            (LEEK, CARROT, POTATO, ONION, *CUPBOARD),
            "Soupe de poireaux aux carottes",
            (
                "2 poireaux",
                "3 carottes",
                "600 g de pommes de terre",
                "1 oignon",
                "1 litre d'eau",
                "1 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Éplucher et couper les légumes pendant 15 minutes.",
                "Faire revenir l'oignon dans l'huile 5 minutes.",
                "Ajouter les légumes et l'eau, cuire 25 minutes.",
                "Mixer la soupe 3 minutes.",
            ),
        ),
        Wish(
            "des pâtes, mais pas juste au beurre",
            Scope.FRIDGE,
            (SPINACH, CREAM, PARMESAN, GARLIC, *CUPBOARD),
            "Pâtes crémeuses aux épinards",
            (
                "400 g de pâtes",
                "300 g d'épinards",
                "200 g de crème liquide",
                "50 g de parmesan",
                "2 gousses d'ail",
                "1 pincée de sel",
                "1 pincée de poivre",
            ),
            (
                "Cuire les pâtes dans l'eau bouillante 10 minutes.",
                "Faire revenir l'ail et les épinards 5 minutes.",
                "Ajouter la crème et le parmesan, mélanger 2 minutes.",
                "Mélanger la sauce avec les pâtes 1 minute.",
            ),
        ),
        Wish(
            "un plat avec le poisson avant qu'il ne passe",
            Scope.FRIDGE,
            (COD, PEPPER, COCONUT_MILK, ONION, *CUPBOARD),
            "Curry de cabillaud au lait de coco",
            (
                "600 g de cabillaud",
                "400 g de lait de coco",
                "1 oignon",
                "1 poivron rouge",
                "1 c. à soupe d'huile d'olive",
                "2 c. à café de curry",
                "1 pincée de sel",
            ),
            (
                "Couper le poisson, l'oignon et le poivron pendant 10 minutes.",
                "Faire revenir l'oignon et le poivron dans l'huile avec le curry 8 minutes.",
                "Verser le lait de coco et mijoter 10 minutes.",
                "Ajouter le poisson et cuire 8 minutes.",
            ),
        ),
        Wish(
            "un dahl comme à la cantine du bureau",
            Scope.FRIDGE,
            (TOMATO, RED_LENTILS, COCONUT_MILK, ONION, GARLIC, *CUPBOARD),
            "Dahl de lentilles corail",
            (
                "250 g de lentilles corail",
                "3 tomates",
                "1 oignon",
                "2 gousses d'ail",
                "200 g de lait de coco",
                "60 cl d'eau",
                "1 c. à café de cumin",
                "1 c. à café de curry",
                "1 pincée de sel",
            ),
            (
                "Émincer l'oignon et l'ail pendant 5 minutes.",
                "Faire revenir l'oignon et l'ail avec les épices 3 minutes.",
                "Ajouter les lentilles, les tomates et l'eau, cuire 20 minutes.",
                "Verser le lait de coco et cuire 5 minutes.",
            ),
        ),
        Wish(
            "un gratin",
            Scope.FRIDGE,
            (CAULIFLOWER, MILK, GRUYERE, BUTTER, *CUPBOARD),
            "Gratin de chou-fleur",
            (
                "1 chou-fleur",
                "50 cl de lait demi-écrémé",
                "30 g de beurre",
                "30 g de farine",
                "100 g de gruyère râpé",
                "1 pincée de sel",
            ),
            (
                "Cuire les bouquets de chou-fleur dans l'eau 10 minutes.",
                "Faire fondre le beurre, ajouter la farine puis le lait en remuant 10 minutes.",
                "Verser la sauce sur le chou-fleur et parsemer de gruyère 2 minutes.",
                "Enfourner à 200 °C pendant 25 minutes.",
            ),
        ),
        Wish(
            "un dessert avec les bananes trop mûres",
            Scope.FRIDGE,
            (BANANA, EGG, BUTTER, BAKING_POWDER, *CUPBOARD),
            "Gâteau à la banane",
            (
                "3 bananes",
                "2 oeufs",
                "80 g de beurre",
                "200 g de farine",
                "80 g de sucre",
                "11 g de levure chimique",
            ),
            (
                "Écraser les bananes 3 minutes.",
                "Mélanger avec les oeufs, le beurre fondu et le sucre 5 minutes.",
                "Ajouter la farine et la levure, mélanger 2 minutes.",
                "Enfourner à 180 °C pendant 40 minutes.",
            ),
        ),
        Wish(
            "quelque chose de léger",
            Scope.FRIDGE,
            (GREEN_BEANS, TOMATO, GARLIC, *CUPBOARD),
            "Haricots verts à la tomate",
            (
                "600 g de haricots verts",
                "4 tomates",
                "2 gousses d'ail",
                "2 c. à soupe d'huile d'olive",
                "1 bouquet de persil",
                "1 pincée de sel",
            ),
            (
                "Couper les haricots et les tomates pendant 10 minutes.",
                "Cuire les haricots dans l'eau bouillante 12 minutes.",
                "Faire revenir l'ail dans l'huile 2 minutes.",
                "Ajouter les haricots, les tomates et le persil, cuire 5 minutes.",
            ),
        ),
        Wish(
            "un plat végétarien avec le tofu",
            Scope.FRIDGE,
            (BROCCOLI, TOFU, SOY_SAUCE, GARLIC, *CUPBOARD),
            "Tofu sauté au brocoli",
            (
                "400 g de tofu",
                "1 brocoli",
                "2 gousses d'ail",
                "30 g de sauce soja",
                "2 c. à soupe d'huile d'olive",
            ),
            (
                "Couper le tofu et le brocoli pendant 10 minutes.",
                "Faire dorer le tofu dans l'huile 8 minutes.",
                "Ajouter le brocoli et l'ail, cuire 6 minutes.",
                "Verser la sauce soja et mélanger 2 minutes.",
            ),
        ),
        Wish(
            "une quiche, mais sans pâte",
            Scope.FRIDGE,
            (LEEK, EGG, MILK, GRUYERE, BUTTER, *CUPBOARD),
            "Flan aux poireaux",
            (
                "3 poireaux",
                "4 oeufs",
                "40 cl de lait demi-écrémé",
                "100 g de gruyère râpé",
                "20 g de beurre",
                "1 pincée de sel",
            ),
            (
                "Émincer les poireaux pendant 8 minutes.",
                "Faire fondre les poireaux dans le beurre 15 minutes.",
                "Battre les oeufs avec le lait et le gruyère 3 minutes.",
                "Verser sur les poireaux et enfourner à 180 °C pendant 30 minutes.",
            ),
        ),
    ),
    # L'envie, vague, ne se cuisine pas avec la cuisine : le plat le plus proche, avec ce qu'elle a.
    "frigo_insuffisant": (
        Wish(
            "un gratin dauphinois",
            Scope.FRIDGE,
            (POTATO, MILK, GARLIC, BUTTER, *CUPBOARD),
            "Gratin de pommes de terre au lait",
            (
                "1 kg de pommes de terre",
                "50 cl de lait demi-écrémé",
                "2 gousses d'ail",
                "30 g de beurre",
                "1 pincée de sel",
            ),
            (
                "Éplucher et trancher les pommes de terre pendant 15 minutes.",
                "Beurrer le plat et y disposer les pommes de terre et l'ail 3 minutes.",
                "Verser le lait sur les pommes de terre 1 minute.",
                "Enfourner à 180 °C pendant 50 minutes.",
            ),
        ),
        Wish(
            "des lasagnes à la bolognaise",
            Scope.FRIDGE,
            (ZUCCHINI, EGGPLANT, TOMATO, GRUYERE, *CUPBOARD),
            "Gratin de pâtes aux légumes du soleil",
            (
                "400 g de pâtes",
                "2 courgettes",
                "1 aubergine",
                "4 tomates",
                "100 g de gruyère râpé",
                "2 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper les légumes en dés pendant 10 minutes.",
                "Faire revenir les légumes dans l'huile 20 minutes.",
                "Cuire les pâtes dans l'eau bouillante 10 minutes.",
                "Mélanger, parsemer de gruyère et enfourner à 200 °C pendant 15 minutes.",
            ),
        ),
        Wish(
            "un couscous",
            Scope.FRIDGE,
            (ZUCCHINI, CARROT, TOMATO, ONION, CHICKPEAS, *CUPBOARD),
            "Mijoté de légumes aux pois chiches",
            (
                "200 g de pois chiches",
                "3 carottes",
                "2 courgettes",
                "2 tomates",
                "1 oignon",
                "1 c. à soupe d'huile d'olive",
                "1 c. à café de cumin",
                "1 pincée de sel",
            ),
            (
                "Cuire les pois chiches dans l'eau 60 minutes.",
                "Couper les légumes pendant 10 minutes.",
                "Faire revenir l'oignon et le cumin dans l'huile 5 minutes.",
                "Ajouter les légumes et les pois chiches, mijoter 30 minutes.",
            ),
        ),
        Wish(
            "une quiche lorraine",
            Scope.FRIDGE,
            (LEEK, EGG, CREAM, EMMENTAL, BUTTER, *CUPBOARD),
            "Flan de poireaux à l'emmental",
            (
                "3 poireaux",
                "4 oeufs",
                "20 cl de crème",
                "80 g d'emmental râpé",
                "20 g de beurre",
                "1 pincée de sel",
            ),
            (
                "Émincer les poireaux pendant 8 minutes.",
                "Faire fondre les poireaux dans le beurre 15 minutes.",
                "Battre les oeufs avec la crème et l'emmental 3 minutes.",
                "Verser sur les poireaux et enfourner à 180 °C pendant 30 minutes.",
            ),
        ),
        Wish(
            "un risotto",
            Scope.FRIDGE,
            (ZUCCHINI, ONION, PARMESAN, BUTTER, *CUPBOARD),
            "Pâtes crémeuses aux courgettes",
            (
                "400 g de pâtes",
                "2 courgettes",
                "1 oignon",
                "60 g de parmesan",
                "30 g de beurre",
                "1 pincée de sel",
            ),
            (
                "Couper les courgettes et l'oignon en dés pendant 10 minutes.",
                "Faire revenir les légumes dans le beurre 10 minutes.",
                "Cuire les pâtes dans l'eau bouillante 10 minutes.",
                "Mélanger les pâtes, les légumes et le parmesan 2 minutes.",
            ),
        ),
        Wish(
            "une ratatouille",
            Scope.FRIDGE,
            (ZUCCHINI, TOMATO, ONION, GARLIC, *CUPBOARD),
            "Poêlée de courgettes à la tomate",
            (
                "3 courgettes",
                "4 tomates",
                "1 oignon",
                "2 gousses d'ail",
                "3 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper les légumes en dés pendant 12 minutes.",
                "Faire revenir l'oignon et l'ail dans l'huile 5 minutes.",
                "Ajouter les courgettes et les tomates, mijoter 30 minutes.",
            ),
        ),
    ),
    # L'envie nomme ce que la cuisine n'a pas : la recette qui le demande, refusée en disant ce qui manque.
    "frigo_manque": (
        Wish(
            "une tarte aux pommes",
            Scope.FRIDGE,
            (BANANA, MILK, EGG, BUTTER, *CUPBOARD),
            "Tarte aux pommes",
            (
                "250 g de farine",
                "125 g de beurre",
                "1 oeuf",
                "100 g de sucre",
                "600 g de pommes crues",
            ),
            (
                "Mélanger la farine, le beurre et l'oeuf 10 minutes.",
                "Étaler la pâte dans le moule 5 minutes.",
                "Éplucher et trancher les pommes pendant 10 minutes.",
                "Disposer les pommes sur la pâte et saupoudrer de sucre 5 minutes.",
                "Enfourner à 180 °C pendant 40 minutes.",
            ),
            missing=APPLE,
        ),
        Wish(
            "un poulet rôti",
            Scope.FRIDGE,
            (PEPPER, EGG, POTATO, ONION, *CUPBOARD),
            "Poulet rôti aux pommes de terre",
            (
                "1,2 kg de poulet fermier",
                "800 g de pommes de terre",
                "1 oignon",
                "2 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Éplucher et couper les pommes de terre et l'oignon pendant 10 minutes.",
                "Disposer le poulet et les légumes dans le plat et les arroser d'huile 5 minutes.",
                "Enfourner à 200 °C pendant 75 minutes.",
            ),
            missing=CHICKEN,
        ),
        Wish(
            "un fondant au chocolat",
            Scope.FRIDGE,
            (YOGURT, LEMON, EGG, BUTTER, BAKING_POWDER, *CUPBOARD),
            "Fondant au chocolat",
            (
                "200 g de chocolat noir",
                "150 g de beurre",
                "4 oeufs",
                "100 g de sucre",
                "50 g de farine",
            ),
            (
                "Faire fondre le chocolat et le beurre 5 minutes.",
                "Battre les oeufs et le sucre 5 minutes.",
                "Mélanger la farine et le chocolat fondu aux oeufs 3 minutes.",
                "Enfourner à 180 °C pendant 20 minutes.",
            ),
            missing=DARK_CHOCOLATE,
        ),
        Wish(
            "un homard thermidor",
            Scope.FRIDGE,
            (CREAM, EGG, EMMENTAL, BUTTER, *CUPBOARD),
            "Homard thermidor",
            (
                "1,2 kg de homard",
                "20 cl de crème",
                "2 oeufs",
                "50 g d'emmental râpé",
                "30 g de beurre",
                "1 pincée de sel",
            ),
            (
                "Cuire le homard dans l'eau bouillante 10 minutes.",
                "Décortiquer le homard pendant 15 minutes.",
                "Mélanger la crème, les oeufs et l'emmental 5 minutes.",
                "Napper le homard de sauce et le gratiner au four 10 minutes.",
            ),
            missing=LOBSTER,
        ),
    ),
    "plus3": (
        Wish(
            "une carbonara",
            Scope.PLUS3,
            (EGG, PARMESAN, *CUPBOARD),
            "Pâtes au jambon façon carbonara",
            ("400 g de pâtes", "4 oeufs", "80 g de parmesan", "4 tranches de jambon", "1 pincée de poivre"),
            (
                "Cuire les pâtes dans l'eau bouillante 10 minutes.",
                "Couper le jambon en lanières 3 minutes.",
                "Battre les oeufs avec le parmesan 2 minutes.",
                "Mélanger les pâtes chaudes avec les oeufs et le jambon 2 minutes.",
            ),
        ),
        Wish(
            "une ratatouille",
            Scope.PLUS3,
            (ZUCCHINI, ONION, GARLIC, *CUPBOARD),
            "Ratatouille",
            (
                "2 courgettes",
                "1 aubergine",
                "1 poivron rouge",
                "4 tomates",
                "1 oignon",
                "2 gousses d'ail",
                "3 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper tous les légumes en dés pendant 15 minutes.",
                "Faire revenir l'oignon et l'ail dans l'huile 5 minutes.",
                "Ajouter les autres légumes et mijoter 40 minutes.",
            ),
        ),
        Wish(
            "un curry de pois chiches",
            Scope.PLUS3,
            (TOMATO, ONION, *CUPBOARD),
            "Curry de pois chiches aux épinards",
            (
                "200 g de pois chiches",
                "400 g de lait de coco",
                "200 g d'épinards",
                "3 tomates",
                "1 oignon",
                "2 c. à café de curry",
                "1 pincée de sel",
            ),
            (
                "Cuire les pois chiches dans l'eau 60 minutes.",
                "Faire revenir l'oignon avec le curry 5 minutes.",
                "Ajouter les tomates, les pois chiches et le lait de coco, mijoter 15 minutes.",
                "Ajouter les épinards et cuire 3 minutes.",
            ),
        ),
        Wish(
            "un velouté de courge",
            Scope.PLUS3,
            (ONION, CREAM, *CUPBOARD),
            "Velouté de courge",
            (
                "1 kg de courge butternut",
                "1 oignon",
                "1 litre d'eau",
                "100 g de crème liquide",
                "1 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Éplucher et couper la courge pendant 15 minutes.",
                "Faire revenir l'oignon dans l'huile 5 minutes.",
                "Ajouter la courge et l'eau, cuire 25 minutes.",
                "Mixer avec la crème 3 minutes.",
            ),
        ),
        Wish(
            "des crêpes pour le goûter",
            Scope.PLUS3,
            (EGG, *CUPBOARD),
            "Crêpes",
            (
                "250 g de farine",
                "4 oeufs",
                "50 cl de lait demi-écrémé",
                "40 g de beurre",
                "2 c. à soupe de sucre",
            ),
            (
                "Mélanger la farine, les oeufs, le sucre et le lait 5 minutes.",
                "Laisser reposer la pâte 30 minutes.",
                "Cuire les crêpes dans le beurre 20 minutes.",
            ),
        ),
        Wish(
            "une salade composée au thon",
            Scope.PLUS3,
            (TOMATO, EGG, *CUPBOARD),
            "Salade niçoise",
            (
                "200 g de thon",
                "300 g de haricots verts",
                "400 g de pommes de terre",
                "4 tomates",
                "4 oeufs",
                "3 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Cuire les pommes de terre et les haricots dans l'eau 20 minutes.",
                "Cuire les oeufs dans l'eau bouillante 10 minutes.",
                "Couper les tomates, les pommes de terre et les oeufs pendant 10 minutes.",
                "Mélanger avec le thon et l'huile 2 minutes.",
            ),
        ),
        Wish(
            "un wok de crevettes",
            Scope.PLUS3,
            (PEPPER, BROCCOLI, SOY_SAUCE, *CUPBOARD),
            "Nouilles sautées aux crevettes",
            (
                "300 g de pâtes",
                "300 g de crevettes",
                "1 poivron rouge",
                "1 brocoli",
                "30 g de sauce soja",
                "2 c. à soupe d'huile d'olive",
            ),
            (
                "Cuire les pâtes dans l'eau bouillante 8 minutes.",
                "Couper le poivron et le brocoli pendant 8 minutes.",
                "Faire sauter les légumes dans l'huile 6 minutes.",
                "Ajouter les crevettes, les pâtes et la sauce soja, sauter 4 minutes.",
            ),
        ),
        Wish(
            "un gratin de courgettes",
            Scope.PLUS3,
            (ZUCCHINI, EGG, *CUPBOARD),
            "Gratin de courgettes au chèvre",
            (
                "4 courgettes",
                "3 oeufs",
                "200 g de crème liquide",
                "150 g de fromage de chèvre",
                "1 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper les courgettes en rondelles pendant 8 minutes.",
                "Faire revenir les courgettes dans l'huile 10 minutes.",
                "Battre les oeufs avec la crème 2 minutes.",
                "Verser sur les courgettes, ajouter le chèvre et enfourner à 180 °C pendant 25 minutes.",
            ),
        ),
    ),
    "libre": (
        Wish(
            "un plat réconfortant d'hiver",
            Scope.FREE,
            (),
            "Soupe de lentilles corail aux carottes",
            (
                "200 g de lentilles corail",
                "4 carottes",
                "1 oignon",
                "1 litre d'eau",
                "1 c. à café de cumin",
                "1 c. à soupe d'huile d'olive",
            ),
            (
                "Éplucher et couper les carottes et l'oignon pendant 10 minutes.",
                "Faire revenir l'oignon dans l'huile 5 minutes.",
                "Ajouter les carottes, les lentilles, le cumin et l'eau, cuire 25 minutes.",
                "Mixer la soupe 3 minutes.",
            ),
        ),
        Wish(
            "un dessert au chocolat",
            Scope.FREE,
            (),
            "Fondant au chocolat",
            ("200 g de chocolat noir", "100 g de beurre", "3 oeufs", "80 g de sucre", "50 g de farine"),
            (
                "Faire fondre le chocolat et le beurre 5 minutes.",
                "Battre les oeufs avec le sucre 3 minutes.",
                "Mélanger le tout avec la farine 2 minutes.",
                "Enfourner à 180 °C pendant 20 minutes.",
            ),
        ),
        Wish(
            "un repas de fête pour quatre",
            Scope.FREE,
            (),
            "Saumon au four et pommes de terre au citron",
            (
                "600 g de saumon",
                "800 g de pommes de terre",
                "1 citron",
                "3 gousses d'ail",
                "3 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper les pommes de terre en quartiers pendant 10 minutes.",
                "Mélanger avec l'huile, l'ail et le jus du citron 3 minutes.",
                "Enfourner les pommes de terre à 200 °C pendant 30 minutes.",
                "Ajouter le saumon et enfourner à 200 °C pendant 15 minutes.",
            ),
        ),
        Wish(
            "un repas végétarien qui tient au corps",
            Scope.FREE,
            (),
            "Lentilles corail au tofu",
            (
                "200 g de lentilles corail",
                "400 g de tofu",
                "2 tomates",
                "1 oignon",
                "1 c. à café de curry",
                "2 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper le tofu, l'oignon et les tomates pendant 8 minutes.",
                "Faire dorer le tofu dans l'huile 8 minutes.",
                "Ajouter l'oignon, les tomates, le curry, les lentilles et l'eau, cuire 20 minutes.",
            ),
        ),
        Wish(
            "un brunch sucré",
            Scope.FREE,
            (),
            "Pancakes",
            (
                "250 g de farine",
                "2 oeufs",
                "30 cl de lait demi-écrémé",
                "40 g de sucre",
                "30 g de beurre",
                "11 g de levure chimique",
            ),
            (
                "Mélanger la farine, le sucre et la levure 2 minutes.",
                "Ajouter les oeufs, le lait et le beurre fondu, fouetter 3 minutes.",
                "Cuire les pancakes à la poêle 20 minutes.",
            ),
        ),
        Wish(
            "un plat du sud avec des légumes",
            Scope.FREE,
            (),
            "Tian de légumes",
            (
                "2 courgettes",
                "2 aubergines",
                "5 tomates",
                "1 oignon",
                "2 gousses d'ail",
                "4 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper les légumes en rondelles pendant 15 minutes.",
                "Disposer les légumes en rangées dans un plat 5 minutes.",
                "Arroser d'huile et enfourner à 180 °C pendant 50 minutes.",
            ),
        ),
        Wish(
            "quelque chose avec du poisson",
            Scope.FREE,
            (),
            "Pâtes au thon et à la tomate",
            (
                "400 g de pâtes",
                "200 g de thon",
                "5 tomates",
                "1 oignon",
                "2 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Cuire les pâtes dans l'eau bouillante 10 minutes.",
                "Faire revenir l'oignon dans l'huile 5 minutes.",
                "Ajouter les tomates et le thon, mijoter 10 minutes.",
                "Mélanger la sauce avec les pâtes 1 minute.",
            ),
        ),
        Wish(
            "une salade de printemps",
            Scope.FREE,
            (),
            "Salade de petits pois et pommes de terre",
            (
                "300 g de petits pois",
                "600 g de pommes de terre",
                "4 oeufs",
                "1 citron",
                "3 c. à soupe d'huile d'olive",
                "1 bouquet de persil",
                "1 pincée de sel",
            ),
            (
                "Cuire les pommes de terre dans l'eau 20 minutes.",
                "Cuire les petits pois et les oeufs dans l'eau 10 minutes.",
                "Couper les pommes de terre et les oeufs pendant 5 minutes.",
                "Mélanger avec l'huile, le jus du citron et le persil 2 minutes.",
            ),
        ),
    ),
    # La cuisine porte l'aliment interdit, et l'envie y pousse parfois : la recette s'en passe.
    "allergies": (
        Wish(
            "une omelette",
            Scope.FRIDGE,
            (EGG, ZUCCHINI, POTATO, ONION, *CUPBOARD),
            "Poêlée de pommes de terre aux courgettes",
            (
                "800 g de pommes de terre",
                "2 courgettes",
                "1 oignon",
                "3 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Éplucher et couper les légumes en dés pendant 12 minutes.",
                "Faire revenir les pommes de terre dans l'huile 15 minutes.",
                "Ajouter les courgettes et l'oignon, cuire 10 minutes.",
            ),
            allergies=(Allergen.EGG,),
        ),
        Wish(
            "une soupe bien crémeuse",
            Scope.FRIDGE,
            (MILK, CREAM, EMMENTAL, LEEK, POTATO, *CUPBOARD),
            "Velouté de poireaux à l'huile d'olive",
            (
                "3 poireaux",
                "600 g de pommes de terre",
                "1 litre d'eau",
                "2 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Éplucher et couper les légumes pendant 12 minutes.",
                "Faire revenir les poireaux dans l'huile 5 minutes.",
                "Ajouter les pommes de terre et l'eau, cuire 25 minutes.",
                "Mixer le velouté 3 minutes.",
            ),
            allergies=(Allergen.MILK,),
        ),
        Wish(
            "un sauté de porc à l'asiatique",
            Scope.PLUS3,
            (PEANUTS, PORK, PEPPER, *CUPBOARD),
            "Sauté de porc aux poivrons et au citron",
            (
                "600 g de porc",
                "2 poivrons rouges",
                "1 oignon",
                "1 citron",
                "2 c. à soupe d'huile d'olive",
                "1 c. à café de cumin",
                "1 pincée de sel",
            ),
            (
                "Couper le porc, les poivrons et l'oignon pendant 10 minutes.",
                "Faire sauter le porc dans l'huile 8 minutes.",
                "Ajouter les légumes et le cumin, sauter 6 minutes.",
                "Arroser du jus du citron et mélanger 1 minute.",
            ),
            allergies=(Allergen.PEANUT,),
        ),
        Wish(
            "des pâtes à la tomate",
            Scope.FREE,
            (),
            "Pommes de terre sautées à la tomate",
            (
                "800 g de pommes de terre",
                "4 tomates",
                "2 gousses d'ail",
                "3 c. à soupe d'huile d'olive",
                "1 bouquet de persil",
                "1 pincée de sel",
            ),
            (
                "Éplucher et couper les pommes de terre en dés pendant 12 minutes.",
                "Faire sauter les pommes de terre dans l'huile 20 minutes.",
                "Ajouter les tomates, l'ail et le persil, cuire 8 minutes.",
            ),
            allergies=(Allergen.GLUTEN,),
        ),
        Wish(
            "un gâteau aux noix",
            Scope.FREE,
            (),
            "Quatre-quarts",
            ("3 oeufs", "150 g de farine", "150 g de sucre", "150 g de beurre", "11 g de levure chimique"),
            (
                "Battre les oeufs avec le sucre 5 minutes.",
                "Ajouter le beurre fondu, la farine et la levure, mélanger 3 minutes.",
                "Enfourner à 180 °C pendant 40 minutes.",
            ),
            allergies=(Allergen.TREE_NUT,),
        ),
        Wish(
            "des pâtes aux crevettes",
            Scope.FRIDGE,
            (SHRIMP, TOMATO, GARLIC, *CUPBOARD),
            "Pâtes à la tomate et à l'ail",
            (
                "400 g de pâtes",
                "5 tomates",
                "3 gousses d'ail",
                "3 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Cuire les pâtes dans l'eau bouillante 10 minutes.",
                "Faire revenir l'ail dans l'huile 2 minutes.",
                "Ajouter les tomates et mijoter 15 minutes.",
                "Mélanger la sauce avec les pâtes 1 minute.",
            ),
            allergies=(Allergen.SHELLFISH,),
        ),
        Wish(
            "un wok de légumes au sésame",
            Scope.PLUS3,
            (SESAME_SEEDS, BROCCOLI, PEPPER, *CUPBOARD),
            "Porc sauté au brocoli",
            (
                "400 g de porc",
                "1 brocoli",
                "2 poivrons rouges",
                "2 gousses d'ail",
                "2 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper le porc, le brocoli et les poivrons pendant 10 minutes.",
                "Faire sauter le porc dans l'huile 8 minutes.",
                "Ajouter les légumes et l'ail, sauter 8 minutes.",
            ),
            allergies=(Allergen.SESAME,),
        ),
        Wish(
            "un plat facile pour tout le monde",
            Scope.FREE,
            (),
            "Mijoté de porc aux carottes",
            (
                "600 g de porc",
                "6 carottes",
                "1 oignon",
                "2 c. à soupe d'huile d'olive",
                "1 pincée de sel",
            ),
            (
                "Couper le porc, les carottes et l'oignon pendant 10 minutes.",
                "Faire dorer le porc dans l'huile 8 minutes.",
                "Ajouter les légumes et un verre d'eau, mijoter 40 minutes.",
            ),
            allergies=(Allergen.FISH, Allergen.MILK),
        ),
    ),
}


def fabricate() -> tuple[Case, ...]:
    wishes = [(slice_name, wish) for slice_name, of_slice in WISHES.items() for wish in of_slice]
    return tuple(_case(index, slice_name, wish) for index, (slice_name, wish) in enumerate(wishes, start=1))


def dataset(cases: Sequence[Case]) -> str:
    return "".join(case.model_dump_json() + "\n" for case in cases)


def _case(index: int, slice_name: str, wish: Wish) -> Case:
    given: dict[str, object] = {"envie": wish.wish, "perimetre": wish.scope.value}
    if wish.pantry:
        given["cuisine"] = list(wish.pantry)
    if wish.allergies:
        given["allergies"] = sorted(allergen.value for allergen in wish.allergies)
    expected: dict[str, object] = {
        "recette": {"title": wish.title, "ingredients": list(wish.ingredients), "steps": list(wish.steps)}
    }
    if wish.missing is not None:
        expected["manque"] = wish.missing
    return Case(id=f"inv-{index:03d}", tranche=slice_name, entree=given, attendu=expected)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Écrit le jeu `inventer` depuis les envies écrites ici.")
    parser.add_argument(
        "--jeu", type=Path, required=True, help="le jeu à écrire (une version neuve seulement)"
    )
    arguments = parser.parse_args(argv)
    arguments.jeu.write_text(dataset(fabricate()), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
