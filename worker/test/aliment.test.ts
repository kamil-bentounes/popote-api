import { describe, it, expect, beforeAll } from 'vitest'
import { readFileSync } from 'node:fs'
import { SYNONYMES, indexer, rattacher, SEUIL, type AlimentIndexe } from '../src/aliment'
import { analyser } from '../src/ingredient'

let index: AlimentIndexe[]
beforeAll(() => {
  const ciqual = JSON.parse(readFileSync(new URL('../../seed/ciqual.json', import.meta.url), 'utf8'))
  index = indexer(ciqual.map((a: any) => ({ id: a.code, name: a.nom, state: a.etat })))
})

const nom = (s: string) => rattacher(s, index)?.nom ?? null

describe('rattachement à CIQUAL', () => {
  it('retrouve les aliments simples', () => {
    expect(nom('oignon')).toMatch(/oignon/i)
    expect(nom('carotte')).toMatch(/carotte/i)
    expect(nom('lentilles corail')).toMatch(/lentille/i)
  })

  it('préfère le cru quand la recette ne précise rien', () => {
    const r = rattacher('poulet', index, { prefereCru: true })
    expect(r).not.toBeNull()
    expect(r!.nom).toMatch(/poulet/i)
  })

  it('évite les préparations industrielles', () => {
    // « Poulet au curry, préemballé » ne doit pas gagner contre une viande simple.
    expect(nom('blanc de poulet')).not.toMatch(/pr[ée]emball|appertis/i)
    expect(nom('tomate')).not.toMatch(/pr[ée]emball/i)
  })

  it('ignore les mots vides et la casse', () => {
    expect(nom('de la Farine')).toBe(nom('farine'))
    expect(nom('des OIGNONS bio')).toMatch(/oignon/i)
  })

  // ⚠️ Le point qui compte : refuser vaut mieux que rattacher au hasard.
  it('ne rattache PAS ce qu\'il ne reconnaît pas', () => {
    for (const s of ['zblorg', 'xyzzy quelque chose', 'ustensile']) {
      expect(rattacher(s, index), s).toBeNull()
    }
  })

  it('rend un score, et il est au-dessus du seuil', () => {
    const r = rattacher('courgette', index)
    expect(r!.score).toBeGreaterThanOrEqual(SEUIL)
    expect(r!.score).toBeLessThanOrEqual(1)
  })

  // ⚠️ Régression réelle : NFD ne décompose pas les ligatures, donc « Œuf »
  // devenait « uf » et l'ingrédient le plus courant des recettes ne trouvait rien.
  // Le correctif a fait gagner 2 points de rattachement sur tout le corpus.
  it('gère les ligatures Œ et Æ', () => {
    expect(nom('Œuf'), 'la ligature Œ doit être décomposée').toMatch(/oeuf|œuf/i)
    expect(nom('oeuf')).toMatch(/oeuf|œuf/i)
    expect(nom('ŒUFS')).toMatch(/oeuf|œuf/i)
  })

  it('accepte les pluriels', () => {
    expect(nom('oignons')).toMatch(/oignon/i)
    expect(nom('poireaux')).toMatch(/poireau/i)
    expect(nom('carottes')).toMatch(/carotte/i)
  })

  it('traduit les noms usuels que CIQUAL nomme autrement', () => {
    expect(nom('maïzena')).toMatch(/amidon|ma[ïi]s/i)
    expect(nom('cassonade')).toMatch(/sucre/i)
  })

  it('le foodId permet de retrouver les nutriments', () => {
    const r = rattacher('lentille verte', index)
    expect(r!.foodId).toMatch(/^\d+$/)
  })

  // Essai du 14/12/2026 : « viande » en tête choisissait « Viande des Grisons ».
  it('lit la viande d’un animal comme cet animal', () => {
    expect(nom('Viande de boeuf')).toMatch(/^Boeuf, /)
    expect(nom('viande de porc')).toMatch(/^Porc, /)
    expect(nom('Viande d’agneau')).toMatch(/^Agneau, /)
    expect(nom('Viande de boeuf hachée')).toMatch(/^Boeuf, steak haché /)
    expect(nom('viande des Grisons')).toBe('Viande des Grisons')
  })

  it('lit un bouquet garni comme des herbes, pas comme une brick garnie', () => {
    expect(nom('Bouquet garni')).toBe('Herbes aromatiques fraîches (aliment moyen)')
  })

  // Essai du 15/12/2026 : « 1 coeur de céleri » rendait « Coeur, porc, cru », sûr.
  it('lit le coeur d’un légume comme ce légume, et celui d’un animal comme un abat', () => {
    expect(nom('coeur de céleri')).toBe('Céleri branche, cru')
    expect(nom('cœurs de laitue')).toBe('Laitue, crue')
    expect(nom('coeurs d’artichaut')).toMatch(/^Artichaut, /)
    expect(nom('coeur de bœuf')).toBe('Coeur, boeuf, cru')
    expect(nom('coeurs de poulet')).toBe('Coeur, poulet, cru')
    expect(nom('cœurs de palmier')).toBe('Coeur de palmier, appertisé, égoutté')
    expect(nom('coeur')).toBeNull()
  })

  // Vérification du 15/12/2026 : « pain de mie » rendait le pain au son, « maïs doux » l'épi cuit.
  it('lit un aliment sans précision comme sa forme de tous les jours', () => {
    expect(nom('pain de mie')).toBe('Pain de mie, courant')
    expect(nom('pain de mie complet')).toBe('Pain de mie, complet')
    expect(nom('maïs doux')).toBe('Maïs doux, appertisé, égoutté')
  })

  // Vérification du 16/12/2026 : « Salade verte, crue, sans assaisonnement » était pénalisée comme assaisonnée.
  it('ne reproche pas à un aliment ce que son nom nie', () => {
    expect(nom('salade verte')).toBe('Salade verte, crue, sans assaisonnement')
    expect(nom('thé vert')).toBe('Thé vert, infusé, non sucré')
    expect(nom('spécialité fromagère à tartiner')).not.toMatch(/aromatisée/)
  })
})

describe('un mot écrit que l’aliment ne porte pas', () => {
  const trouve = (s: string, noms: string[]) =>
    rattacher(s, indexer(noms.map(name => ({ id: name, name, state: 'cru' }))))

  // Vérification du 17/12/2026 sur le catalogue : un mot commun suffisait, et l'aliment rattaché à tort
  // était compté sans question.
  it('fait passer devant l’aliment qui les porte tous', () => {
    expect(nom('purée de pommes de terre')).toBe('Pomme de terre, purée (aliment moyen)')
    expect(trouve('purée de pommes de terre', ['Purée de pommes', 'Pomme de terre, purée, préparée'])?.nom)
      .toBe('Pomme de terre, purée, préparée')
  })

  it('laisse un doute quand aucun ne les porte', () => {
    expect(rattacher('vinaigre de framboise', index)).toMatchObject({ nom: 'Vinaigre', score: 0.799 })
    expect(rattacher('épices douces', index)?.score).toBeLessThan(0.8)
  })

  it('ne prend pas une autre couleur que celle écrite', () => {
    expect(trouve('vin blanc sec', ['Vin rouge sec', 'Vin, aliment moyen'])?.nom).toBe('Vin, aliment moyen')
    expect(trouve('vin blanc sec', ['Vin rouge sec'])?.score).toBeLessThan(0.8)
  })

  it('reconnaît les noms que le catalogue écrit', () => {
    expect(rattacher('vinaigre de vin blanc', index)).toMatchObject({ nom: 'Vinaigre', score: 1 })
    expect(rattacher('piment d’Espelette', index)?.nom).toBe('Poivre de Cayenne ou piment de Cayenne')
    expect(rattacher('farine blanche', index)?.nom).toBe('Farine de blé tendre ou froment T55 (pour pains)')
    expect(rattacher('crème liquide entière', index)?.nom).toBe('Crème de lait, 30% MG, semi-épaisse, UHT')
    expect(rattacher('courge butternut', index)?.nom).toBe('Courge doubeurre (butternut), pulpe, crue')
  })

  // Vérification du 17/12/2026 sur 42 recettes du catalogue : ces lignes restaient à confirmer, ou à côté.
  it('reconnaît sûrement les aliments courants, tels que les recettes les écrivent', () => {
    const sur = (ligne: string) => {
      const lue = analyser(ligne)
      const trouve = rattacher(lue.aliment, index, { etats: lue.etats })
      return trouve && trouve.score >= 0.8 ? trouve.nom : null
    }
    expect(sur('85 g Riz')).toBe('Riz blanc, cru')
    expect(sur('150 g de riz (cuit)')).toBe('Riz blanc, cuit, non salé')
    expect(sur('80 g de farine T55')).toBe('Farine de blé tendre ou froment T55 (pour pains)')
    expect(sur('125 g de mozzarella')).toBe('Mozzarella au lait de vache')
    expect(sur('100 g Lard fumé')).toBe('Lardon fumé, cru')
    expect(sur('ciboulette')).toBe('Ciboule ou Ciboulette, fraîche')
    expect(sur('2 oeufs battus')).toBe('Oeuf, cru')
    expect(sur('Viande hachée au bœuf')).toBe('Boeuf, steak haché 15% MG, cru')
    expect(sur("Jaune d'œuf(s)")).toBe("Oeuf, jaune (jaune d'oeuf), cru")
    expect(sur('2 pièce(s) Deux oignons')).toBe('Oignon, cru')
    expect(sur('1 pièce(s) Gousse(s) de vanille')).toBe('Vanille, gousse')
    expect(sur('2 cs de tahini')).toBe('Tahin ou Purée de sésame')
  })

  // Vérification du 17/12 (tour 5) : ces lignes tombaient sur un autre aliment que celui écrit.
  it('choisit sûrement l’aliment courant que la ligne nomme', () => {
    const sur = (ligne: string) => {
      const lue = analyser(ligne)
      const trouve = rattacher(lue.aliment, index, { etats: lue.etats })
      return trouve && trouve.score >= 0.8 ? trouve.nom : null
    }
    expect(sur('100 g Sucre semoule')).toBe('Sucre blanc')
    expect(sur('50 g de beurre mou')).toBe('Beurre à 82% MG, doux')
    expect(sur('50 g de beurre pommade')).toBe('Beurre à 82% MG, doux')
    expect(sur('1 Branche de céleri')).toBe('Céleri branche, cru')
    expect(sur('1 Pamplemousse')).toBe('Pomelo (dit Pamplemousse), pulpe, cru')
    expect(sur('Coriandre (facultatif)')).toBe('Coriandre, fraiche')
    expect(sur('1 Bouquet garni')).toBe('Herbes aromatiques fraîches (aliment moyen)')
    expect(sur('4 Pomme(s)')).toBe('Pomme, pulpe, crue')
    expect(sur('1.2 kg Poissons')).toBe('Poisson cuit (aliment moyen)')
    expect(sur('1.5 kg Canard')).toBe('Canard, viande et peau, cru')
    expect(sur('10 cl Fond de volaille')).toBe('Bouillon de volaille, déshydraté reconstitué')
    expect(sur('200 g de gruyère râpé')).toBe('Gruyère')
  })

  // Vérification du 18/12 sur un ticket : « tahin » ne trouvait rien, des pâtes nommées par leur forme non
  // plus, et « pâtes coquillettes » rendait un pâté.
  it('reconnaît sûrement le nom courant que CIQUAL ne porte pas', () => {
    const sur = (ecrit: string) => {
      const trouve = rattacher(ecrit, index)
      return trouve && trouve.score >= 0.8 ? trouve.nom : null
    }
    expect(sur('tahin')).toBe('Tahin ou Purée de sésame')
    expect(sur('coquillettes')).toBe('Pâtes sèches standard, crues')
    expect(sur('pâtes coquillettes')).toBe('Pâtes sèches standard, crues')
    expect(sur('penne rigate')).toBe('Pâtes sèches standard, crues')
  })

  it('lit « sel et poivre » comme un assaisonnement', () => {
    expect(rattacher('Sel et poivre', index)).toMatchObject({ nom: expect.stringMatching(/^Sel blanc/), score: 1 })
    expect(rattacher('Poivre et sel', index)).toMatchObject({ nom: 'Poivre noir, poudre', score: 1 })
  })

  it('choisit d’abord l’aliment que la recette veut dire', () => {
    expect(nom('Chair de tomates')).toBe('Tomate, pulpe, appertisée')
    expect(nom('Salade en sachet')).toBe('Salade verte, crue, sans assaisonnement')
    expect(nom(analyser('75 g de gingembre frais').aliment)).toBe('Gingembre, racine crue')
    expect(nom('gingembre en poudre')).toBe('Gingembre, poudre')
  })

  // Vérification finale du 17/12 : bien trouvés mais à confirmer, ou un voisin de nom en premier.
  it('reconnaît sûrement l’aliment écrit, et pas un voisin de nom', () => {
    const lu = (ligne: string) => {
      const lue = analyser(ligne)
      return rattacher(lue.aliment, index, { etats: lue.etats })
    }
    const sur = (ligne: string) => {
      const trouve = lu(ligne)
      return trouve && trouve.score >= 0.8 ? trouve.nom : null
    }
    expect(sur('2 tran. Jambon cru')).toBe('Jambon cru')
    expect(sur('1/4 gou. Ail')).toBe('Ail, cru')
    expect(sur('1/10 bou. Menthe')).toBe('Menthe, fraîche')
    expect(sur('1 pinc. Paprika')).toBe('Paprika')
    expect(sur('Filet de sole')).toBe('Sole, crue')
    expect(sur('400 g de lieu noir sans la peau')).toBe('Lieu noir, cru')
    expect(sur('4 oeufs moyens extra frais')).toBe('Oeuf, cru')
    expect(sur('Œuf plein air')).toBe('Oeuf, cru')
    expect(sur('1 pincée de muscade')).toBe('Noix de muscade')
    expect(sur('1 c. à café de bicarbonate de sodium')).toBe('Bicarbonate de soude')
    expect(sur('quelques brins de coriandre')).toBe('Coriandre, fraiche')
    expect(lu('600 g de bourguignon')?.nom).toBe('Boeuf, à bourguignon ou pot-au-feu, cru')
    expect(lu('800 g de boeuf à braiser')?.nom).toBe('Boeuf, à bourguignon ou pot-au-feu, cru')
    expect(lu('30 g de beurre de noisettes')?.nom).toBe('Noisette')
    expect(lu('1 boite 1/2 de petit pois fin étuvé')?.nom).toBe('Petits pois, appertisés, égouttés')
    expect(lu('1 botte de petits oignons')?.nom).toBe('Oignon, cru')
    expect(lu('1 briquette de crème liquide')?.nom).toBe('Crème de lait, 30% MG, semi-épaisse, UHT')
    expect(lu('1 petit pot de crème')?.nom).toBe('Crème de lait, 30% MG, semi-épaisse, UHT')
    expect(lu('1 c. à soupe de pâte d\'olive')?.nom).toBe('Tapenade')
    expect(lu('Graines de courge')?.nom).toBe('Cucurbitacées, graine')
    expect(lu('100 g de purée de fraise')?.nom).toBe('Fraise, crue')
    expect(lu('Baie rose')?.nom).toBe('Epice (aliment moyen)')
    expect(lu('1 c. à café de poivre vert')?.nom).toBe('Poivre noir, poudre')
  })

  // Vérification finale du 18/12 : le concentré de tomates rendait la tomate crue, sûre, et la pâte de tomates
  // un pâté, à confirmer.
  it.each([
    'concentré de tomates', 'concentré de tomate', 'pâte de tomates', '30 ml de pâte de tomates',
    '2 c. à soupe de concentré de tomates',
    // Concentré, il est en boîte : écrit, l’état lève la pénalité d’appertisé (il restait à 0,54).
    'tomate concentrée', '100 g de tomates concentrées',
  ])('lit « %s » comme le concentré de tomates, sûrement', (ligne) => {
    const lue = analyser(ligne)
    const trouve = rattacher(lue.aliment, index, { etats: lue.etats })
    expect(trouve?.nom).toBe('Tomate, concentré, appertisé')
    expect(trouve?.score).toBeGreaterThanOrEqual(0.8)
  })

  // Vérification finale du 18/12 : « 2 Filet(s) de Poulet jaune » (jow) rendait le pilon, sûr ; « jaune » y
  // est une race, pas une couleur, et cachait le poulet du synonyme.
  it.each([
    ['2 Filet(s) de Poulet jaune', 'Poulet, filet, sans peau, cru'],
    ['400 g Filet(s) de Poulet jaune', 'Poulet, filet, sans peau, cru'],
    ['1 poulet jaune', 'Poulet, filet, sans peau, cru'],
    ['2 cuisses de poulets jaunes', 'Poulet, cuisse, viande et peau, cru'],
  ])('lit « %s » comme le poulet : %s, sûrement', (ligne, attendu) => {
    const lue = analyser(ligne)
    const trouve = rattacher(lue.aliment, index, { etats: lue.etats })
    expect(trouve?.nom).toBe(attendu)
    expect(trouve?.score).toBeGreaterThanOrEqual(0.8)
  })
})

// Deuxième vérification du 17/12/2026 sur 37 recettes du catalogue : 36 « Valeurs inconnues », dont des
// aliments bien trouvés restés à confirmer parce que CIQUAL range les mots écrits dans la queue du nom.
describe('un premier sans rival', () => {
  const lu = (ligne: string) => {
    const lue = analyser(ligne)
    return rattacher(lue.aliment, index, { etats: lue.etats })
  }

  it('est sûr quand il porte tous les mots écrits, sauf ceux qui le décrivent', () => {
    expect(lu('600 g de filet mignon de porc')).toMatchObject({ nom: 'Porc, filet mignon, cru', score: 0.8 })
    expect(lu('1 pièce(s) Feuille de laurier')).toMatchObject({ nom: 'Laurier, feuille', score: 0.8 })
    expect(lu('2 Blancs de poireaux')).toMatchObject({ nom: 'Poireau, cru', score: 0.8 })
    expect(lu("1 pièce(s) Tête d'ail")).toMatchObject({ nom: 'Ail, cru', score: 0.8 })
    expect(lu('1/2 bouquet persil plat')).toMatchObject({ nom: 'Persil, frais', score: 0.8 })
    expect(lu("2 cuillères à soupe de miel d'acacia")).toMatchObject({ nom: 'Miel', score: 0.8 })
    expect(lu('12 carottes nantaises, coupées en deux sur la longueur')).toMatchObject({
      nom: 'Carotte, crue',
      score: 0.8,
    })
  })

  it('reste à confirmer quand un autre le vaut, qu’il est préparé ou que sa tête dit autre chose', () => {
    expect(lu('300 g de filet de saumon')?.score).toBeLessThan(0.8)
    expect(lu('10 g Harissa')?.score).toBeLessThan(0.8)
    expect(lu('10 cl Crème allégée')?.score).toBeLessThan(0.8)
    expect(lu('50 g de lard salé')?.score).toBeLessThan(0.8)
  })

  it('ne rend pas sûr un synonyme qui laisse un doute', () => {
    expect(rattacher('lentilles', index)?.score).toBeLessThan(0.8)
  })
})

// Vérification du 18/12, tour 8 : sur 64 recettes du catalogue, 56 sans valeurs. Le nom courant que CIQUAL
// écrit autrement, le voisin de nom pris pour l'aliment, la description que CIQUAL ne porte pas.
describe('les lignes courantes du catalogue', () => {
  const lu = (ligne: string) => {
    const lue = analyser(ligne)
    return rattacher(lue.aliment, index, { etats: lue.etats })
  }

  it.each([
    ['45 ml (3 c. à soupe) de moutarde de Dijon', 'Moutarde'],
    ['60 g (1/2 tasse) de fromage feta émietté', 'Fromage type feta, au lait de vache'],
    ['250 g Petits oignons botte', 'Oignon, cru'],
    ['20 g (1/4 tasse) de fromage parmesan frais râpé finement', 'Parmesan'],
    ['1 pâte feuilletée toute faite ou fait maison', 'Pâte feuilletée, matière grasse végétale, crue'],
    ['12 carottes nantaises, coupées en deux sur la longueur', 'Carotte, crue'],
    ['5 belles échalotes', 'Échalote, crue'],
    ['2 pommes de terre à chair jaune moyennes non pelées, tranchées', 'Pomme de terre, sans peau, crue'],
    ['1 cuillère à soupe de concentré de tomates', 'Tomate, concentré, appertisé'],
    ['30 ml (2 c. à soupe) de pâte de tomates', 'Tomate, concentré, appertisé'],
    ['2,5 ml (1/2 c. à thé) de grains de poivre rose', 'Epice (aliment moyen)'],
    ['225 g (1/2 lb) de champignons blancs, coupés', 'Champignon de Paris ou champignon de couche, cru'],
    ['200 g de champignons', 'Champignon de Paris ou champignon de couche, cru'],
    ['1,4 kg (3 lb) de rôti de palette de boeuf désossé, coupé', 'Boeuf, paleron, cru'],
    ['180 ml (3/4 tasse) de crème 35 %', 'Crème de lait, 30% MG, semi-épaisse, UHT'],
    ['625 ml (2 1/2 tasses) de crème 35 % à fouetter', 'Crème de lait, 30% MG, semi-épaisse, UHT'],
    ['5 ml (1 c. à thé) d’extrait de vanille', 'Vanille, extrait aqueux'],
    ['15 ml (1 c. à soupe) de feuilles de sauge ciselées', 'Sauge, fraîche'],
    ["40 g de poudre d'amandes", 'Amande, mondée, émondée ou blanchie'],
    ['1 sachet(s) Noix concassées', 'Noix, séchée, cerneaux'],
    ['10 ml (2 c. à thé) de garam masala', 'Epice (aliment moyen)'],
    ['1 cuillère à soupe de ras el hanout', 'Epice (aliment moyen)'],
    ['2 c-a-soupe miel', 'Miel'],
    ['1 ml (1/4 c. à thé) de poudre à pâte', 'Levure chimique ou Poudre à lever'],
    ['5 ml (1 c. à thé) de sauce soya', 'Sauce soja, préemballée'],
    ['450 g (1 lb) de boeuf haché mi-maigre', 'Boeuf, steak haché 20% MG, cru'],
    ['1 cuil. à café Piment doux', 'Paprika'],
    ['160 g chocolat noir amer', 'Chocolat noir à 70% cacao minimum, extra, dégustation, tablette'],
    ["200 g d'orge perlé", 'Orge perlée, crue'],
    ['200 g (7 oz) de pleurotes, déchirés', 'Champignon, pleurote, crue'],
    ['1,5 litre (6 tasses) de bouillon de champignons', 'Bouillon de légumes, déshydraté reconstitué'],
    ['2,5 ml (1/2 c. à thé) de piment de la Jamaïque moulu', 'Epice (aliment moyen)'],
    ['5 cuil. à soupe NUTELLA®', 'Pâte à tartiner chocolat et noisette'],
    ["8 Chamallow (Marshmallow, j'ai utilise 16 petits)", 'Guimauve ou marshmallow'],
    ['375 ml (1 1/2 tasse) de prosecco ou autre vin mousseux sec, froid', 'Vin blanc mousseux'],
    ['30 ml (2 c. à soupe) de limoncello (voir note)', 'Liqueur'],
    ['poivre du moulin, au goût', 'Poivre noir, poudre'],
    ['selon le goût Poivre et sel', 'Poivre noir, poudre'],
    ['1 gousse de vanille de Madagascar', 'Vanille, gousse'],
    ["8 g Filet(s) d'anchois", "Anchois, filets à l'huile, semi-conserve, égoutté"],
    ["1 cuillère à café d'épice cinq parfums", 'Epice (aliment moyen)'],
    // Banc du 18/12, tour 4 : 95 fiches sur 122 sans valeurs.
    ["2 gousses d'ail écrasées", 'Ail, cru'],
    ['100 g de sucre fin', 'Sucre blanc'],
    ['100 g de beurre + une noix pour le moule', 'Beurre à 82% MG, doux'],
    ['200 g de chocolat pâtissier', 'Chocolat noir à 40% de cacao minimum, à pâtisser, tablette'],
    ['1 càs Yaourt Grec', 'Yaourt à la grecque, nature'],
    ['origan', 'Origan, séché'],
    ['1 pincée de herbes de Provence', 'Herbes de Provence, séchées'],
    ['1 bonne pincée de sel', 'Sel blanc alimentaire, iodé, non fluoré (marin, ignigène ou gemme)'],
    ['sel de Guérande', 'Sel marin gris, non iodé, non fluoré'],
    ['1 belle branche de thym', 'Thym, frais'],
    ['persil pour décorer', 'Persil, frais'],
    ['1 cuillère à soupe d’Armagnac', 'Eau de vie de vin, type armagnac, cognac'],
    ['30 ml (2 c. à soupe) de kirsch', 'Eau de vie'],
    ['1 sachet(s) Paprika fumé en poudre', 'Paprika'],
    ['1 sachet(s) Épices mexicaines', 'Epice (aliment moyen)'],
    ['4 cuillères à soupe de nuoc mam', 'Sauce Nuoc Mâm ou Sauce au poisson, préemballée'],
    ['1 cuillère à café de chili en poudre', 'Poivre de Cayenne ou piment de Cayenne'],
    ['1 bouillon de poule', 'Bouillon de volaille, déshydraté reconstitué'],
    ['Morille', 'Champignon, morille, crue'],
    // Vérification du 18/12, tour 10 : 32 fiches du catalogue sur 37 sans valeurs.
    ['180 g de riz arborio', 'Riz blanc, cru'],
    ['500 g Grenailles', 'Pomme de terre, sans peau, crue'],
    ['1 kg de petites pommes de terre grenailles', 'Pomme de terre, sans peau, crue'],
    ['180 g Linguine', 'Pâtes sèches standard, crues'],
    ['1 pièce(s) Burrata', 'Mozzarella au lait de vache'],
    ['2 rouleaux de pâte feuilletée', 'Pâte feuilletée, matière grasse végétale, crue'],
    ['200 g couscous moyen', 'Graine de couscous (semoule de blé dur précuite), crue'],
    ['300 g de farine de semoule', 'Semoule de blé dur, crue'],
    ['150 g mie de pain rassis', 'Pain, baguette, courante'],
    ['150 g foie gras mi-cuit', 'Foie gras, canard, entier, cuit'],
    ['1 bouteille banyuls', 'Vin doux'],
    ['1 morceau macis', 'Noix de muscade'],
    ['1 pièce(s) Citronnelle fraîche', 'Herbes aromatiques fraîches (aliment moyen)'],
    ['1 pièce(s) Pak choï', 'Chou chinois ou pak-choi ou pé-tsai, cru'],
    ['100 g Champignons bruns', 'Champignon de Paris ou champignon de couche, cru'],
    ['50 g Pins', 'Pignon de pin'],
    ['2 brique(s) Crème à fouetter', 'Crème de lait, 30% MG, semi-épaisse, UHT'],
    ['50 ml Crème fleurette', 'Crème de lait, 30% MG, semi-épaisse, UHT'],
    ['⅗ pot(s) Crème épaisse', 'Crème de lait, 30% MG, épaisse, rayon frais'],
    ['1 cm Gingembre frais', 'Gingembre, racine crue'],
    ['1 sachet(s) Sauce poisson', 'Sauce Nuoc Mâm ou Sauce au poisson, préemballée'],
    ['1 sachet(s) Ail des ours', 'Herbes aromatiques fraîches (aliment moyen)'],
    ['100 g Pépites de chocolat noir', 'Chocolat noir à 40% de cacao minimum, à pâtisser, tablette'],
    ['6 pièce(s) Mini tortillas', 'Tortilla souple (à garnir), à base de blé'],
    ['1 belle pintade label rouge vidée et attachée.', 'Pintade, crue'],
    ['3 cuillerées eau chaude', 'Eau du robinet'],
    ['1 à 2 morceaux sucre de canne selon le goût', 'Sucre roux'],
    ['400 g tomate roma ou coeur de boeuf', 'Tomate, crue'],
    ['1 unité tomate mûre coupée en petits dés', 'Tomate, crue'],
    ['2 unité oignon haché très menu', 'Oignon, cru'],
    ['oignon couper en petit morceau', 'Oignon, cru'],
    ['24 à 32 unité figue violette (3 à 4 par personne)', 'Figue, crue'],
    ['1 fragment bâton de cannelle', 'Cannelle, poudre'],
    ['50 gr de farne', 'Farine de blé tendre ou froment T55 (pour pains)'],
    ['1 pièce(s) Pâte à tarte', 'Pâte brisée, crue'],
    ['1 pot(s) Fromage frais aux herbes', 'Spécialité fromagère non affinée à tartiner environ 30-40 % MG aromatisée (ex: ail et fines herbes)'],
    ['150 g Pâte de spéculoos', 'Spéculoos'],
    ['250 g Fondant blanc', 'Sucre blanc'],
  ])('%s', (ligne, attendu) => {
    const trouve = lu(ligne)
    expect(trouve?.nom).toBe(attendu)
    expect(trouve?.score).toBeGreaterThanOrEqual(0.8)
  })
})

// Vérification du 17/12, tour 7 : la marque, la destination, la préparation après une virgule, le mot nié et la
// coquille ne nomment pas l'aliment ; à score égal, le fruit séché que la ligne ne demande pas passe après le
// frais. CIQUAL n'a ni couenne ni sucre de canne : la poitrine qui la porte, le sucre roux.
describe('le premier choix est l’aliment que la ligne écrit', () => {
  const lu = (ligne: string) => {
    const lue = analyser(ligne)
    return rattacher(lue.aliment, index, { etats: lue.etats })?.nom
  }

  it.each([
    ['200 g de couenne de porc', 'Porc, poitrine, crue'],
    ['5 tranches fines de jambon blanc', 'Jambon cuit, supérieur'],
    ['4 Œuf(s) plein air U Bleu-Blanc-Cœur', 'Oeuf, cru'],
    ['400 g Filet(s) de Poulet jaune NA U Bleu-Blanc-Cœur', 'Poulet, filet, sans peau, cru'],
    ['200 g de crème liquide entière ( 30% de MG ) pour la mousse', 'Crème de lait, 30% MG, semi-épaisse, UHT'],
    ['225 g (1 tasse) de beurre non salé, froid et coupé en dés', 'Beurre à 82% MG, doux'],
    ['300 g (2 tasses) de farine tout usage non blanchie', 'Farine de blé tendre ou froment T55 (pour pains)'],
    ['750 ml (3 tasses) de bouillon de poulet', 'Bouillon de volaille, déshydraté reconstitué'],
    ['100 g de sucre de canne blond', 'Sucre roux'],
    ['35 g (1/4 tasse) de sucre à glacer, et plus pour le service', 'Sucre blanc'],
    ['1 pièce(s) Demi-baguette', 'Pain, baguette, courante'],
    ['1 gros formage de chèvre frais ou plusieurs petits', 'Fromage de chèvre frais, au lait cru (type palet ou crottin frais)'],
    ['2 pêches', 'Pêche, pulpe et peau, crue'],
    ['2 pommes de terre non cuites', 'Pomme de terre, sans peau, crue'],
    ['2 citrons, le zeste râpé finement', 'Citron, zeste, cru'],
    ['15 g Noix de coco (râpée)', 'Noix de coco, amande, sèche'],
  ])('%s', (ligne, attendu) => {
    expect(lu(ligne)).toBe(attendu)
  })

  it('garde le fruit séché que la ligne écrit', () => {
    expect(lu('100 g de pêches sèches')).toBe('Pêche, sèche')
  })

  it('garde les mots niés d’un nom du référentiel écrit en entier', () => {
    expect(nom('Pâtes sèches standard, cuites, non salées')).toBe('Pâtes sèches standard, cuites, non salées')
  })

  it('rend le sucre de canne sûr sur le sucre roux, que CIQUAL ne dit pas de canne', () => {
    const lue = analyser('100 g de sucre de canne blond')
    expect(rattacher(lue.aliment, index, { etats: lue.etats })).toMatchObject({ nom: 'Sucre roux', score: 1 })
  })
})

describe('la table des synonymes', () => {
  it('n’a aucune clé en double', () => {
    /*
     * Un doublon dans un littéral d'objet est SILENCIEUX en JavaScript : la
     * seconde écrase la première, sans un mot. Deux s'étaient glissés à force
     * d'ajouter des entrées par vagues — ils étaient identiques, donc sans
     * conséquence, mais le suivant ne le sera pas.
     *
     * Le fichier se relit, parce que la table est un objet : à ce stade, les
     * doublons ont déjà disparu.
     */
    const source = readFileSync(new URL('../src/aliment.ts', import.meta.url), 'utf8')
    const bloc = source.slice(source.indexOf('export const SYNONYMES'))
    const cles = [...bloc.slice(0, bloc.indexOf('\n}\n')).matchAll(/^\s*'([^']+)':/gm)]
      .map(m => m[1])
    const vus = new Set<string>()
    const doubles = cles.filter(k => (vus.has(k) ? true : (vus.add(k), false)))
    expect(doubles, 'clés en double dans SYNONYMES').toEqual([])
    expect(cles.length, 'la table est vide : le test ne vérifie rien').toBeGreaterThan(20)
  })

  it('ne pointe que vers des aliments qui existent', () => {
    // Un synonyme qui vise un nom absent de CIQUAL ne fait rien — il retombe
    // silencieusement sur le rattachement ordinaire, et on croit l'avoir réglé.
    const perdus = Object.entries(SYNONYMES)
      .filter(([, cible]) => rattacher(cible, index) === null)
      .map(([k, v]) => `${k} → ${v}`)
    expect(perdus, 'synonymes sans aliment correspondant').toEqual([])
  })
})

describe('une pâte à tarte sans gluten', () => {
  it('n’est pas une pâte brisée : celle-ci porte le gluten que la ligne évite', () => {
    const lue = analyser('1 pièce(s) Pâte à tarte sans gluten')
    const trouve = rattacher(lue.aliment, index, { etats: lue.etats })
    expect(trouve === null || trouve.score < 0.8).toBe(true)
  })
})
