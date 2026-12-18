/**
 * Les réponses de l'original (`worker/src/aliment.ts`) que le portage Python doit rendre à l'identique :
 * `tests/unit/test_recipe_food_recognition.py` les rejoue contre `seed/ciqual.json`.
 *
 * Régénérer, depuis la racine du dépôt :
 *   node --experimental-strip-types tests/fixtures/generees/reconnaissance.mts > tests/fixtures/generees/reconnaissance.json
 */
import { readFileSync } from 'node:fs'
import { indexer, rattacher, SYNONYMES } from '../../../worker/src/aliment.ts'
import { analyser } from '../../../worker/src/ingredient.ts'

const ciqual = JSON.parse(readFileSync(new URL('../../../seed/ciqual.json', import.meta.url), 'utf8'))
const index = indexer(ciqual.map((a: { code: string, nom: string, etat: string }) =>
  ({ id: a.code, name: a.nom, state: a.etat })))

// Ce qu'une recette française écrit le plus, et les pièges que la mesure a trouvés : pluriels, accents,
// ligatures, composites, mots vides, noms usuels, et ce qui ne doit rien rattacher.
const ECRITS = [
  'farine', 'de la farine', 'farine de blé', 'farine complète', 'sucre', 'sucre glace', 'sucre roux', 'cassonade',
  'beurre', 'beurre doux', 'beurre demi-sel', 'beurre fondu', 'huile', "huile d'olive", 'huile de tournesol',
  'œuf', 'oeufs', 'jaunes d’œufs', "blanc d'oeuf", 'lait', 'lait demi-écrémé', 'lait de coco', 'crème',
  'crème fraîche', 'crème liquide', 'fromage blanc', 'fromage frais', 'yaourt', 'yaourt grec', 'parmesan',
  'gruyère', 'emmental', 'mozzarella', 'feta', 'chèvre', 'riz', 'riz basmati', 'riz au lait', 'pâtes',
  'spaghetti', 'semoule', 'quinoa', 'lentilles', 'lentilles corail', 'pois chiches', 'haricots rouges',
  'haricots verts', 'tomate', 'tomates', 'tomates cerises', 'tomates séchées', 'coulis de tomates',
  'concentré de tomates', 'oignon', 'oignons rouges', 'échalote', 'ail', 'gousse d’ail', 'carotte', 'carottes',
  'poireaux', 'courgette', 'aubergine', 'poivron rouge', 'champignons de Paris', 'épinards', 'brocoli',
  'chou-fleur', 'pomme de terre', 'pommes de terre', 'patate douce', 'potimarron', 'butternut', 'concombre',
  'avocat', 'citron', 'jus de citron', 'orange', 'pomme', 'poire', 'banane', 'fraises', 'framboises',
  'chocolat', 'chocolat noir', 'cacao', 'levure chimique', 'levure de boulanger', 'maïzena', 'fécule de maïs',
  'sel', 'sel fin', 'gros sel', 'fleur de sel', 'poivre', 'un peu de sel', 'paprika', 'cumin', 'curry',
  'cannelle', 'muscade', 'persil', 'basilic', 'coriandre', 'thym', 'laurier', 'menthe', 'ciboulette', 'eau',
  'eau froide', 'eau tiède', 'bouillon de volaille', 'vin blanc', 'vinaigre balsamique', 'moutarde',
  'sauce soja', 'miel', 'sirop d’érable', 'poulet', 'blanc de poulet', 'cuisses de poulet', 'bœuf haché',
  'steak haché', 'porc', 'lardons', 'jambon', 'dés de jambon', 'saumon', 'thon', 'cabillaud', 'crevettes',
  'amandes en poudre', 'noisettes', 'noix', 'pignons de pin', 'raisins secs', 'graines de sésame', 'tofu',
  'pâte feuilletée', 'pâte brisée', 'pain', 'chapelure', 'ŒUFS', 'OIGNONS bio', 'quelques feuilles de menthe',
  'zblorg', 'xyzzy quelque chose', 'ustensile', 'de la', '', '   ', '123',
  ...Object.keys(SYNONYMES), ...Object.values(SYNONYMES),
]

// Des lignes entières : l'état qu'elles écrivent (cuit, sec, en boîte…) choisit l'aliment. Mesure du 14/12/2026
// sur les recettes héritées, où ces lignes tombaient sur l'aliment sec, cru ou sans rapport.
const LIGNES = [
  '100 g Pois chiches (cuits)', '200 g de pois chiches', '400 g de pois chiches en conserve',
  '200 g de pois chiches égouttés', '70 g Mélange céréales (cuites)', '1/2 càc Tomate (concentré)',
  '800 g de Tomates concassées en conserve', '1 boîte(s) Thon au naturel', '150 g de riz (cuit)',
  '70 g de riz (cru)', '1 c. à café de levure sèche active', '25 g de levure fraîche', '1/2 sachet de levure',
  '100 g de raisins secs', '3 c. à soupe Vin blanc sec', '2 pommes de terre non cuites', 'Lait végétal',
  '200 g de haricots noirs', '1 c. à café de poudre de chili', '40 g Chèvre frais', 'Préparation',
  '30 g de sucre glace', '2 c. à soupe de sauce mayonnaise', '200 g de pâtes cuites',
  '1,5 kg Viande de boeuf', '500 g de viande de porc', "200 g Viande d'agneau", '100 g de viande des Grisons',
  '1 Bouquet garni', '250 g Viande de boeuf hachée', '1 coeur de céleri', '2 cœurs de laitue',
  "4 coeurs d'artichaut", '300 g de coeur de bœuf', '4 coeurs de poulet', '200 g de cœurs de palmier',
  '2 tomates cœur de bœuf', '1 coeur', '180 g Pain de mie', '4 tranches de pain de mie complet',
  '150 g Maïs doux', '150 g de maïs doux égoutté', '2 épis de maïs doux cuits', '100 g Salade verte',
  '1 tasse de thé vert', '1 c. à soupe de cacao',
  // Vérification du 17/12/2026 sur 42 recettes du catalogue.
  '85 g Riz', '150 g de riz (cuit)', '80 g de farine T55', '125 g de mozzarella', '100 g Lard fumé', 'ciboulette',
  '2 oeufs battus', 'Viande hachée au bœuf', "Jaune d'œuf(s)", '2 pièce(s) Deux oignons',
  '1 pièce(s) Gousse(s) de vanille', 'Sel et poivre', 'Poivre et sel', '1 paquet(s) Chair de tomates',
  '1 sachet(s) Salade en sachet', '75 g de gingembre frais', '1 c. à café de gingembre en poudre', '2 cs de tahini',
  // Deuxième vérification du 17/12/2026 sur 37 recettes du catalogue : un premier sans rival est sûr, pas les autres.
  '600 g de filet mignon de porc', '1 pièce(s) Feuille de laurier', "1 pièce(s) Tête d'ail", '1 belle aubergine',
  '1/2 bouquet persil plat', "2 cuillères à soupe de miel d'acacia", 'Cacao amer (type Van Houten)',
  '1 sachet(s) Graines de tournesol', '2 Blancs de poireaux', "125 g d'abricots demi-secs",
  '1 c. à soupe Zeste(s)s de citron(s)', '50 g de beurre mou en dés', '10 g Harissa', '1 sachet(s) Noix concassées',
  '10 cl Crème allégée', '1 cuillère à soupe de poivre vert frais', '1 pièce(s) Demi-baguette',
  "Une poignée d'amandes effilées", '300 g Filet(s) de sole',
  '2 tran. Jambon cru', '1/4 gou. Ail', '1 pinc. Paprika', '4 oeufs moyens extra frais', '6 œufs de plein air',
  '400 g de lieu noir sans la peau', 'quelques brins de coriandre', '1 petit pot de crème',
  '1 briquette de crème liquide', '1 boite 1/2 de petit pois fin étuvé', '1 botte de petits oignons',
  '1 gros bouquet garni',
  // Vérification finale du 17/12/2026 : l'adverbe après la préparation, l'échalote française du Québec.
  '1 oignon, haché finement', '1 œuf, battu légèrement', '4 gousses d’ail, râpées finement',
  '3 échalotes françaises, hachées', '1/2 Potimarron',
  // Vérification du 17/12, tour 7 : le premier choix est l'aliment que la ligne écrit.
  '200 g de couenne de porc', '5 tranches fines de jambon blanc', '4 Œuf(s) plein air U Bleu-Blanc-Cœur',
  '400 g Filet(s) de Poulet jaune NA U Bleu-Blanc-Cœur', '200 g de crème liquide entière ( 30% de MG ) pour la mousse',
  '225 g (1 tasse) de beurre non salé, froid et coupé en dés', '300 g (2 tasses) de farine tout usage non blanchie',
  '750 ml (3 tasses) de bouillon de poulet', '100 g de sucre de canne blond',
  '35 g (1/4 tasse) de sucre à glacer, et plus pour le service', '1 gros formage de chèvre frais ou plusieurs petits',
  '2 pêches', '100 g de pêches sèches', '2 citrons, le zeste râpé finement', '15 g Noix de coco (râpée)',
  // Vérification du 18/12, tour 8 : les lignes courantes du catalogue.
  '45 ml (3 c. à soupe) de moutarde de Dijon', '60 g (1/2 tasse) de fromage feta émietté', '250 g Petits oignons botte',
  '20 g (1/4 tasse) de fromage parmesan frais râpé finement', '1 pâte feuilletée toute faite ou fait maison',
  '12 carottes nantaises, coupées en deux sur la longueur', '5 belles échalotes',
  '2 pommes de terre à chair jaune moyennes non pelées, tranchées', '30 ml (2 c. à soupe) de pâte de tomates',
  '2,5 ml (1/2 c. à thé) de grains de poivre rose', '225 g (1/2 lb) de champignons blancs, coupés',
  '1,4 kg (3 lb) de rôti de palette de boeuf désossé, coupé', '625 ml (2 1/2 tasses) de crème 35 % à fouetter',
  '5 ml (1 c. à thé) d’extrait de vanille', '15 ml (1 c. à soupe) de feuilles de sauge ciselées',
  "40 g de poudre d'amandes", '1 sachet(s) Noix concassées', '10 ml (2 c. à thé) de garam masala',
  '2 c-a-soupe miel', '1 boîte de 680 g ou 540 ml de tomates en dés', '1 sachet de 12 g de levure chimique',
  '1 ml (1/4 c. à thé) de poudre à pâte', '5 ml (1 c. à thé) de sauce soya', '450 g (1 lb) de boeuf haché mi-maigre',
  '1 cuil. à café Piment doux', '160 g chocolat noir amer', "200 g d'orge perlé",
  '200 g (7 oz) de pleurotes, déchirés', '1,5 litre (6 tasses) de bouillon de champignons',
  '2,5 ml (1/2 c. à thé) de piment de la Jamaïque moulu', '5 cuil. à soupe NUTELLA®',
  "8 Chamallow (Marshmallow, j'ai utilise 16 petits)",
  '375 ml (1 1/2 tasse) de prosecco ou autre vin mousseux sec, froid',
  '30 ml (2 c. à soupe) de limoncello (voir note)',
  'poivre du moulin, au goût', 'selon le goût Poivre et sel', 'Sel au goût',
  '1 gousse de vanille de Madagascar', "8 g Filet(s) d'anchois", "1 cuillère à café d'épice cinq parfums",
]

const attendus = [
  ...[...new Set(ECRITS)].map(ecrit => {
    const trouve = rattacher(ecrit, index)
    return { ecrit, code: trouve?.foodId ?? null, confiance: trouve?.score ?? null }
  }),
  ...LIGNES.map(ligne => {
    const lue = analyser(ligne)
    const trouve = lue.forme === 'section' ? null : rattacher(lue.aliment, index, { etats: lue.etats })
    return { ligne, code: trouve?.foodId ?? null, confiance: trouve?.score ?? null }
  }),
]
console.log(JSON.stringify(attendus, null, 1))
