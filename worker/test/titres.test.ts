/**
 * Les dix titres de la maquette sont de VRAIS titres du catalogue de prod : ils
 * disent mieux que des cas inventés ce que le nettoyage doit tenir (R5).
 *
 * Ici et non sous `src/` : le test lit un fichier, et `tsc` compile `src/` sans les
 * types de Node — un `node:fs` y casserait `npm run build`.
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { titrePropre } from '../src/partage/texte.ts'

describe('les titres réels', () => {
  it('nettoie les dix titres de la maquette', () => {
    const dix: { title: string }[] = JSON.parse(readFileSync(
      new URL('../../docs/superpowers/maquettes/recettes/dix.json', import.meta.url), 'utf8'))
    const propres = dix.map(d => titrePropre(d.title)!)
    expect(propres.filter(t => /recette|cookeo|&amp;| a l'/i.test(t))).toEqual([])
    expect(propres).toContain('Hachis parmentier')
    expect(propres).toContain('Poulet mariné à l\'indienne')
    expect(propres).toContain('Chili con carne traditionnel')
  })

  it('ôte « La meilleure recette de… » en tête, comme « Recette de… »', () => {
    expect(titrePropre('La meilleure recette de pâte à crêpes')).toBe('Pâte à crêpes')
    expect(titrePropre('Ma recette du boeuf bourguignon')).toBe('Boeuf bourguignon')
    expect(titrePropre('Les meilleures recettes de crêpes')).toBe('Crêpes')
    expect(titrePropre('La vraie recette des cannelés')).toBe('Cannelés')
    expect(titrePropre('Recette de la quiche lorraine')).toBe('Quiche lorraine')
    expect(titrePropre('La meilleure pâte à crêpes')).toBe('La meilleure pâte à crêpes')
  })

  it('ôte le slogan qu’une page met après le nom du plat', () => {
    expect(titrePropre('Gaufre de Liège : la gourmandise caramélisée venue de Belgique')).toBe('Gaufre de Liège')
    expect(titrePropre('Flans de butternut au parmesan au air fryer : l’entrée de Noël fondante'))
      .toBe('Flans de butternut au parmesan au air fryer')
    expect(titrePropre('Quiche lorraine maison : la meilleure recette')).toBe('Quiche lorraine maison')
    expect(titrePropre('Croque-monsieur - Le classique')).toBe('Croque-monsieur')
    // Après une virgule, la suite est souvent le plat lui-même.
    expect(titrePropre('Saumon, la sauce à l’aneth')).toBe('Saumon, la sauce à l’aneth')
    expect(titrePropre('Poulet : sauce moutarde')).toBe('Poulet : sauce moutarde')
  })

  it('ôte la marque du robot que jow.fr colle au plat', () => {
    expect(titrePropre('Soupe de lentilles & patates douces - CookExpert')).toBe('Soupe de lentilles & patates douces')
    expect(titrePropre('Risotto aux champignons - Cook Expert')).toBe('Risotto aux champignons')
    expect(titrePropre('Bouillon de la Mamma - Digicook')).toBe('Bouillon de la Mamma')
  })

  it('ôte la marque du distributeur que jow.fr sème dans le plat', () => {
    expect(titrePropre('Bouillon de légumes U façon ramen, oeufs U Bleu-Blanc-Cœur pochés et croûtons U'))
      .toBe('Bouillon de légumes façon ramen, oeufs pochés et croûtons')
    expect(titrePropre('Brochettes de poulet en U')).toBe('Brochettes de poulet en U')
    expect(titrePropre('Ultra moelleux au chocolat')).toBe('Ultra moelleux au chocolat')
  })

  it('ôte « Recette express de… » et ses semblables en tête', () => {
    expect(titrePropre('Recette express de tartiflette au reblochon (cuisson des pommes de terre au micro-ondes)'))
      .toBe('Tartiflette au reblochon (cuisson des pommes de terre au micro-ondes)')
    expect(titrePropre('Recettes faciles de crêpes')).toBe('Crêpes')
    expect(titrePropre('Recette poulet de Bresse')).toBe('Recette poulet de Bresse')
  })

  it('ôte la réclame « Recette inspirée de… » et le nombre de portions que HelloFresh collent au plat', () => {
    expect(titrePropre('Camembert coulant, granola & chutney incandescent Recette inspirée de Méga-Camérupt | 4 portions'))
      .toBe('Camembert coulant, granola & chutney incandescent')
    expect(titrePropre('Tarte aux pommes | 6 personnes')).toBe('Tarte aux pommes')
    expect(titrePropre('Pizza | 4 fromages')).toBe('Pizza | 4 fromages')
    expect(titrePropre('Salade 4 portions de légumes')).toBe('Salade 4 portions de légumes')
  })

  it('ôte le nombre de portions collé au plat sans séparateur (verif-monde-recettes, tour 10)', () => {
    expect(titrePropre('Chocolat chaud maison & sablés aux amandes 4 portions'))
      .toBe('Chocolat chaud maison & sablés aux amandes')
    expect(titrePropre('Tarte aux pommes pour 6 personnes')).toBe('Tarte aux pommes')
    expect(titrePropre('Pizza 4 fromages')).toBe('Pizza 4 fromages')
  })

  it('ôte le pseudonyme collé après une précision entre parenthèses', () => {
    expect(titrePropre('Pâte à pizza en MAP (machine à pain) de fanny')).toBe('Pâte à pizza en MAP (machine à pain)')
    expect(titrePropre('Gâteau (sans gluten) de Savoie')).toBe('Gâteau (sans gluten) de Savoie')
    expect(titrePropre('Soupe de carottes')).toBe('Soupe de carottes')
  })
})
