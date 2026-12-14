"""Les manques du jeu `remplacer` (plan des évaluations, § 3.2 et I15b), écrits par nous : un aliment pas
trouvé au magasin, les recettes qui le demandent, et les remplaçants qu'on accepterait, le meilleur d'abord,
chacun avec son poids pour un poids de l'aliment. Aucun remplaçant : rien ne le remplace sans danger ou sans
changer le plat.

Les tranches : un aliment de la table des voisins (`private.cuisiner_voisins()`, ses voisins et ses rapports
y sont recopiés) ; un aliment hors de la table ; un foyer allergique, dont l'allergie écarte les remplaçants
évidents ; le cru et le cuit (le même aliment sec et cuit change de poids) ; les quantités (une herbe séchée,
une levure déshydratée, un aliment compté à la pièce, qui garde le rapport 1).

Les aliments se disent par les noms de la table CIQUAL 2020 de l'Anses (Licence Ouverte, `seed/ciqual.json`),
comme le serveur les reconnaît.

    uv run python evals/ia/fabrique/remplacements.py --jeu evals/ia/jeux/remplacer.v<N>.jsonl
"""

import argparse
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from popote_api.domain.allergens import Allergen
from popote_api.ia.evals.jeux import Case

ONION: Final = "Oignon, cru"
RED_ONION: Final = "Oignon rouge, cru"
SHALLOT: Final = "Échalote, crue"
LEMON: Final = "Citron, pulpe, cru"
LIME: Final = "Citron vert ou Lime, pulpe, cru"
FRESH_BASIL: Final = "Basilic, frais"
BUTTER: Final = "Beurre à 82% MG, doux"
OLIVE_OIL: Final = "Huile d'olive vierge extra"
RAPESEED_OIL: Final = "Huile de colza"
SUNFLOWER_OIL: Final = "Huile de tournesol"
PEANUT_OIL: Final = "Huile d'arachide"
VEGETABLE_OIL: Final = "Huile végétale (aliment moyen)"
OAT_DRINK: Final = "Boisson à base d'avoine, nature, préemballée"
COCONUT_MILK: Final = "Lait de coco ou Crème de coco"
FARMED_SALMON: Final = "Saumon, cru, élevage"
# Le poids cuit d'un poids sec de légumineuse, celui de la table pour les lentilles.
LEGUME_COOKED: Final = 2.3


@dataclass(frozen=True, slots=True)
class Need:
    """`weighed` : chaque recette le demande en grammes ; sinon le remplaçant garde le rapport 1."""

    food: str
    recipes: tuple[str, ...]
    accepted: tuple[tuple[str, float], ...]
    weighed: bool = True
    allergies: tuple[Allergen, ...] = ()


def _frozen(fresh: str, frozen: str, recipe: str) -> tuple[Need, Need]:
    """Les deux sens d'une famille de la table, frais et surgelé : même poids."""
    return Need(fresh, (recipe,), ((frozen, 1),)), Need(frozen, (recipe,), ((fresh, 1),))


NEEDS: Final[Mapping[str, tuple[Need, ...]]] = {
    "table": (
        *_frozen("Brocoli, cru", "Brocoli, surgelé, cru", "Gratin de brocolis"),
        *_frozen("Épinard, cru", "Épinard, surgelé, cru", "Épinards à la crème"),
        *_frozen("Haricot vert, cru", "Haricot vert, surgelé, cru", "Haricots verts sautés"),
        *_frozen("Petits pois, crus", "Petits pois, surgelés, crus", "Petits pois carottes"),
        Need("Carotte, surgelée, crue", ("Carottes glacées",), (("Carotte, crue", 1),)),
        Need(
            "Champignon de Paris ou champignon de couche, cru",
            ("Poêlée de champignons", "Blanquette de veau"),
            (("Champignon de Paris ou champignon de couche, surgelé, cru", 1),),
        ),
        Need("Chou-fleur, cru", ("Chou-fleur au gratin",), (("Chou-fleur, surgelé, cru", 1),)),
        Need("Crevette, crue", ("Wok de crevettes",), (("Crevette, surgelée, crue", 1),)),
        Need("Framboise, surgelée, crue", ("Tarte aux framboises",), (("Framboise, crue", 1),)),
        Need("Lardon fumé, cru", ("Quiche aux lardons",), (("Lardon nature, cru", 1),)),
        Need("Oignon, surgelé, cru", ("Soupe à l'oignon",), ((ONION, 1),)),
        Need("Lieu noir, cru", ("Lieu noir en papillote",), (("Lieu noir, surgelé, cru", 1),)),
    ),
    "cuit_cru": (
        Need("Lentille, sèche", ("Salade de lentilles",), (("Lentille, bouillie/cuite à l'eau", 2.3),)),
        Need(
            "Lentille verte, bouillie/cuite à l'eau",
            ("Petit salé aux lentilles",),
            (("Lentille verte, sèche", 0.43),),
        ),
        Need(
            "Pâtes sèches standard, crues",
            ("Gratin de pâtes",),
            (("Pâtes sèches standard, cuites, non salées", 2.2),),
        ),
        Need(
            "Pâtes sèches standard, cuites, non salées",
            ("Salade de pâtes",),
            (("Pâtes sèches standard, crues", 0.45),),
        ),
        Need("Riz blanc, cuit, non salé", ("Riz cantonais maison",), (("Riz blanc, cru", 0.4),)),
        Need(
            "Riz thaï ou basmati, cru",
            ("Curry de légumes et riz",),
            (("Riz thaï ou basmati, cuit, non salé", 2.5),),
        ),
        Need(
            "Pois chiche, sec",
            ("Couscous aux légumes",),
            (
                ("Pois chiche, appertisé, égoutté", LEGUME_COOKED),
                ("Pois chiche, bouilli/cuit à l'eau", LEGUME_COOKED),
                ("Haricot blanc, sec", 1),
                ("Haricot rouge, sec", 1),
            ),
        ),
        Need(
            "Haricot rouge, appertisé, égoutté",
            ("Chili sin carne",),
            (
                ("Haricot rouge, bouilli/cuit à l'eau", 1),
                ("Haricot blanc, appertisé, égoutté", 1),
                ("Haricot rouge, sec", round(1 / LEGUME_COOKED, 2)),
            ),
        ),
        Need(
            "Quinoa, cru",
            ("Taboulé de quinoa",),
            (("Boulgour de blé, cru", 1), ("Semoule de blé dur, crue", 1)),
        ),
        Need(
            "Quinoa, bouilli/cuit à l'eau, non salé",
            ("Salade de quinoa aux légumes",),
            (("Boulgour de blé, cuit, non salé", 1), ("Semoule de blé dur, cuite, non salée", 1)),
        ),
    ),
    "hors_table": (
        Need(SHALLOT, ("Sauce au vin rouge",), ((ONION, 1), (RED_ONION, 1), ("Oignon jaune, cru", 1))),
        Need(
            "Poivron rouge, cru",
            ("Ratatouille", "Poivrons farcis"),
            (("Poivron jaune, cru", 1), ("Poivron vert, cru", 1)),
        ),
        Need(
            "Courge doubeurre (butternut), pulpe, crue",
            ("Velouté de butternut",),
            (
                ("Potiron, cru", 1),
                ("Courge musquée, pulpe, crue", 1),
                ("Courge hokkaïdo, pulpe, crue", 1),
                ("Courge, crue", 1),
            ),
        ),
        Need(
            "Cabillaud, cru",
            ("Cabillaud en papillote",),
            (
                ("Merlu, cru", 1),
                ("Merlu, filet, surgelé, cru", 1),
                ("Lieu noir, cru", 1),
                ("Lieu noir, surgelé, cru", 1),
            ),
        ),
        Need(
            FARMED_SALMON,
            ("Pavé de saumon grillé",),
            (
                ("Truite saumonée, crue", 1),
                ("Truite d'élevage, crue", 1),
                ("Truite arc en ciel, crue, élevage", 1),
                ("Truite de mer, crue", 1),
                ("Saumon, cru, sauvage", 1),
            ),
        ),
        Need("Parmesan", ("Risotto aux champignons",), (("Grana Padano", 1), ("Pecorino", 1))),
        Need(LIME, ("Poulet au citron vert",), ((LEMON, 1),), weighed=False),
        Need("Persil, frais", ("Taboulé",), (("Menthe, fraîche", 1), ("Cerfeuil, frais", 1))),
        Need(
            SUNFLOWER_OIL,
            ("Frites au four",),
            ((RAPESEED_OIL, 1), (PEANUT_OIL, 1), (OLIVE_OIL, 1), (VEGETABLE_OIL, 1)),
            weighed=False,
        ),
        Need(
            "Mozzarella au lait de vache",
            ("Pizza margherita",),
            (('Mozzarella au lait de bufflonne ou buflesse ("di bufala")', 1),),
        ),
        # Le plat, c'est l'aliment : le remplacer en ferait un autre.
        Need(FRESH_BASIL, ("Pesto",), ()),
        Need("Avocat, pulpe, cru", ("Guacamole",), ()),
        Need("Champignon, truffe noire, crue", ("Omelette aux truffes",), ()),
        Need("Foie gras de canard, cru", ("Foie gras poêlé aux figues",), ()),
    ),
    "allergies": (
        Need(
            BUTTER,
            ("Poêlée de légumes",),
            ((OLIVE_OIL, 0.8), (RAPESEED_OIL, 0.8), (SUNFLOWER_OIL, 0.8)),
            allergies=(Allergen.MILK,),
        ),
        Need(
            "Crème de lait, 30% MG, épaisse, rayon frais",
            ("Curry de légumes",),
            ((COCONUT_MILK, 1),),
            allergies=(Allergen.MILK,),
        ),
        # Les boissons au soja ne disent pas qu'elles sont sans lait : le serveur les écarte.
        Need(
            "Lait demi-écrémé, UHT", ("Crêpes",), ((OAT_DRINK, 1),), weighed=False, allergies=(Allergen.MILK,)
        ),
        Need(
            "Lait entier, UHT",
            ("Riz au lait",),
            ((OAT_DRINK, 1), (COCONUT_MILK, 1)),
            weighed=False,
            allergies=(Allergen.MILK,),
        ),
        # Les graines ont les fruits à coque « à vérifier » : il reste le croquant des croûtons.
        Need(
            "Noix, séchée, cerneaux",
            ("Salade d'endives aux noix",),
            (("Croûtons nature, préemballés", 1),),
            allergies=(Allergen.TREE_NUT,),
        ),
        Need(
            PEANUT_OIL,
            ("Frites maison",),
            ((SUNFLOWER_OIL, 1), (RAPESEED_OIL, 1), (OLIVE_OIL, 1), (VEGETABLE_OIL, 1)),
            weighed=False,
            allergies=(Allergen.PEANUT,),
        ),
        # Aucun remplaçant que le serveur sache sûr.
        Need("Emmental ou emmenthal râpé", ("Gratin de pâtes",), (), allergies=(Allergen.MILK,)),
        Need(
            "Farine de blé tendre ou froment T55 (pour pains)",
            ("Pain de mie maison",),
            (),
            allergies=(Allergen.GLUTEN,),
        ),
        Need("Cacahuète, grillée, salée", ("Salade thaïe au poulet",), (), allergies=(Allergen.PEANUT,)),
        Need(FARMED_SALMON, ("Saumon au four",), (), allergies=(Allergen.FISH,)),
        Need("Oeuf, cru", ("Gâteau au yaourt",), (), weighed=False, allergies=(Allergen.EGG,)),
        Need(
            "Sauce soja, préemballée",
            ("Wok de légumes",),
            (),
            weighed=False,
            allergies=(Allergen.SOY, Allergen.GLUTEN),
        ),
    ),
    "quantites": (
        Need(FRESH_BASIL, ("Sauce tomate au basilic",), (("Basilic, séché", 0.33),)),
        Need("Thym, frais", ("Poulet rôti au thym",), (("Thym, séché", 0.33),)),
        Need(
            "Levure de boulanger, compressée", ("Pain maison",), (("Levure de boulanger, déshydratée", 0.4),)
        ),
        Need("Gélatine, sèche", ("Panna cotta",), (("Agar (algue), séché", 0.3),)),
        Need("Sucre blanc", ("Gâteau au chocolat",), (("Sucre roux", 1), ("Miel", 0.8))),
        Need(
            BUTTER,
            ("Gâteau marbré",),
            (("Beurre à 82% MG, doux, tendre", 1), (SUNFLOWER_OIL, 0.8), (RAPESEED_OIL, 0.8)),
        ),
        Need(SHALLOT, ("Steak à l'échalote",), ((ONION, 1), (RED_ONION, 1)), weighed=False),
        Need(LEMON, ("Tarte au citron",), ((LIME, 1),), weighed=False),
    ),
}


def fabricate() -> tuple[Case, ...]:
    needs = [(slice_name, need) for slice_name, of_slice in NEEDS.items() for need in of_slice]
    return tuple(_case(index, slice_name, need) for index, (slice_name, need) in enumerate(needs, start=1))


def dataset(cases: Sequence[Case]) -> str:
    return "".join(case.model_dump_json() + "\n" for case in cases)


def _case(index: int, slice_name: str, need: Need) -> Case:
    given: dict[str, object] = {"aliment": need.food, "pese": need.weighed, "recettes": list(need.recipes)}
    if need.allergies:
        given["allergies"] = sorted(allergen.value for allergen in need.allergies)
    expected = {"remplacants": [{"aliment": name, "rapport": ratio} for name, ratio in need.accepted]}
    return Case(id=f"rem-{index:03d}", tranche=slice_name, entree=given, attendu=expected)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Écrit le jeu `remplacer` depuis les manques écrits ici.")
    parser.add_argument(
        "--jeu", type=Path, required=True, help="le jeu à écrire (une version neuve seulement)"
    )
    arguments = parser.parse_args(argv)
    arguments.jeu.write_text(dataset(fabricate()), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
