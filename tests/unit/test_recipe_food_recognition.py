"""La reconnaissance d'un aliment (plan R8a) : les cas de `worker/test/aliment.test.ts`, un pour un, contre
le référentiel CIQUAL du dépôt, puis ce que le portage ajoute (candidats, départage, confiance bornée)."""

import ast
import json
import re
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest

from popote_api.domain.recipes import food_recognition
from popote_api.domain.recipes.food_recognition import (
    SYNONYMS,
    THRESHOLD,
    FoodIndex,
    IndexedFood,
    Recognition,
    named_by_head,
    named_in_text,
    recognize,
)
from popote_api.domain.recipes.ingredient_line import LineShape, WrittenForm, read_line
from popote_api.domain.recipes.quantity import (
    SURE_CONFIDENCE,
    Food,
    HouseholdWeights,
    IngredientLine,
    LineState,
    weigh,
)

_REPOSITORY = Path(__file__).resolve().parents[2]


def _food_id(code: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"ciqual:{code}")


@pytest.fixture(scope="module")
def index() -> FoodIndex:
    ciqual = json.loads((_REPOSITORY / "seed" / "ciqual.json").read_text(encoding="utf-8"))
    return FoodIndex(IndexedFood(_food_id(food["code"]), food["nom"], food["etat"]) for food in ciqual)


def _name(written: str, index: FoodIndex) -> str | None:
    found = recognize(written, index)
    return None if found is None else found.candidates[0].name


@pytest.mark.parametrize(
    ("written", "expected"),
    [("oignon", r"oignon"), ("carotte", r"carotte"), ("lentilles corail", r"lentille")],
)
def test_retrouve_les_aliments_simples(index: FoodIndex, written: str, expected: str) -> None:
    assert re.search(expected, _name(written, index) or "", re.IGNORECASE)


def test_prefere_le_cru_quand_la_recette_ne_precise_rien(index: FoodIndex) -> None:
    assert re.search("poulet", _name("poulet", index) or "", re.IGNORECASE)


@pytest.mark.parametrize("written", ["blanc de poulet", "tomate"])
def test_evite_les_preparations_industrielles(index: FoodIndex, written: str) -> None:
    name = _name(written, index)

    assert name is not None
    assert not re.search(r"pr[ée]emball|appertis", name, re.IGNORECASE)


def test_ignore_les_mots_vides_et_la_casse(index: FoodIndex) -> None:
    assert _name("de la Farine", index) == _name("farine", index)
    assert re.search("oignon", _name("des OIGNONS bio", index) or "", re.IGNORECASE)


# Le point qui compte : refuser vaut mieux que rattacher au hasard.
@pytest.mark.parametrize("written", ["zblorg", "xyzzy quelque chose", "ustensile", "de la", ""])
def test_ne_rattache_pas_ce_qu_il_ne_reconnait_pas(index: FoodIndex, written: str) -> None:
    assert recognize(written, index) is None


def test_rend_une_confiance_au_dessus_du_seuil_et_bornee_a_un(index: FoodIndex) -> None:
    found = recognize("courgette", index)

    assert found is not None
    assert THRESHOLD <= found.confidence <= 1


# NFD ne décompose pas les ligatures : « Œuf » devenait « uf », l'ingrédient le plus courant ne trouvait rien.
@pytest.mark.parametrize("written", ["Œuf", "oeuf", "ŒUFS"])
def test_gere_les_ligatures(index: FoodIndex, written: str) -> None:
    assert re.search("oeuf|œuf", _name(written, index) or "", re.IGNORECASE)


@pytest.mark.parametrize(
    ("written", "expected"), [("oignons", "oignon"), ("poireaux", "poireau"), ("carottes", "carotte")]
)
def test_accepte_les_pluriels(index: FoodIndex, written: str, expected: str) -> None:
    assert re.search(expected, _name(written, index) or "", re.IGNORECASE)


@pytest.mark.parametrize(("written", "expected"), [("maïzena", r"amidon|ma[ïi]s"), ("cassonade", r"sucre")])
def test_traduit_les_noms_usuels_que_ciqual_nomme_autrement(
    index: FoodIndex, written: str, expected: str
) -> None:
    assert re.search(expected, _name(written, index) or "", re.IGNORECASE)


def test_l_identifiant_rendu_est_celui_du_referentiel(index: FoodIndex) -> None:
    found = recognize("lentille verte", index)

    assert found is not None
    assert found.food_id in {_food_id(food["code"]) for food in _ciqual()}


def test_la_table_des_synonymes_n_a_aucune_cle_en_double() -> None:
    """Une clé en double dans un littéral de dictionnaire est silencieuse : la seconde écrase la première."""
    tree = ast.parse(Path(food_recognition.__file__).read_text(encoding="utf-8"))
    literal = next(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "SYNONYMS"
        and isinstance(node.value, ast.Dict)
    )
    keys = [key.value for key in literal.keys if isinstance(key, ast.Constant)]

    assert len(keys) > 20, "la table est vide : le test ne vérifie rien"
    assert sorted(key for key in set(keys) if keys.count(key) > 1) == []


def test_chaque_synonyme_pointe_vers_un_aliment_qui_existe(index: FoodIndex) -> None:
    """Un synonyme qui vise un nom absent retombe sur le rattachement ordinaire, et on croit l'avoir réglé."""
    lost = [f"{key} → {target}" for key, target in SYNONYMS.items() if recognize(target, index) is None]

    assert lost == []


# Les lentilles se pèsent sèches ou cuites selon la recette ; CIQUAL n'a qu'un coulis de tomates, appertisé et
# nommé en purée, et aucune eau de fleur d'oranger : là, la personne confirme. Le riz se pèse cru, sauf écrit
# cuit (vérification du 17/12 : « 85 g Riz » par part restait à confirmer).
_LEFT_TO_CONFIRM = (
    "coulis de tomate",
    "coulis de tomates",
    "eau de fleur d oranger",
    "lentille",
    "lentilles",
    "sauce tomate",
)


def test_un_synonyme_mene_a_un_aliment_sur_sauf_la_ou_la_recette_laisse_un_doute(index: FoodIndex) -> None:
    """Un synonyme est une décision écrite : la ligne qu'il reconnaît n'a pas à être confirmée."""
    unsure = []
    for key in SYNONYMS:
        found = recognize(key, index)
        if found is None or found.confidence < SURE_CONFIDENCE:
            unsure.append(key)

    assert sorted(unsure) == sorted(_LEFT_TO_CONFIRM)


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("poulet", "Poulet, filet, sans peau, cru"),
        ("blancs de poulet", "Poulet, filet, sans peau, cru"),
        ("filet de poulet", "Poulet, filet, sans peau, cru"),
        ("escalopes de poulet", "Poulet, filet, sans peau, cru"),
        ("cuisses de poulet", "Poulet, cuisse, viande et peau, cru"),
        ("pilons de poulet", "Poulet, pilon, cru"),
        ("escalopes de dinde", "Dinde, escalope, crue"),
        ("escalope de veau", "Veau, escalope, crue"),
        ("magrets de canard", "Canard, magret, cru"),
        ("steaks hachés", "Boeuf, steak haché 15% MG, cru"),
        ("viande hachée", "Boeuf, steak haché 15% MG, cru"),
        ("bœuf haché", "Boeuf, steak haché 15% MG, cru"),
        ("lardons", "Lardon fumé, cru"),
        ("crème fraîche", "Crème de lait, 30% MG, épaisse, rayon frais"),
        ("crème fraîche épaisse", "Crème de lait, 30% MG, épaisse, rayon frais"),
        # Le bouillon d'une recette est le liquide, pas la poudre : 1 l de poudre pèserait les macros de 1 kg.
        ("bouillon de volaille", "Bouillon de volaille, déshydraté reconstitué"),
        ("bouillon de bœuf", "Bouillon de boeuf, déshydraté reconstitué"),
        ("bouillon de légumes", "Bouillon de légumes, déshydraté reconstitué"),
        # Mesure du 14/12/2026 sur les recettes héritées : « levure » rendait la levure alimentaire, le sucre
        # glace un sucre roux, le chèvre frais du lait, la mayonnaise une sauce quelconque.
        ("levure", "Levure chimique ou Poudre à lever"),
        ("levure fraîche", "Levure de boulanger, compressée"),
        ("sucre glace", "Sucre blanc"),
        (
            "chèvre frais",
            "Fromage de chèvre frais, au lait pasteurisé ou cru (type crottin frais ou bûchette fraîche)",
        ),
        ("sauce mayonnaise", "Mayonnaise (70% MG min.), préemballée"),
    ],
)
def test_reconnait_sans_doute_les_viandes_et_les_liquides_de_base(
    index: FoodIndex, written: str, expected: str
) -> None:
    found = recognize(written, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


# Vérification du 17/12/2026 sur le catalogue : un mot commun suffisait, la couleur écrite ne départageait
# pas, et l'aliment rattaché à tort était compté sans question.
@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("purée de pommes de terre", "Pomme de terre, purée (aliment moyen)"),
        ("vinaigre de vin blanc", "Vinaigre"),
        ("piment d'Espelette", "Poivre de Cayenne ou piment de Cayenne"),
        ("farine blanche", "Farine de blé tendre ou froment T55 (pour pains)"),
        ("crème liquide entière", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("courge butternut", "Courge doubeurre (butternut), pulpe, crue"),
    ],
)
def test_reconnait_l_aliment_ecrit_plutot_qu_un_voisin_qui_partage_un_mot(
    index: FoodIndex, written: str, expected: str
) -> None:
    found = recognize(written, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


# Vérification du 18/12 sur un ticket : « tahin », que la liste écrit, ne trouvait rien, et des pâtes nommées
# par leur forme non plus ; « pâtes coquillettes » rendait un pâté.
@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("tahin", "Tahin ou Purée de sésame"),
        ("coquillettes", "Pâtes sèches standard, crues"),
        ("pâtes coquillettes", "Pâtes sèches standard, crues"),
        ("penne rigate", "Pâtes sèches standard, crues"),
    ],
)
def test_reconnait_le_nom_courant_que_le_referentiel_ne_porte_pas(
    index: FoodIndex, written: str, expected: str
) -> None:
    found = recognize(written, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


@pytest.mark.parametrize(
    ("written", "expected"),
    [("vinaigre de framboise", "Vinaigre"), ("épices douces", "Epice (aliment moyen)")],
)
def test_un_mot_ecrit_que_l_aliment_ne_porte_pas_laisse_un_doute(
    index: FoodIndex, written: str, expected: str
) -> None:
    found = recognize(written, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence < SURE_CONFIDENCE) == (expected, True)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1 pièce(s) Oignon(s)", "Oignon, cru"),
        ("2 gousse(s) Ail", "Ail, cru"),
        ("1 gousse(s) Gousse(s) d'ail", "Ail, cru"),
        ("pincée(s) Sel", "Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)"),
        ("une pincée de sel", "Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)"),
        ("2 Feuille(s) Laurier", "Laurier, feuille"),
        ("1 cuillère d'huile d'olive ou beurre", "Huile d'olive vierge extra"),
        ("1 c. à café Cannelle moulue", "Cannelle, poudre"),
        # Vérification finale du 17/12 : des aliments bien trouvés, mais à confirmer.
        ("2 tran. Jambon cru", "Jambon cru"),
        ("1/4 gou. Ail", "Ail, cru"),
        ("1/10 bou. Menthe", "Menthe, fraîche"),
        ("1 pinc. Paprika", "Paprika"),
        ("Filet de sole", "Sole, crue"),
        ("400 g de lieu noir sans la peau", "Lieu noir, cru"),
        ("4 oeufs moyens extra frais", "Oeuf, cru"),
        ("Œuf plein air", "Oeuf, cru"),
        ("1 pincée de muscade", "Noix de muscade"),
        ("1 c. à café de bicarbonate de sodium", "Bicarbonate de soude"),
        ("quelques brins de coriandre", "Coriandre, fraiche"),
        # Ricardo écrit l'adverbe après la préparation (vérification du 17/12 : 0,799, à confirmer).
        ("1 oignon, haché finement", "Oignon, cru"),
        ("1 œuf, battu légèrement", "Oeuf, cru"),
        ("4 gousses d’ail, râpées finement", "Ail, cru"),
        ("3 échalotes françaises, hachées", "Échalote, crue"),
    ],
)
def test_reconnait_sans_doute_l_aliment_d_une_ligne_du_catalogue(
    index: FoodIndex, raw: str, expected: str
) -> None:
    line = read_line(raw)
    found = recognize(line.name, index, line.forms)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


def test_un_aliment_qui_porte_tous_les_mots_passe_devant_un_meilleur_score() -> None:
    foods = [
        IndexedFood(uuid5(NAMESPACE_URL, "compote"), "Purée de pommes", "cuit"),
        IndexedFood(uuid5(NAMESPACE_URL, "purée"), "Pomme de terre, purée", "cuit"),
    ]

    found = recognize("purée de pommes de terre", FoodIndex(foods))

    assert found is not None
    assert [candidate.name for candidate in found.candidates] == [
        "Pomme de terre, purée",
        "Purée de pommes",
    ]
    assert found.candidates[1].confidence < SURE_CONFIDENCE


def test_une_autre_couleur_que_celle_ecrite_est_un_autre_aliment() -> None:
    foods = [
        IndexedFood(uuid5(NAMESPACE_URL, "rouge"), "Vin rouge sec", "cru"),
        IndexedFood(uuid5(NAMESPACE_URL, "vin"), "Vin, aliment moyen", "cru"),
    ]

    found = recognize("vin blanc sec", FoodIndex(foods))

    assert found is not None
    assert [candidate.name for candidate in found.candidates] == ["Vin, aliment moyen", "Vin rouge sec"]
    assert found.candidates[1].confidence < SURE_CONFIDENCE


_EXPECTED = json.loads(
    (_REPOSITORY / "tests" / "fixtures" / "generees" / "reconnaissance.json").read_text(encoding="utf-8")
)


_WRITTEN = [case for case in _EXPECTED if "ecrit" in case]
_LINES = [case for case in _EXPECTED if "ligne" in case]


@pytest.mark.parametrize("expected", _WRITTEN, ids=[case["ecrit"] or "<vide>" for case in _WRITTEN])
def test_rend_l_aliment_et_la_confiance_de_l_original(index: FoodIndex, expected: dict[str, object]) -> None:
    """Rejoue ce que `worker/src/aliment.ts` rend (`reconnaissance.mts`) : même aliment, même confiance."""
    found = recognize(str(expected["ecrit"]), index)
    _assert_same(found, expected)


@pytest.mark.parametrize("expected", _LINES, ids=[case["ligne"] for case in _LINES])
def test_lit_la_ligne_entiere_comme_l_original(index: FoodIndex, expected: dict[str, object]) -> None:
    """Même chose sur une ligne entière : l'état qu'elle écrit choisit l'aliment des deux côtés."""
    line = read_line(str(expected["ligne"]))
    found = None if line.shape is LineShape.SECTION else recognize(line.name, index, line.forms)
    _assert_same(found, expected)


def _assert_same(found: Recognition | None, expected: dict[str, object]) -> None:
    if expected["code"] is None:
        assert found is None
    else:
        assert found is not None
        assert (found.food_id, found.confidence) == (
            _food_id(str(expected["code"])),
            Decimal(str(expected["confiance"])).quantize(Decimal("0.001")),
        )


# Ce que le portage ajoute.


def test_rend_trois_candidats_au_plus_distincts_et_du_meilleur_au_moins_bon(index: FoodIndex) -> None:
    found = recognize("tomate", index)

    assert found is not None
    confidences = [candidate.confidence for candidate in found.candidates]
    assert len(found.candidates) == 3
    assert len({candidate.food_id for candidate in found.candidates}) == 3
    assert confidences == sorted(confidences, reverse=True)
    assert all(confidence >= THRESHOLD for confidence in confidences)
    assert (found.food_id, found.confidence) == (found.candidates[0].food_id, confidences[0])


def test_un_candidat_sous_le_seuil_n_est_pas_propose() -> None:
    index = FoodIndex(
        [
            IndexedFood(uuid5(NAMESPACE_URL, "1"), "Courgette, crue", "cru"),
            IndexedFood(uuid5(NAMESPACE_URL, "2"), "Gratin de légumes variés au fromage, courgette", "cuit"),
        ]
    )

    found = recognize("courgette", index)

    assert found is not None
    assert [candidate.name for candidate in found.candidates] == ["Courgette, crue"]


@pytest.mark.parametrize("order", [1, -1])
def test_a_score_egal_le_nom_le_plus_court_gagne_quel_que_soit_l_ordre(order: int) -> None:
    """Le vainqueur ne dépend pas de l'ordre de lecture de la base : deux lectures, un seul aliment."""
    foods = [
        IndexedFood(uuid5(NAMESPACE_URL, "long"), "Navet, cru, épluché", "cru"),
        IndexedFood(uuid5(NAMESPACE_URL, "court"), "Navet, cru", "cru"),
        IndexedFood(uuid5(NAMESPACE_URL, "autre"), "Navet, cru, pelé", "cru"),
    ]

    found = recognize("navet", FoodIndex(foods[::order]))

    assert found is not None
    assert [candidate.name for candidate in found.candidates] == [
        "Navet, cru",
        "Navet, cru, pelé",
        "Navet, cru, épluché",
    ]


def test_la_confiance_est_un_decimal_au_millieme_borne_a_un(index: FoodIndex) -> None:
    """Les bonus multiplient : le score comparé dépasse 1, la confiance rendue jamais (la base le vérifie)."""
    found = recognize("courgette", index)

    assert found is not None
    assert found.confidence == Decimal(1)
    assert all(
        candidate.confidence == candidate.confidence.quantize(Decimal("0.001"))
        for candidate in found.candidates
    )


def test_une_confiance_sous_le_seuil_sur_reste_rendue_et_se_fait_confirmer(index: FoodIndex) -> None:
    """« Yaourt » pris pour un petit pot pour bébé est le défaut à éviter : l'aliment reste rendu, et la
    pesée le marque `to_confirm` sous `SURE_CONFIDENCE`."""
    found = recognize("vinaigre de framboise", index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence) == ("Vinaigre", Decimal("0.799"))
    line = IngredientLine(Decimal(2), "c. à soupe", Food(found.food_id, subgroup=None), found.confidence)
    assert weigh(line, {}, HouseholdWeights()).state is LineState.TO_CONFIRM


def _ciqual() -> list[dict[str, str]]:
    loaded: list[dict[str, str]] = json.loads(
        (_REPOSITORY / "seed" / "ciqual.json").read_text(encoding="utf-8")
    )
    return loaded


def _named(text: str, index: FoodIndex) -> list[str]:
    return [candidate.name for candidate in named_in_text(text, index)]


# Le texte libre d'une recette (son titre, ses étapes) peut nommer un aliment qu'aucune ligne ne porte : la
# même table le reconnaît, mais seulement là où elle l'écrit en entier, jamais par ressemblance.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ajoutez 20 cl de lait et remuez.", r"^Lait entier"),
        ("Parsemez de parmesan râpé.", r"^Parmesan"),
        ("Faites cuire les pâtes 10 minutes.", r"^Pâtes sèches standard"),
        ("Ajoutez les moules et couvrez.", r"^Moule"),
        ("Incorporez une noix de beurre.", r"^Beurre"),
        ("Nappez de beurre de cacahuète.", r"^Beurre de cacahuète"),
        ("Ajoutez les noix de Saint-Jacques.", r"^Coquille Saint-Jacques"),
        ("Gratin de pommes de terre au saumon", r"^Saumon"),
    ],
)
def test_reconnait_l_aliment_qu_un_texte_libre_nomme(index: FoodIndex, text: str, expected: str) -> None:
    assert any(re.search(expected, name) for name in _named(text, index)), _named(text, index)


@pytest.mark.parametrize(
    ("text", "unexpected"),
    [
        ("Versez le lait de coco.", r"^Lait (?!de coco)"),
        ("Arrosez de lait d'avoine.", r"^Lait"),
        ("Mouillez avec un lait de soja.", r"^Lait"),
        ("Une sauce sans lait ni beurre.", r"^(Lait|Beurre)"),
        ("Sans parmesan, servez chaud.", r"^Parmesan"),
        ("Beurrez le moule, puis étalez la pâte.", r"^(Moule|Pâte)"),
        ("Saler, poivrer et cuire à cœur.", r"^(Salers|Coeur)"),
        ("Ajoutez son jus et laissez reposer une demi-heure.", r"^(Son|Lait)"),
        ("Battez les œufs en omelette.", r"^Omelette"),
        ("Réduisez les carottes en purée.", r"^Pomme de terre"),
        ("Saupoudrez de sucre glace.", r"^Glace"),
        ("Incorporez une noix de beurre.", r"^Noix"),
        ("Des pâtes sans gluten au pesto", r"^Pâtes sèches standard"),
    ],
)
def test_ne_reconnait_ni_ce_que_le_texte_exclut_ni_un_mot_qui_n_est_pas_un_aliment(
    index: FoodIndex, text: str, unexpected: str
) -> None:
    assert not any(re.search(unexpected, name) for name in _named(text, index)), _named(text, index)


def test_un_aliment_nomme_deux_fois_ne_compte_qu_une_fois_dans_l_ordre_du_texte(index: FoodIndex) -> None:
    named = _named("Battez les œufs avec le lait, puis ajoutez encore du lait.", index)

    assert [re.sub(",.*", "", name) for name in named] == ["Oeuf", "Lait entier"]


# Une étape reprend d'ordinaire une ligne en plus court : « le lait » y est le lait d'avoine de la ligne, que
# la ligne juge déjà. Lu seul, il serait un lait de vache, et refuserait la recette à un allergique.
@pytest.mark.parametrize(
    ("text", "lines"),
    [
        ("Versez le lait et remuez.", ["lait d'avoine"]),
        ("Ajoutez la crème.", ["crème de soja"]),
        ("Étalez la pâte brisée.", ["pâte brisée sans gluten"]),
        ("Faites fondre le beurre.", ["beurre de cacahuète", "sel"]),
    ],
)
def test_un_aliment_qu_une_ligne_porte_deja_n_est_pas_nomme_une_seconde_fois(
    index: FoodIndex, text: str, lines: list[str]
) -> None:
    assert named_in_text(text, index, covered=lines) == ()


def test_une_ligne_ne_couvre_que_les_aliments_dont_elle_porte_tous_les_mots(index: FoodIndex) -> None:
    named = [
        candidate.name
        for candidate in named_in_text("Ajoutez le lait et le beurre.", index, covered=["beurre doux"])
    ]

    assert [re.sub(",.*", "", name) for name in named] == ["Lait entier"]


# Des noms du référentiel : la tête, jusqu'à la virgule, dit l'aliment ; « de » y lie un nom composé.
_HEADS = {
    "lobster": "Homard, cru",
    "potato": "Pomme de terre, sans peau, crue",
    "apple": "Pomme, pulpe et peau, crue",
    "ham": "Jambon cuit, choix",
    "chocolate": "Chocolat noir à moins de 70% de cacao, à croquer, tablette",
    "olive_oil": "Huile d'olive vierge extra",
    "egg": "Oeuf, cru",
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Un homard thermidor aux truffes", ("lobster",)),
        ("un gratin de pommes de terre au jambon", ("potato", "ham")),
        ("une tarte aux pommes", ("apple",)),
        ("un fondant au chocolat", ("chocolate",)),
        ("des légumes à l'huile d'olive", ("olive_oil",)),
        ("une omelette de trois œufs", ("egg",)),
        ("une soupe bien chaude", ()),
        ("un truc à l'huile", ()),
        ("Sans jambon, et avec des œufs", ("egg",)),
        ("ni le chocolat ni l'huile d'olive", ()),
    ],
)
def test_un_texte_nomme_un_aliment_par_la_tete_de_son_nom(text: str, expected: tuple[str, ...]) -> None:
    assert named_by_head(text, _HEADS) == expected


def test_un_texte_nomme_chaque_aliment_qui_partage_la_tete_qu_il_dit() -> None:
    names = {"thigh": "Poulet, cuisse, viande, cru", "farm": "Poulet fermier, viande et peau, cru"}

    assert named_by_head("un poulet rôti", names) == ("thigh", "farm")


@pytest.mark.parametrize("text", ["", "Enfournez 25 minutes à 180 °C.", "Bon appétit !"])
def test_un_texte_qui_ne_nomme_aucun_aliment_ne_rend_rien(index: FoodIndex, text: str) -> None:
    assert named_in_text(text, index) == ()


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("lait d'avoine", r"^Boisson à base d'avoine"),
        ("lait d'amande", r"^Boisson à l'amande"),
        ("lait de soja", r"^Boisson au soja"),
        # Le synonyme vaut quel que soit le mot vide qui l'entoure.
        ("lait de soja bio", r"^Boisson au soja"),
        ("lait de riz", r"^Boisson au riz"),
        ("beurre de cacahuète", r"^Beurre de cacahuète"),
        ("pâtes sans gluten", r"^Pâtes sèches, sans gluten"),
        ("noix de Saint-Jacques", r"^Coquille Saint-Jacques"),
    ],
)
def test_une_ligne_qui_nomme_un_lait_vegetal_ou_un_sans_gluten_n_est_pas_l_aliment_qu_il_remplace(
    index: FoodIndex, written: str, expected: str
) -> None:
    assert re.search(expected, _name(written, index) or ""), _name(written, index)


# La forme que la ligne écrit (mesure du 14/12/2026 sur les recettes héritées) : « Pois chiches (cuits) »
# rendait les pois chiches secs, trois fois les calories. L'aliment doit avoir cette forme, sinon il reste à
# confirmer ; et un mot commun seul (« noir », « poudre ») ne nomme jamais l'aliment.


def _read(raw: str, index: FoodIndex) -> Recognition | None:
    line = read_line(raw)
    return recognize(line.name, index, line.forms)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("100 g Pois chiches (cuits)", "Pois chiche, bouilli/cuit à l'eau"),
        ("1 boîte de pois chiches (ou 200 g de pois chiches secs)", "Pois chiche, appertisé, égoutté"),
        ("200 g de pois chiches égouttés", "Pois chiche, appertisé, égoutté"),
        ("1/2 càc Tomate (concentré)", "Tomate, concentré, appertisé"),
        ("800 g de Tomates concassées en conserve", "Tomate, pulpe, appertisée"),
        ("1 boîte(s) Thon au naturel", "Thon, au naturel, appertisé, égoutté"),
        ("1 c. à café de levure sèche active", "Levure de boulanger, déshydratée"),
        ("70 g de riz (cru)", "Riz blanc, cru"),
    ],
)
def test_choisit_l_aliment_qui_a_la_forme_que_la_ligne_ecrit(
    index: FoodIndex, raw: str, expected: str
) -> None:
    found = _read(raw, index)

    assert found is not None
    assert found.candidates[0].name == expected


@pytest.mark.parametrize(
    "raw",
    [
        "70 g Mélange céréales (cuites)",
        "3 fraises séchées",
        "250 ml de Lait végétal (lait d'amande, d'avoine ou de vache selon vos goûts)",
    ],
)
def test_sans_aliment_de_la_forme_ecrite_la_ligne_reste_a_confirmer(index: FoodIndex, raw: str) -> None:
    found = _read(raw, index)

    assert found is None or found.confidence < SURE_CONFIDENCE, found


def test_un_aliment_d_une_autre_forme_n_est_jamais_sur_meme_au_plus_haut_score() -> None:
    """Les bonus multiplient : la pénalité tient sous le seuil sûr le plus haut score possible, un aliment
    générique dont le premier mot est celui de la ligne."""
    index = FoodIndex([IndexedFood(uuid5(NAMESPACE_URL, "sec"), "Fraise, sèche (aliment moyen)", "cru")])

    found = recognize("fraise", index, frozenset({WrittenForm.COOKED}))

    assert found is not None
    assert found.confidence < SURE_CONFIDENCE


def test_une_ligne_qui_n_ecrit_aucune_forme_garde_l_aliment_cru(index: FoodIndex) -> None:
    found = _read("200 g de pois chiches", index)

    assert found is not None
    assert found.candidates[0].name == "Pois chiche, sec"


def test_une_ligne_cuite_rend_sur_l_aliment_cuit(index: FoodIndex) -> None:
    """« Riz » se pèse cru ; « riz (cuit) » dit le cuit."""
    found = _read("150 g de riz (cuit)", index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (
        "Riz blanc, cuit, non salé",
        True,
    )


# Vérification finale du 18/12 : le concentré de tomates rendait la tomate crue, sûre, et la pâte de tomates
# un pâté, à confirmer.
@pytest.mark.parametrize(
    "raw",
    [
        "concentré de tomates",
        "concentré de tomate",
        "pâte de tomates",
        "30 ml de pâte de tomates",
        "2 c. à soupe de concentré de tomates",
        # Concentré, il est en boîte : écrit, l'état lève la pénalité d'appertisé (il restait à 0,54).
        "tomate concentrée",
        "100 g de tomates concentrées",
    ],
)
def test_le_concentre_et_la_pate_de_tomates_rendent_surement_le_concentre(index: FoodIndex, raw: str) -> None:
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (
        "Tomate, concentré, appertisé",
        True,
    )


# Vérification finale du 18/12 : « 2 Filet(s) de Poulet jaune » (jow) rendait le pilon, sûr ; « jaune » y est
# une race, pas une couleur, et cachait le poulet du synonyme.
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2 Filet(s) de Poulet jaune", "Poulet, filet, sans peau, cru"),
        ("400 g Filet(s) de Poulet jaune", "Poulet, filet, sans peau, cru"),
        ("1 poulet jaune", "Poulet, filet, sans peau, cru"),
        ("2 cuisses de poulets jaunes", "Poulet, cuisse, viande et peau, cru"),
    ],
)
def test_le_poulet_jaune_se_lit_comme_le_poulet(index: FoodIndex, raw: str, expected: str) -> None:
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("200 g de pâtes cuites", "Pâtes sèches standard, cuites, non salées"),
        ("300 g de pâtes crues", "Pâtes sèches standard, crues"),
    ],
)
def test_des_pates_cuites_ou_crues_sont_des_pates(index: FoodIndex, raw: str, expected: str) -> None:
    """Elles rendaient « Pâte à pizza cuite » ou « crue », sûre : « pâtes » y était lu « pâte »."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


@pytest.mark.parametrize(
    ("raw", "wrong"),
    [
        ("200 g de haricots noirs", "Lieu noir"),
        ("1 c. à café de poudre de chili", "Poudre cacaotée"),
        ("2 c. à soupe de cacao en poudre", "Lait en poudre"),
        ("7 g anis vert", "Chou vert"),
        ("1 cuillère à soupe de colorant alimentaire vert", "Chou vert"),
        ("1 cuillère à soupe de colorant alimentaire vert", "Levure alimentaire"),
        ("300 g de filet de poisson", "Filet de bacon"),
        ("300 g filet mignon", "Filet de bacon"),
    ],
)
def test_un_mot_commun_seul_ne_nomme_jamais_l_aliment(index: FoodIndex, raw: str, wrong: str) -> None:
    found = _read(raw, index)

    assert found is None or not any(candidate.name.startswith(wrong) for candidate in found.candidates)


def test_un_intertitre_sans_deux_points_ne_nomme_aucun_aliment(index: FoodIndex) -> None:
    assert _read("Préparation", index) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,5 kg Viande de boeuf", "Boeuf, "),
        ("500 g viande de veau", "Veau, "),
        ("500 g de viande de porc", "Porc, "),
        ("200 g Viande d'agneau", "Agneau, "),
        ("250 g Viande de boeuf hachée", "Boeuf, steak haché "),
    ],
)
def test_la_viande_d_un_animal_est_cet_animal(index: FoodIndex, raw: str, expected: str) -> None:
    """« Viande » en tête choisissait « Viande des Grisons » (essai du 14/12/2026)."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name.startswith(expected), found.confidence >= SURE_CONFIDENCE) == (
        True,
        True,
    )


def test_la_viande_des_grisons_reste_elle_meme(index: FoodIndex) -> None:
    found = _read("100 g de viande des Grisons", index)

    assert found is not None
    assert found.candidates[0].name == "Viande des Grisons"


@pytest.mark.parametrize("raw", ["1 Bouquet garni", "1 bouquet garni", "Bouquet garni"])
def test_un_bouquet_garni_est_des_herbes_pas_une_brick_garnie(index: FoodIndex, raw: str) -> None:
    found = _read(raw, index)

    assert found is not None
    assert found.candidates[0].name == "Herbes aromatiques fraîches (aliment moyen)"


# Vérification du 17/12 (tour 5) : « gruyère » se lisait Emmental, alors que CIQUAL a le gruyère.
@pytest.mark.parametrize("raw", ["200 g de gruyère râpé", "100 g de gruyère", "1 poignée gruyère râpé"])
def test_le_gruyere_est_du_gruyere(index: FoodIndex, raw: str) -> None:
    found = _read(raw, index)

    assert found is not None
    assert found.candidates[0].name == "Gruyère"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1 coeur de céleri", "Céleri branche, cru"),
        ("2 cœurs de laitue", "Laitue, crue"),
        ("4 coeurs d'artichaut", "Artichaut, "),
    ],
)
def test_le_coeur_d_un_legume_est_ce_legume_pas_un_abat(index: FoodIndex, raw: str, expected: str) -> None:
    """« 1 coeur de céleri » rendait « Coeur, porc, cru », sûr : des valeurs de viande dans un plat de légumes
    (essai du 15/12/2026, lien d'un bortsch)."""
    found = _read(raw, index)

    assert found is not None
    assert found.candidates[0].name.startswith(expected)
    assert not any(candidate.name.startswith("Coeur, ") for candidate in found.candidates)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("300 g de coeur de bœuf", "Coeur, boeuf, cru"),
        ("4 coeurs de poulet", "Coeur, poulet, cru"),
        ("1 boîte de cœurs de palmier", "Coeur de palmier, appertisé, égoutté"),
        ("2 tomates cœur de bœuf", "Tomate côtelée ou coeur de boeuf, crue"),
    ],
)
def test_un_coeur_nomme_avec_son_aliment_le_garde(index: FoodIndex, raw: str, expected: str) -> None:
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


def test_un_coeur_seul_ne_nomme_aucun_aliment(index: FoodIndex) -> None:
    assert _read("1 coeur", index) is None


@pytest.mark.parametrize(
    "raw",
    ["200 g Jambon blanc", "4 tranches de jambon blanc", "100 g de dés de jambon blanc", "jambons blancs"],
)
def test_le_jambon_blanc_est_un_jambon_cuit(index: FoodIndex, raw: str) -> None:
    """« Jambon blanc » rendait « Jambon cru », sûr : 100 kcal de trop pour 100 g, en silence (vérification
    finale du 15/12/2026, gratin de pâtes au jambon)."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == ("Jambon cuit, supérieur", True)


def test_le_jambon_cru_reste_cru(index: FoodIndex) -> None:
    found = _read("4 tranches de jambon cru", index)

    assert found is not None
    assert found.candidates[0].name == "Jambon cru"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("180 g Pain de mie", "Pain de mie, courant"),
        ("4 tranches de pain de mie", "Pain de mie, courant"),
        ("150 g Maïs doux", "Maïs doux, appertisé, égoutté"),
        ("1 boîte de maïs doux", "Maïs doux, appertisé, égoutté"),
        ("150 g de maïs doux égoutté", "Maïs doux, appertisé, égoutté"),
    ],
)
def test_un_aliment_sans_precision_est_sa_forme_de_tous_les_jours(
    index: FoodIndex, raw: str, expected: str
) -> None:
    """« Pain de mie » rendait « Pain de mie, au son » (le nom le plus court, à score égal), « Maïs doux »
    l'épi cuit : les fibres et le fer d'une part faux en silence (vérification finale du 15/12/2026)."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("100 g de sucre semoule", "Sucre blanc"),
        ("50 g de beurre mou", "Beurre à 82% MG, doux"),
        ("75 g de beurre pommade", "Beurre à 82% MG, doux"),
        ("1 Branche de céleri", "Céleri branche, cru"),
        ("1 pamplemousse", "Pomelo (dit Pamplemousse), pulpe, cru"),
        ("Coriandre (facultatif)", "Coriandre, fraiche"),
        ("1.5 kg Canard", "Canard, viande et peau, cru"),
        ("1.2 kg Poissons", "Poisson cuit (aliment moyen)"),
        ("10 cl Fond de volaille", "Bouillon de volaille, déshydraté reconstitué"),
        ("4 Pomme(s)", "Pomme, pulpe, crue"),
        ("100 g de pommes sèches", "Pomme, sèche"),
    ],
)
def test_l_aliment_nomme_ou_le_plus_proche_passe_en_tete(index: FoodIndex, raw: str, expected: str) -> None:
    """Vérification finale du 17/12/2026 : « sucre semoule » rendait le sucre roux, « beurre mou » le beurre
    salé, « céleri » le céleri-rave, « pamplemousse » le pamplemousse chinois, la coriandre sa graine, le
    canard un magret, les poissons une croquette frite, le fond de volaille une volaille cuite, la pomme la
    pomme sèche. CIQUAL n'a pas de poisson cru moyen : le cuit moyen, plutôt qu'une espèce."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("4 tranches de pain de mie complet", "Pain de mie, complet"),
        ("100 g de pain de mie au son", "Pain de mie, au son"),
        ("2 épis de maïs doux cuits", "Maïs doux, en épis, cuit"),
    ],
)
def test_la_forme_que_la_ligne_ecrit_garde_son_aliment(index: FoodIndex, raw: str, expected: str) -> None:
    found = _read(raw, index)

    assert found is not None
    assert found.candidates[0].name == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("100 g Salade verte", "Salade verte, crue, sans assaisonnement"),
        ("1 tasse de thé vert", "Thé vert, infusé, non sucré"),
    ],
)
def test_un_aliment_n_est_pas_penalise_pour_ce_que_son_nom_nie(
    index: FoodIndex, raw: str, expected: str
) -> None:
    """« Salade verte, crue, sans assaisonnement » était pénalisée comme assaisonnée : « Salade verte » ne la
    proposait même pas (vérification finale du 16/12/2026)."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


def test_la_negation_ne_porte_que_sur_le_mot_qui_la_suit(index: FoodIndex) -> None:
    """« non affinée » ne dit rien de « aromatisée », plus loin : la spécialité reste pénalisée."""
    assert "aromatisée" not in (_name("spécialité fromagère à tartiner", index) or "")


# Deuxième vérification du 17/12/2026 sur 37 recettes du catalogue : 36 « Valeurs inconnues », dont des
# aliments bien trouvés restés à confirmer parce que CIQUAL range les mots écrits dans la queue du nom.
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("600 g de filet mignon de porc", "Porc, filet mignon, cru"),
        ("1 pièce(s) Feuille de laurier", "Laurier, feuille"),
        ("2 Blancs de poireaux", "Poireau, cru"),
        ("1 sachet(s) Graines de tournesol", "Tournesol, graine"),
        ("1 pièce(s) Tête d'ail", "Ail, cru"),
        ("12 carottes nantaises, coupées en deux sur la longueur", "Carotte, crue"),
        ("1/2 bouquet persil plat", "Persil, frais"),
        ("2 cuillères à soupe de miel d'acacia", "Miel"),
        ("Cacao amer (type Van Houten)", "Cacao, non sucré, poudre soluble"),
    ],
)
def test_un_premier_sans_rival_qui_porte_les_mots_ecrits_est_sur(
    index: FoodIndex, raw: str, expected: str
) -> None:
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence) == (expected, Decimal("0.800"))


@pytest.mark.parametrize(
    "raw",
    [
        "300 g de filet de saumon",  # sauvage et élevage se valent
        "10 g Harissa",  # préemballée
        "10 cl Crème allégée",  # « Crème dessert » : sa tête dit autre chose
        "50 g de lard salé",  # « salé » n'est pas une simple description
    ],
)
def test_un_premier_qu_un_autre_vaut_ou_qui_dit_autre_chose_reste_a_confirmer(
    index: FoodIndex, raw: str
) -> None:
    found = _read(raw, index)

    assert found is not None
    assert found.confidence < SURE_CONFIDENCE


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("600 g de bourguignon", "Boeuf, à bourguignon ou pot-au-feu, cru"),
        ("800 g de boeuf à braiser", "Boeuf, à bourguignon ou pot-au-feu, cru"),
        ("30 g de beurre de noisettes", "Noisette"),
        ("1 boite 1/2 de petit pois fin étuvé", "Petits pois, appertisés, égouttés"),
        ("1 botte de petits oignons", "Oignon, cru"),
        ("1 briquette de crème liquide", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("1 petit pot de crème", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("1 c. à soupe de pâte d'olive", "Tapenade"),
        ("Graines de courge", "Cucurbitacées, graine"),
        ("100 g de purée de fraise", "Fraise, crue"),
        ("Baie rose", "Epice (aliment moyen)"),
        ("1 c. à café de poivre vert", "Poivre noir, poudre"),
    ],
)
def test_le_premier_choix_est_l_aliment_ecrit_pas_un_voisin_de_nom(
    index: FoodIndex, raw: str, expected: str
) -> None:
    """Vérification finale du 17/12 : « bourguignon » rendait le plat, « petits oignons » les petits pois,
    « pâte d'olive » un pâté, « baie rose » un vin rosé."""
    line = read_line(raw)
    found = recognize(line.name, index, line.forms)

    assert found is not None
    assert found.candidates[0].name == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("200 g de couenne de porc", "Porc, poitrine, crue"),
        ("5 tranches fines de jambon blanc", "Jambon cuit, supérieur"),
        ("4 Œuf(s) plein air U Bleu-Blanc-Cœur", "Oeuf, cru"),
        ("400 g Filet(s) de Poulet jaune NA U Bleu-Blanc-Cœur", "Poulet, filet, sans peau, cru"),
        (
            "200 g de crème liquide entière ( 30% de MG ) pour la mousse",
            "Crème de lait, 30% MG, semi-épaisse, UHT",
        ),
        ("225 g (1 tasse) de beurre non salé, froid et coupé en dés", "Beurre à 82% MG, doux"),
        (
            "300 g (2 tasses) de farine tout usage non blanchie",
            "Farine de blé tendre ou froment T55 (pour pains)",
        ),
        ("750 ml (3 tasses) de bouillon de poulet", "Bouillon de volaille, déshydraté reconstitué"),
        ("100 g de sucre de canne blond", "Sucre roux"),
        ("35 g (1/4 tasse) de sucre à glacer, et plus pour le service", "Sucre blanc"),
        ("1 pièce(s) Demi-baguette", "Pain, baguette, courante"),
        (
            "1 gros formage de chèvre frais ou plusieurs petits",
            "Fromage de chèvre frais, au lait cru (type palet ou crottin frais)",
        ),
        ("2 pêches", "Pêche, pulpe et peau, crue"),
        ("2 pommes de terre non cuites", "Pomme de terre, sans peau, crue"),
        ("2 citrons, le zeste râpé finement", "Citron, zeste, cru"),
        ("15 g Noix de coco (râpée)", "Noix de coco, amande, sèche"),
    ],
)
def test_le_premier_choix_est_l_aliment_que_la_ligne_ecrit(index: FoodIndex, raw: str, expected: str) -> None:
    """Vérification du 17/12, tour 7 : la marque, la destination, la préparation après une virgule, le mot nié
    et la coquille ne nomment pas l'aliment ; à score égal, le fruit séché que la ligne ne demande pas passe
    après le frais. CIQUAL n'a ni couenne ni sucre de canne : la poitrine qui la porte, le sucre roux."""
    line = read_line(raw)
    found = recognize(line.name, index, line.forms)

    assert found is not None
    assert found.candidates[0].name == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("45 ml (3 c. à soupe) de moutarde de Dijon", "Moutarde"),
        ("60 g (1/2 tasse) de fromage feta émietté", "Fromage type feta, au lait de vache"),
        ("250 g Petits oignons botte", "Oignon, cru"),
        ("20 g (1/4 tasse) de fromage parmesan frais râpé finement", "Parmesan"),
        ("1 pâte feuilletée toute faite ou fait maison", "Pâte feuilletée, matière grasse végétale, crue"),
        ("12 carottes nantaises, coupées en deux sur la longueur", "Carotte, crue"),
        ("5 belles échalotes", "Échalote, crue"),
        ("2 pommes de terre à chair jaune moyennes non pelées, tranchées", "Pomme de terre, sans peau, crue"),
        ("1 cuillère à soupe de concentré de tomates", "Tomate, concentré, appertisé"),
        ("30 ml (2 c. à soupe) de pâte de tomates", "Tomate, concentré, appertisé"),
        ("2,5 ml (1/2 c. à thé) de grains de poivre rose", "Epice (aliment moyen)"),
        ("225 g (1/2 lb) de champignons blancs, coupés", "Champignon de Paris ou champignon de couche, cru"),
        ("200 g de champignons", "Champignon de Paris ou champignon de couche, cru"),
        ("1,4 kg (3 lb) de rôti de palette de boeuf désossé, coupé", "Boeuf, paleron, cru"),
        ("180 ml (3/4 tasse) de crème 35 %", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("625 ml (2 1/2 tasses) de crème 35 % à fouetter", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("5 ml (1 c. à thé) d’extrait de vanille", "Vanille, extrait aqueux"),
        ("15 ml (1 c. à soupe) de feuilles de sauge ciselées", "Sauge, fraîche"),
        ("40 g de poudre d'amandes", "Amande, mondée, émondée ou blanchie"),
        ("1 sachet(s) Noix concassées", "Noix, séchée, cerneaux"),
        ("10 ml (2 c. à thé) de garam masala", "Epice (aliment moyen)"),
        ("1 cuillère à soupe de ras el hanout", "Epice (aliment moyen)"),
        ("2 c-a-soupe miel", "Miel"),
        ("1 ml (1/4 c. à thé) de poudre à pâte", "Levure chimique ou Poudre à lever"),
        ("5 ml (1 c. à thé) de sauce soya", "Sauce soja, préemballée"),
        ("450 g (1 lb) de boeuf haché mi-maigre", "Boeuf, steak haché 20% MG, cru"),
        ("1 cuil. à café Piment doux", "Paprika"),
        ("160 g chocolat noir amer", "Chocolat noir à 70% cacao minimum, extra, dégustation, tablette"),
        ("200 g d'orge perlé", "Orge perlée, crue"),
        ("200 g (7 oz) de pleurotes, déchirés", "Champignon, pleurote, crue"),
        ("1,5 litre (6 tasses) de bouillon de champignons", "Bouillon de légumes, déshydraté reconstitué"),
        ("2,5 ml (1/2 c. à thé) de piment de la Jamaïque moulu", "Epice (aliment moyen)"),
        ("5 cuil. à soupe NUTELLA®", "Pâte à tartiner chocolat et noisette"),
        ("8 Chamallow (Marshmallow, j'ai utilise 16 petits)", "Guimauve ou marshmallow"),
        ("375 ml (1 1/2 tasse) de prosecco ou autre vin mousseux sec, froid", "Vin blanc mousseux"),
        ("30 ml (2 c. à soupe) de limoncello (voir note)", "Liqueur"),
        ("poivre du moulin, au goût", "Poivre noir, poudre"),
        ("selon le goût Poivre et sel", "Poivre noir, poudre"),
        ("1 gousse de vanille de Madagascar", "Vanille, gousse"),
        ("8 g Filet(s) d'anchois", "Anchois, filets à l'huile, semi-conserve, égoutté"),
        ("1 cuillère à café d'épice cinq parfums", "Epice (aliment moyen)"),
    ],
)
def test_les_lignes_courantes_du_catalogue_sont_sures(index: FoodIndex, raw: str, expected: str) -> None:
    """Vérification du 18/12, tour 8 : 56 fiches du catalogue sur 64 restaient sans valeurs. Un mot de
    préparation ou de variété (« émietté », « nantaises », « botte ») laissait un doute, « pâte de tomates »
    rendait un pâté, « champignons blancs » un cèpe sûr, « crème 35 % » une crème dessert."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


def test_le_fruit_seche_ecrit_reste_le_premier_choix(index: FoodIndex) -> None:
    line = read_line("100 g de pêches sèches")
    found = recognize(line.name, index, line.forms)

    assert found is not None
    assert found.candidates[0].name == "Pêche, sèche"


def test_un_nom_du_referentiel_ecrit_en_entier_garde_ses_mots_nies(index: FoodIndex) -> None:
    """Le remplacement proposé par l'IA écrit le nom CIQUAL, sans l'état d'une ligne : « non salées » y
    départage les pâtes cuites des crues."""
    found = recognize("Pâtes sèches standard, cuites, non salées", index)

    assert found is not None
    assert found.candidates[0].name == "Pâtes sèches standard, cuites, non salées"


def test_le_sucre_de_canne_est_le_sucre_roux_sans_doute(index: FoodIndex) -> None:
    """CIQUAL ne dit pas le sucre roux de canne : sans synonyme, il restait à confirmer."""
    line = read_line("100 g de sucre de canne blond")
    found = recognize(line.name, index, line.forms)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == ("Sucre roux", True)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("300 g de purée", "Pomme de terre, purée (aliment moyen)"),
        ("500 g de purée de pommes de terre", "Pomme de terre, purée (aliment moyen)"),
        ("200 g de purée de pommes", 'Purée de pommes, type "compote sans sucres ajoutés"'),
    ],
)
def test_la_puree_sans_autre_mot_est_de_pommes_de_terre(index: FoodIndex, raw: str, expected: str) -> None:
    """Vérification du 18/12, tour 9 : la purée du hachis parmentier rendait une compote de pommes, sûre."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2 gousses d'ail écrasées", "Ail, cru"),
        ("100 g de sucre fin", "Sucre blanc"),
        ("100 g de beurre + une noix pour le moule", "Beurre à 82% MG, doux"),
        ("200 g de chocolat pâtissier", "Chocolat noir à 40% de cacao minimum, à pâtisser, tablette"),
        ("1 càs Yaourt Grec", "Yaourt à la grecque, nature"),
        ("origan", "Origan, séché"),
        ("1 pincée de herbes de Provence", "Herbes de Provence, séchées"),
        ("1 bonne pincée de sel", "Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)"),
        ("sel de Guérande", "Sel marin gris, non iodé, non fluoré"),
        ("1 belle branche de thym", "Thym, frais"),
        ("persil pour décorer", "Persil, frais"),
        ("1 cuillère à soupe d’Armagnac", "Eau de vie de vin, type armagnac, cognac"),
        ("30 ml (2 c. à soupe) de kirsch", "Eau de vie"),
        ("1 sachet(s) Paprika fumé en poudre", "Paprika"),
        ("1 sachet(s) Épices mexicaines", "Epice (aliment moyen)"),
        ("4 cuillères à soupe de nuoc mam", "Sauce Nuoc Mâm ou Sauce au poisson, préemballée"),
        ("1 cuillère à café de chili en poudre", "Poivre de Cayenne ou piment de Cayenne"),
        ("1 bouillon de poule", "Bouillon de volaille, déshydraté reconstitué"),
        ("Morille", "Champignon, morille, crue"),
    ],
)
def test_les_lignes_courantes_du_banc_sont_sures(index: FoodIndex, raw: str, expected: str) -> None:
    """Banc du 18/12, tour 4 : 95 fiches du catalogue sur 122 restaient sans valeurs, et « Protéiné » n'en
    gardait que 3. CIQUAL n'écrit l'origan et les herbes de Provence que séchés, le chocolat pâtissier « à
    pâtisser », le yaourt grec « à la grecque », le nuoc-mâm en sauce du commerce ; le kirsch et l'armagnac
    sont des eaux-de-vie."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("180 g de riz arborio", "Riz blanc, cru"),
        ("500 g Grenailles", "Pomme de terre, sans peau, crue"),
        ("1 kg de petites pommes de terre grenailles", "Pomme de terre, sans peau, crue"),
        ("180 g Linguine", "Pâtes sèches standard, crues"),
        ("1 pièce(s) Burrata", "Mozzarella au lait de vache"),
        ("2 rouleaux de pâte feuilletée", "Pâte feuilletée, matière grasse végétale, crue"),
        ("200 g couscous moyen", "Graine de couscous (semoule de blé dur précuite), crue"),
        ("300 g de farine de semoule", "Semoule de blé dur, crue"),
        ("150 g mie de pain rassis", "Pain, baguette, courante"),
        ("150 g foie gras mi-cuit", "Foie gras, canard, entier, cuit"),
        ("1 bouteille banyuls", "Vin doux"),
        ("1 morceau macis", "Noix de muscade"),
        ("1 pièce(s) Citronnelle fraîche", "Herbes aromatiques fraîches (aliment moyen)"),
        ("1 pièce(s) Pak choï", "Chou chinois ou pak-choi ou pé-tsai, cru"),
        ("100 g Champignons bruns", "Champignon de Paris ou champignon de couche, cru"),
        ("50 g Pins", "Pignon de pin"),
        ("2 brique(s) Crème à fouetter", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("50 ml Crème fleurette", "Crème de lait, 30% MG, semi-épaisse, UHT"),
        ("⅗ pot(s) Crème épaisse", "Crème de lait, 30% MG, épaisse, rayon frais"),
        ("1 cm Gingembre frais", "Gingembre, racine crue"),
        ("1 sachet(s) Sauce poisson", "Sauce Nuoc Mâm ou Sauce au poisson, préemballée"),
        ("1 sachet(s) Ail des ours", "Herbes aromatiques fraîches (aliment moyen)"),
        ("100 g Pépites de chocolat noir", "Chocolat noir à 40% de cacao minimum, à pâtisser, tablette"),
        ("6 pièce(s) Mini tortillas", "Tortilla souple (à garnir), à base de blé"),
        ("1 belle pintade label rouge vidée et attachée.", "Pintade, crue"),
        ("3 cuillerées eau chaude", "Eau du robinet"),
        ("1 à 2 morceaux sucre de canne selon le goût", "Sucre roux"),
        ("400 g tomate roma ou coeur de boeuf", "Tomate, crue"),
        ("1 unité tomate mûre coupée en petits dés", "Tomate, crue"),
        ("2 unité oignon haché très menu", "Oignon, cru"),
        ("oignon couper en petit morceau", "Oignon, cru"),
        ("24 à 32 unité figue violette (3 à 4 par personne)", "Figue, crue"),
        ("1 fragment bâton de cannelle", "Cannelle, poudre"),
        ("50 gr de farne", "Farine de blé tendre ou froment T55 (pour pains)"),
        ("1 pièce(s) Pâte à tarte", "Pâte brisée, crue"),
        (
            "1 pot(s) Fromage frais aux herbes",
            "Spécialité fromagère non affinée à tartiner environ 30-40 % MG aromatisée"
            " (ex: ail et fines herbes)",
        ),
        ("150 g Pâte de spéculoos", "Spéculoos"),
        ("250 g Fondant blanc", "Sucre blanc"),
    ],
)
def test_les_lignes_du_catalogue_du_tour_10_sont_sures(index: FoodIndex, raw: str, expected: str) -> None:
    """Vérification du 18/12, tour 10 : 32 fiches du catalogue sur 37 restaient sans valeurs. CIQUAL nomme
    autrement le riz à risotto, les grenailles, les linguine, la crème fleurette ou le pak choï ; il n'a ni
    burrata, ni banyuls, ni macis, ni citronnelle, ni ail des ours : le plus proche. Le rouleau, la brique ou
    le centimètre restaient dans le nom, et « Pâte à tarte » rendait un pâté."""
    found = _read(raw, index)

    assert found is not None
    assert (found.candidates[0].name, found.confidence >= SURE_CONFIDENCE) == (expected, True)


def test_une_pate_a_tarte_sans_gluten_n_est_pas_une_pate_brisee(index: FoodIndex) -> None:
    """La pâte brisée porte le gluten que la ligne évite."""
    found = _read("1 pièce(s) Pâte à tarte sans gluten", index)

    assert found is None or found.confidence < SURE_CONFIDENCE
