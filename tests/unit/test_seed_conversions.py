"""Ce qu'une base neuve pèse et lit (`seed/conversions.json`, lu comme `npm run seed` le pose) : les liquides
et les viandes qu'une recette française écrit le plus, sans rien demander à la personne, et qui tient le
geste."""

from decimal import Decimal

import pytest

from popote_api.api.recipe_drafts import assess_content
from popote_api.api.recipe_readings import draft_content
from popote_api.domain.recipes.durations import StepNature
from popote_api.domain.recipes.quantity import LineState
from popote_api.domain.recipes.reading import Failure, Written, read_recipe
from popote_api.ia.evals.referentiel import Referential, load_referential


@pytest.fixture(scope="module")
def referential() -> Referential:
    return load_referential()


def _weighed(line: str, referential: Referential) -> tuple[str | None, LineState, Decimal | None]:
    written = Written(
        title="Essai", servings=2, servings_written=True, lines=(line,), steps=("Cuire 10 minutes.",)
    )
    reading = read_recipe(written, referential.foods, referential.steps, {})
    assert not isinstance(reading, Failure)
    content = draft_content(reading)
    (weight,) = assess_content(content, referential.references(content)).weights
    (ingredient,) = content.ingredients
    food = None if ingredient.food_id is None else referential.name(ingredient.food_id)
    return food, weight.state, weight.grams


@pytest.mark.parametrize(
    ("line", "food", "grams"),
    [
        ("20 cl de crème liquide", "Crème de lait, 30% MG, semi-épaisse, UHT", "202.00"),
        ("20 cl de crème fraîche", "Crème de lait, 30% MG, épaisse, rayon frais", "202.00"),
        ("20 cl de crème légère", "Crème de lait, 15 à 20% MG, légère, fluide, rayon frais", "202.00"),
        ("3 c. à soupe de sauce soja", "Sauce soja, préemballée", "48.60"),
        ("1 l de bouillon de volaille", "Bouillon de volaille, déshydraté reconstitué", "1020.00"),
        ("50 cl de bouillon de bœuf", "Bouillon de boeuf, déshydraté reconstitué", "505.00"),
        ("50 cl de bouillon de légumes", "Bouillon de légumes, déshydraté reconstitué", "500.00"),
        ("25 cl de lait", "Lait entier, UHT", "257.50"),
        ("10 cl de vin blanc", "Vin blanc (sec)", "99.00"),
        ("10 cl de vin rouge", "Vin rouge", "99.00"),
        ("2 c. à soupe de vinaigre", "Vinaigre", "30.30"),
        ("2 c. à soupe de vinaigre balsamique", "Vinaigre balsamique", "32.40"),
        ("2 c. à soupe de jus de citron", "Jus de citron, maison", "30.90"),
        ("40 cl de lait de coco", "Lait de coco ou Crème de coco", "384.00"),
        ("10 cl d'huile de tournesol", "Huile de tournesol", "92.00"),
        ("10 cl de sirop d'érable", "Sirop d'érable", "133.00"),
        ("25 cl de lait de soja", "Boisson au soja, nature, non enrichie, préemballée", "257.50"),
        ("400 g de poulet", "Poulet, filet, sans peau, cru", "400"),
        ("2 filets de poulet", "Poulet, filet, sans peau, cru", "300"),
        ("4 cuisses de poulet", "Poulet, cuisse, viande et peau, cru", "520"),
        ("4 pilons de poulet", "Poulet, pilon, cru", "440"),
        ("2 escalopes de dinde", "Dinde, escalope, crue", "240"),
        ("2 escalopes de veau", "Veau, escalope, crue", "240"),
        ("2 magrets de canard", "Canard, magret, cru", "700"),
        ("2 steaks hachés", "Boeuf, steak haché 15% MG, cru", "250"),
        ("500 g de viande hachée", "Boeuf, steak haché 15% MG, cru", "500"),
        ("200 g de lardons", "Lardon fumé, cru", "200"),
        ("3 flûtes de vin rosé", "Vin rosé", "375"),
        ("1 briquette de crème liquide", "Crème de lait, 30% MG, semi-épaisse, UHT", "200"),
    ],
)
def test_une_base_neuve_pese_les_liquides_et_les_viandes_de_base(
    referential: Referential, line: str, food: str, grams: str
) -> None:
    assert _weighed(line, referential) == (food, LineState.RECOGNIZED, Decimal(grams))


@pytest.mark.parametrize(
    ("line", "food", "grams"),
    [
        ("16 unité saint-jacques", "Coquille Saint-Jacques, noix, crue", "320"),
        ("2 pommes", "Pomme, pulpe, crue", "300"),
        ("1 yaourt nature", "Yaourt ou spécialité laitière nature (aliment moyen)", "125"),
        ("1 yaourt à la grecque", "Yaourt à la grecque, nature", "150"),
        ("1 pâte feuilletée", "Pâte feuilletée, matière grasse végétale, crue", "230"),
        ("1 pâte feuilletée pur beurre", "Pâte feuilletée pur beurre, crue", "230"),
        ("1 Saumon (frais)", "Saumon, cru, sauvage", "130"),
        ("1 pièce(s) Camembert", "Camembert, sans précision", "250"),
        ("6 Tortillas", "Tortilla souple (à garnir), à base de blé", "240"),
        ("1/2 Potimarron", "Courge hokkaïdo, pulpe, crue", "600"),
        ("16 biscuits à la cuillère", "Biscuit sec aux oeufs à la cuillère (cuiller) ou Boudoir", "96"),
        ("1 Pamplemousse", "Pomelo (dit Pamplemousse), pulpe, cru", "250"),
    ],
)
def test_une_base_neuve_pese_les_pieces_courantes_du_catalogue(
    referential: Referential, line: str, food: str, grams: str
) -> None:
    """Vérification finale du 17/12 : ces lignes comptées à la pièce demandaient à chaque foyer « une pièce,
    c'est combien ? », et la fiche restait sans valeurs."""
    assert _weighed(line, referential) == (food, LineState.RECOGNIZED, Decimal(grams))


@pytest.mark.parametrize(
    ("line", "food", "grams"),
    [
        ("2 pêches", "Pêche, pulpe et peau, crue", "300"),
        ("1 clémentine", "Clémentine ou Mandarine, pulpe, crue", "74"),
        ("24 huîtres moyennes, brossées et lavées", "Huître, sans précision, crue", "336"),
        ("6 cerises fraîches (facultatif)", "Cerise, dénoyautée, crue", "48"),
        ("1 pièce(s) (Mini) Concombre", "Concombre, pulpe, cru", "300"),
        ("3 clous de girofle", "Clou de girofle", "0.3"),
        ("2 citrons, le zeste râpé finement", "Citron, zeste, cru", "12"),
        ("30 ml (2 c. à soupe) de concentré de tomate", "Tomate, concentré, appertisé", "33.30"),
    ],
)
def test_une_base_neuve_pese_les_fruits_le_zeste_et_le_concentre(
    referential: Referential, line: str, food: str, grams: str
) -> None:
    """Vérification du 18/12, tour 8 : ces pièces n'avaient pas de poids, ni le concentré de tomate de
    densité ; la fiche demandait « combien ? »."""
    assert _weighed(line, referential) == (food, LineState.RECOGNIZED, Decimal(grams))


@pytest.mark.parametrize(
    ("line", "food", "grams"),
    [
        ("30 ml (2 c. à soupe) de beurre non salé", "Beurre à 82% MG, doux", "28.80"),
        ("60 ml (1/4 tasse) d’huile végétale", "Huile végétale (aliment moyen)", "55.20"),
        ("45 ml (3 c. à soupe) de moutarde de Dijon", "Moutarde", "47.25"),
        ("5 ml (1 c. à thé) de moutarde à l’ancienne", "Moutarde à l'ancienne", "5.25"),
        ("15 ml (1 c. à soupe) de miso", "Miso", "17.40"),
        ("30 ml (2 c. à soupe) de cacao", "Cacao, non sucré, poudre soluble", "10.80"),
        ("30 ml (2 c. à soupe) de fécule de maïs", "Amidon de maïs ou fécule de maïs", "16.20"),
        ("30 ml (2 c. à soupe) de chapelure", "Chapelure", "13.80"),
        ("60 ml (1/4 tasse) de confiture de framboises", "Confiture de framboise (extra ou classique)", "81"),
        ("15 ml (1 c. à soupe) de mélasse", "Mélasse de canne", "21.30"),
        ("1 ml (1/4 c. à thé) de bicarbonate de soude", "Bicarbonate de soude", "0.93"),
        ("1 ml (1/4 c. à thé) de poudre à pâte", "Levure chimique ou Poudre à lever", "0.93"),
        ("30 ml (2 c. à soupe) de limoncello (voir note)", "Liqueur", "35.40"),
        ("2 c. à soupe de rhum", "Rhum", "28.20"),
    ],
)
def test_une_base_neuve_pese_en_volume_le_beurre_l_huile_les_poudres_et_les_alcools(
    referential: Referential, line: str, food: str, grams: str
) -> None:
    """Vérification du 18/12, tour 8 : sans densité, « 30 ml (2 c. à soupe) de beurre » demandait
    « combien ? » ; la poudre à pâte du Québec était un pâté."""
    assert _weighed(line, referential) == (food, LineState.RECOGNIZED, Decimal(grams))


@pytest.mark.parametrize(
    "step", ["Mixez le tout.", "Dans un mixeur, versez le lait et la banane. Mixez.", "Mixez 30 secondes."]
)
def test_mixer_prend_les_mains(referential: Referential, step: str) -> None:
    # « Tes gestes : on a les mains prises (et l'appareil, s'il y en a un) » : le mixeur ne tourne pas seul.
    assert referential.steps.read(step).nature is StepNature.HANDS
