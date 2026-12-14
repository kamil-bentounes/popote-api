"""Les plats du jeu `estimer` (plan des évaluations, § 3.1 et I15b) : des aliments courants, dits comme on les
dit, et leurs valeurs selon la table CIQUAL 2020 de l'Anses (Licence Ouverte, `seed/ciqual.json`).

Une quantité au gramme vaut ses grammes ; une pièce ou une part vaut le poids que nous lui donnons ici, une
portion courante. En ligne, une ligne au gramme dont la table connaît le nom ne va jamais au modèle : ces cas
mesurent ce que le modèle sait d'un plat dont le nom dit diffère de celui de la table ; ceux en pièces et en
parts, la ligne type qu'il reçoit.

    uv run python evals/ia/fabrique/plats.py --jeu evals/ia/jeux/estimer.v<N>.jsonl
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Final

from popote_api.domain.valeurs import valeurs_pour
from popote_api.ia.evals.jeux import Case

TABLE: Final = Path(__file__).parents[3] / "seed" / "ciqual.json"


@dataclass(frozen=True)
class TableFood:
    kcal_100g: Decimal
    protein_100g: Decimal


@dataclass(frozen=True)
class Dish:
    # Le nom tel que la personne le dit, et sa quantité dite.
    food: str
    value: float
    unit: str
    ciqual: str
    grams: float


def _grams(food: str, grams: float, ciqual: str) -> Dish:
    return Dish(food, grams, "g", ciqual, grams)


def _pieces(food: str, count: float, ciqual: str, grams: float) -> Dish:
    return Dish(food, count, "piece", ciqual, grams)


def _portion(food: str, ciqual: str, grams: float) -> Dish:
    return Dish(food, 1, "portion", ciqual, grams)


DISHES: Final[Mapping[str, tuple[Dish, ...]]] = {
    "plats_composes": (
        _grams("blanquette de veau", 300, "25001"),
        _grams("boeuf bourguignon", 300, "25033"),
        _grams("coq au vin", 300, "25121"),
        _grams("couscous au poulet", 400, "25138"),
        _grams("couscous royal", 400, "25127"),
        _grams("hachis parmentier", 300, "25009"),
        _grams("cassoulet", 350, "25002"),
        _grams("choucroute garnie", 400, "25003"),
        _grams("pot-au-feu", 400, "25013"),
        _grams("lasagnes à la bolognaise", 300, "25081"),
        _grams("paella", 350, "25031"),
        _grams("chili con carne", 300, "25111"),
        _grams("moussaka", 300, "25123"),
        _grams("tajine de poulet", 350, "25204"),
        _grams("poulet basquaise", 300, "25190"),
        _grams("petit salé aux lentilles", 350, "25010"),
        _grams("poulet au curry et au lait de coco", 300, "25174"),
        _grams("tripes à la tomate", 250, "8612"),
        _grams("boulettes de boeuf à la sauce tomate", 250, "25211"),
        _grams("porc au caramel", 250, "25207"),
    ),
    "restaurant": (
        _pieces("pizza margherita", 1, "25404", 330),
        _pieces("pizza jambon fromage", 1, "25435", 330),
        _pieces("makis au saumon", 8, "25456", 200),
        _pieces("nems au porc", 4, "25583", 200),
        _pieces("raviolis vapeur aux crevettes", 6, "25110", 120),
        _pieces("brochettes de yakitori", 4, "25565", 140),
        _pieces("brochettes de boeuf", 2, "25585", 200),
        _pieces("beignets de crevettes", 6, "10023", 150),
        _pieces("falafels", 5, "25571", 125),
        _pieces("croque-madame", 1, "25542", 200),
        _pieces("galette complète", 1, "25562", 200),
        _grams("risotto aux fruits de mer", 350, "25188"),
        _grams("spaghetti carbonara", 350, "25135"),
        _grams("moules marinières", 400, "10082"),
        _grams("carpaccio de boeuf", 150, "25538"),
        _grams("calamars à la romaine", 150, "10002"),
    ),
    "fait_maison": (
        _grams("omelette au fromage", 150, "22506"),
        _grams("omelette aux champignons", 150, "22508"),
        _grams("oeufs brouillés", 120, "22502"),
        _grams("tortilla aux pommes de terre", 200, "22510"),
        _grams("gratin de pâtes", 300, "25122"),
        _grams("pâtes à la bolognaise", 350, "25085"),
        _grams("riz cantonais", 300, "25088"),
        _grams("soupe de légumes", 300, "25903"),
        _grams("soupe à l'oignon", 300, "25910"),
        _grams("soupe de lentilles", 300, "25900"),
        _grams("compote de pommes", 100, "13038"),
        _grams("riz au lait", 150, "39212"),
        _grams("clafoutis", 120, "39216"),
        _grams("flan aux oeufs", 120, "19674"),
        _grams("mousse au chocolat", 100, "39210"),
        _grams("tarte normande aux pommes", 120, "23481"),
    ),
    "fast_food": (
        _pieces("hamburger", 1, "25413", 110),
        _pieces("cheeseburger", 1, "25414", 120),
        _pieces("double cheeseburger", 1, "25415", 165),
        _pieces("nuggets de poulet", 6, "36027", 100),
        _pieces("kebab", 1, "25428", 350),
        _pieces("panini jambon mozzarella", 1, "25434", 200),
        _pieces("sandwich thon crudités", 1, "25431", 250),
        _pieces("sandwich poulet crudités", 1, "25476", 250),
        _pieces("beignet au sucre", 1, "23880", 60),
        _pieces("beignet fourré au chocolat", 1, "23885", 70),
        _pieces("glace en bâtonnet enrobée de chocolat", 1, "39503", 70),
        _grams("frites", 150, "4032"),
        _grams("milk-shake", 300, "39001"),
        _grams("chips", 45, "4004"),
        _grams("pizza kebab", 300, "26271"),
        _grams("croquettes de poisson frites", 150, "26028"),
    ),
    "boissons": (
        _grams("coca", 330, "18018"),
        _grams("coca zéro", 330, "18060"),
        _grams("jus d'orange", 200, "2070"),
        _grams("jus de pomme", 200, "2074"),
        _grams("bière blanche", 250, "5009"),
        _grams("bière sans alcool", 250, "5030"),
        _grams("vin rouge", 150, "5214"),
        _grams("cidre doux", 250, "5007"),
        _grams("panaché", 250, "5004"),
        _grams("whisky", 40, "1005"),
        _grams("café au lait", 250, "18151"),
        _grams("chocolat chaud", 250, "18104"),
        _grams("thé", 250, "18154"),
        _grams("lait demi-écrémé", 250, "19041"),
        _grams("lait de soja", 250, "18900"),
        _grams("thé glacé", 330, "18075"),
    ),
    "portions_en_mots": (
        _pieces("croissant", 1, "7620", 60),
        _pieces("pain au chocolat", 1, "7730", 70),
        _pieces("yaourt nature", 1, "19593", 125),
        _pieces("pomme golden", 1, "13086", 150),
        _pieces("banane", 1, "13005", 120),
        _pieces("oeufs durs", 2, "22010", 100),
        _pieces("tranches de jambon blanc", 2, "28900", 80),
        _pieces("steak haché", 1, "6259", 100),
        _pieces("canette de soda", 1, "18026", 330),
        _pieces("carrés de chocolat noir", 2, "31074", 10),
        _pieces("tranches de pain de mie", 2, "7200", 50),
        _portion("bol de soupe poireaux pommes de terre", "25907", 250),
        _portion("verre de jus multifruit", "2035", 200),
        _portion("part de quiche lorraine", "25405", 150),
        _portion("quart de baguette", "7001", 60),
        _portion("bol de riz blanc", "9104", 180),
    ),
}


def load_table(path: Path = TABLE) -> dict[str, TableFood]:
    """Les aliments dont la table donne les kilocalories et les protéines ; les autres n'ont pas de vérité."""
    table: dict[str, TableFood] = {}
    for row in json.loads(path.read_text(encoding="utf-8")):
        kcal, protein = row["nutriments"].get("energie_kcal"), row["nutriments"].get("proteines_g")
        if kcal is not None and protein is not None:
            table[row["code"]] = TableFood(Decimal(str(kcal)), Decimal(str(protein)))
    return table


def fabricate(table: Mapping[str, TableFood]) -> tuple[Case, ...]:
    dishes = [(tranche, dish) for tranche, of_slice in DISHES.items() for dish in of_slice]
    return tuple(_case(index, tranche, dish, table) for index, (tranche, dish) in enumerate(dishes, start=1))


def dataset(cases: Sequence[Case]) -> str:
    return "".join(case.model_dump_json() + "\n" for case in cases)


def _case(index: int, tranche: str, dish: Dish, table: Mapping[str, TableFood]) -> Case:
    if (food := table.get(dish.ciqual)) is None:
        raise LookupError(f"{dish.ciqual} : la table ne donne pas ses kilocalories et ses protéines")
    kcal, protein = valeurs_pour(food.kcal_100g, food.protein_100g, Decimal(str(dish.grams)))
    return Case(
        id=f"est-{index:03d}",
        tranche=tranche,
        entree={"aliment": dish.food, "quantite": {"value": dish.value, "unit": dish.unit}},
        attendu={"ciqual": dish.ciqual, "grammes": dish.grams, "kcal": kcal, "proteines": float(protein)},
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Écrit le jeu `estimer` depuis la table CIQUAL.")
    parser.add_argument(
        "--jeu", type=Path, required=True, help="le jeu à écrire (une version neuve seulement)"
    )
    arguments = parser.parse_args(argv)
    arguments.jeu.write_text(dataset(fabricate(load_table())), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
