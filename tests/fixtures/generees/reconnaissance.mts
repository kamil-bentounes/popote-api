/**
 * Les réponses de l'original (`worker/src/aliment.ts`) que le portage Python doit rendre à l'identique :
 * `tests/unit/test_recipe_food_recognition.py` les rejoue contre `seed/ciqual.json`.
 *
 * Régénérer, depuis la racine du dépôt :
 *   node --experimental-strip-types tests/fixtures/generees/reconnaissance.mts > tests/fixtures/generees/reconnaissance.json
 */
import { readFileSync } from 'node:fs'
import { indexer, rattacher, SYNONYMES } from '../../../worker/src/aliment.ts'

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

const attendus = [...new Set(ECRITS)].map(ecrit => {
  const trouve = rattacher(ecrit, index)
  return { ecrit, code: trouve?.foodId ?? null, confiance: trouve?.score ?? null }
})
console.log(JSON.stringify(attendus, null, 1))
