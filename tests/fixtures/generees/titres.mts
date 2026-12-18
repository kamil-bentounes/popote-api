/**
 * Les titres que rend l'original (`titrePropre`, `worker/src/partage/texte.ts`) et que le portage Python
 * (`domain/recipes/titles.py`) doit rendre à l'identique : `tests/unit/test_recipe_titles.py` les rejoue. Les
 * entités n'y sont pas : la lecture d'une page les décode avant (`web_page.decode_entities`).
 *
 * Régénérer, depuis la racine du dépôt :
 *   node --experimental-strip-types tests/fixtures/generees/titres.mts > tests/fixtures/generees/titres.json
 */
import { readFileSync } from 'node:fs'
import { titrePropre } from '../../../worker/src/partage/texte.ts'

const dix: { title: string }[] = JSON.parse(
  readFileSync(new URL('../../../docs/superpowers/maquettes/recettes/dix.json', import.meta.url), 'utf8'))

// Les titres réels de la maquette, ceux du catalogue relus en décembre 2026, puis les pièges de chaque règle.
const TITRES = [
  ...dix.map(d => d.title),
  'Blanquette de veau maison sans vin', 'Flan pâtissier à la vanille sur pâte feuilletée',
  'Flans de butternut au parmesan au air fryer : l’entrée de Noël fondante',
  'Gaufre de Liège : la gourmandise caramélisée venue de Belgique', 'Gratin fenouil/carottes',
  'Pâte à pizza en MAP (machine à pain) de fanny',
  'Recette express de tartiflette au reblochon (cuisson des pommes de terre au micro-ondes)',
  'Tajine de poulet aux pruneaux au Cookeo Infinity', 'Quiche lorraine maison : la meilleure recette',
  'Poulet basquaise de Léa', 'La tarte de Sam', 'Fish & chips',
  'La meilleure recette de pâte à crêpes', 'Ma recette du boeuf bourguignon', 'Les meilleures recettes de crêpes',
  'La vraie recette des cannelés', 'Recette de la quiche lorraine', 'La meilleure pâte à crêpes',
  'Recettes faciles de crêpes', 'Recette poulet de Bresse', 'Recette : gâteau au yaourt',
  'Croque-monsieur - Le classique', 'Saumon, la sauce à l’aneth', 'Poulet : sauce moutarde',
  'Gâteau (sans gluten) de Savoie', 'Soupe de carottes', 'Tarte au citron (de grand-mère) d’alice',
  'Poulet, riz et petits pois - Recette facile', 'Lasagnes | Recette | Marmiton', 'Risotto - Thermomix',
  'Soupe de lentilles & patates douces - CookExpert', 'Risotto aux champignons - Cook Expert',
  'Bouillon de la Mamma - Digicook',
  'Bouillon de légumes U façon ramen, oeufs U Bleu-Blanc-Cœur pochés et croûtons U',
  'Brochettes de poulet en U', 'Ultra moelleux au chocolat',
  'Hachis parmentier (recette facile)', 'Saint-Jacques poêlées', 'Poulet a la crème', 'Tarte a l’oignon.',
  'Camembert coulant, granola & chutney incandescent Recette inspirée de Méga-Camérupt | 4 portions',
  'Tarte aux pommes | 6 personnes', 'Pizza | 4 fromages', 'Salade 4 portions de légumes',
  'Chocolat chaud maison & sablés aux amandes 4 portions', 'Tarte aux pommes pour 6 personnes', 'Pizza 4 fromages',
  'Recette', 'ab : la recette', '  Pot-au-feu   traditionnel  ',
]

console.log(JSON.stringify(TITRES.map(titre => ({ titre, propre: titrePropre(titre) })), null, 2))
