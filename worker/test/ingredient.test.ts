import { describe, it, expect } from 'vitest'
import { analyser } from '../src/ingredient'

const a = (s: string) => analyser(s)

describe('analyse des lignes d\'ingrédients', () => {
  it('lit une masse', () => {
    const r = a('250 g de farine')
    expect(r).toMatchObject({ qte: 250, unite: 'g', aliment: 'farine', forme: 'masse' })
  })

  it('lit un volume', () => {
    expect(a('15 cl de lait de soja')).toMatchObject({ qte: 15, unite: 'cl', forme: 'volume' })
  })

  it('reconnaît les graphies de la cuillère', () => {
    for (const s of ['2 c. à soupe d\'huile', '2 cuillères à soupe d\'huile',
                     '2 c.à.s d\'huile', '2 càs d\'huile']) {
      const r = a(s)
      expect(r.unite, s).toBe('c. à soupe')
      expect(r.qte, s).toBe(2)
      expect(r.forme, s).toBe('cuillere')
    }
  })

  it('distingue cuillère à café et à soupe', () => {
    expect(a('1 c. à café de levure').unite).toBe('c. à café')
    expect(a('1 c. à soupe de levure').unite).toBe('c. à soupe')
  })

  it('lit les cuillères abrégées sans accent (HelloFresh, « cs » et « cc »)', () => {
    expect(a('3 cs Huile d\'olive')).toMatchObject({ qte: 3, unite: 'c. à soupe', aliment: 'Huile d\'olive' })
    expect(a('2 cs de tahini')).toMatchObject({ qte: 2, unite: 'c. à soupe', aliment: 'tahini' })
    expect(a('1 cc Sucre')).toMatchObject({ qte: 1, unite: 'c. à café', aliment: 'Sucre' })
  })

  it('lit un compte sans unité', () => {
    expect(a('3 œufs')).toMatchObject({ qte: 3, unite: null, aliment: 'œufs', forme: 'compte' })
    expect(a('2 gousses d\'ail')).toMatchObject({ qte: 2, unite: 'gousse', forme: 'cuillere' })
  })

  it('lit les fractions et les intervalles', () => {
    expect(a('1/2 oignon').qte).toBe(0.5)
    expect(a('½ citron').qte).toBe(0.5)
    expect(a('1 1/2 c. à café de sel').qte).toBe(1.5)
    expect(a('60 à 70 g d\'eau froide').qte).toBe(65)   // le milieu de l'intervalle
  })

  it('accepte la virgule décimale française', () => {
    expect(a('2,5 kg de pommes de terre')).toMatchObject({ qte: 2.5, unite: 'kg', forme: 'masse' })
  })

  // ⚠️ Les 16 % mesurés : ces lignes n'ont AUCUNE quantité et ne doivent pas en inventer.
  it('ne devine rien quand il n\'y a pas de quantité', () => {
    for (const s of ['sel, poivre', 'romaine (ou laitue)', 'bacon émietté', 'parmesan râpé']) {
      const r = a(s)
      expect(r.qte, s).toBeNull()
      expect(r.forme, s).toBe('aucune')
    }
  })

  it('reconnaît les intertitres de section', () => {
    for (const s of ['Pour la pâte :', 'Pour la frangipane :', 'Garniture :']) {
      expect(a(s).forme, s).toBe('section')
    }
    expect(a('250 g de farine').forme).not.toBe('section')
  })

  it('sépare la préparation du nom de l\'aliment', () => {
    const r = a('2 gousses d\'ail finement hachées')
    expect(r.aliment).toBe('ail')
    expect(r.preparation).toMatch(/hach/)
  })

  it('lit l’adverbe et la taille avec la préparation, avant ou après', () => {
    for (const [ligne, aliment, preparation] of [
      ['1 oignon, haché finement', 'oignon', 'haché finement'],
      ['1 œuf, battu légèrement', 'œuf', 'battu légèrement'],
      ['2 oeufs légèrement battus', 'oeufs', 'légèrement battus'],
      ['4 gousses d’ail, râpées finement', 'ail', 'râpées finement'],
      ['1 clémentine, coupée en fines rondelles', 'clémentine', 'coupée en fines rondelles'],
    ]) {
      expect(a(ligne), ligne).toMatchObject({ aliment, preparation })
    }
  })

  it('garde « frais » ou « haché » quand CIQUAL en fait le nom de l’aliment', () => {
    for (const [ligne, aliment] of [
      ['20 cl de crème fraîche', 'crème fraîche'],
      ['100 g de fromage frais', 'fromage frais'],
      ['2 steaks hachés', 'steaks hachés'],
      ['500 g de viande hachée', 'viande hachée'],
      ['400 g de bœuf haché', 'bœuf haché'],
    ]) {
      expect(a(ligne), ligne).toMatchObject({ aliment, preparation: null })
    }
    expect(a('20 g de persil frais')).toMatchObject({ aliment: 'persil', preparation: 'frais' })
    expect(a('1 oignon haché')).toMatchObject({ aliment: 'oignon', preparation: 'haché' })
    expect(a('2 carottes coupées en dés')).toMatchObject({ aliment: 'carottes', preparation: 'coupées en dés' })
  })

  it('retire les alternatives entre parenthèses', () => {
    expect(a('1 oignon (ou 2 échalotes)').aliment).toBe('oignon')
  })

  it('garde le nom entier quand il contient un mot inconnu', () => {
    expect(a('400 g de tomates concassées').aliment).toMatch(/tomates/)
  })

  it('ne lit pas l’unité « bouquet » dans un bouquet garni', () => {
    expect(a('1 Bouquet garni')).toMatchObject({ qte: 1, unite: null, aliment: 'Bouquet garni' })
  })

  // Vérification du 17/12/2026 : le catalogue cuisineaz écrit « 2 gousse(s) Ail », et la ligne entière
  // restait le nom de l'aliment, à confirmer.
  it('lit les marques du pluriel entre parenthèses', () => {
    expect(a('1 pièce(s) Oignon(s)')).toMatchObject({ qte: 1, unite: null, aliment: 'Oignon', forme: 'compte' })
    expect(a('2 gousse(s) Ail')).toMatchObject({ qte: 2, unite: 'gousse', aliment: 'Ail' })
    expect(a("1 gousse(s) Gousse(s) d'ail")).toMatchObject({ qte: 1, unite: 'gousse', aliment: 'ail' })
    expect(a('2 Feuille(s) Laurier')).toMatchObject({ qte: 2, unite: 'feuille', aliment: 'Laurier' })
    expect(a('1 branche(s) Thym')).toMatchObject({ qte: 1, unite: 'branche', aliment: 'Thym' })
    expect(a('1 dose(s) Safran')).toMatchObject({ qte: 1, unite: 'dose', aliment: 'Safran' })
    expect(a('1 botte(s) Persil')).toMatchObject({ qte: 1, unite: 'botte', aliment: 'Persil' })
    expect(a('3 pièces de poireau')).toMatchObject({ qte: 3, unite: null, aliment: 'poireau' })
    expect(a('1 unité Oignon')).toMatchObject({ qte: 1, unite: null, aliment: 'Oignon', forme: 'compte' })
    expect(a('2 unités de citron vert')).toMatchObject({ qte: 2, unite: null, aliment: 'citron vert' })
  })

  it('ne prend ni une unité sans nombre pour l’aliment, ni « un peu » pour une quantité', () => {
    expect(a('pincée(s) Sel')).toMatchObject({ qte: null, unite: null, aliment: 'Sel', forme: 'aucune' })
    expect(a('une pincée de sel')).toMatchObject({ qte: 1, unite: 'pincée', aliment: 'sel' })
    expect(a('un peu de sel')).toMatchObject({ qte: null, unite: null, forme: 'aucune' })
  })

  it('pèse la ligne au poids écrit d’un contenant, et d’un seul', () => {
    expect(a('1 boîte de pois chiches (400 g)')).toMatchObject({ qte: 400, unite: 'g', forme: 'masse' })
    expect(a('1 boîte de pêches au sirop (environ 500 g)')).toMatchObject({ qte: 500, unite: 'g' })
    expect(a('2 boîtes de tomates (400 g)')).toMatchObject({ qte: 2, unite: 'boîte' })
    expect(a('1 boîte de pois chiches (ou 200 g secs)')).toMatchObject({ qte: 1, unite: 'boîte' })
    expect(a('1 oignon (150 g)')).toMatchObject({ qte: 1, unite: null })
  })

  it('garde ce qui précède « ou » et retire « moulu » du nom', () => {
    expect(a("1 cuillère d'huile d'olive ou beurre").aliment).toBe("huile d'olive")
    expect(a('1 c. à café Cannelle moulue')).toMatchObject({ aliment: 'Cannelle', preparation: 'moulue' })
  })

  it('retire « battu » du nom', () => {
    expect(a('2 oeufs battus')).toMatchObject({ qte: 2, aliment: 'oeufs', preparation: 'battus' })
  })

  it('lit la cuillère abrégée en « cuil. »', () => {
    expect(a('2 cuil. à soupe de sauce soja')).toMatchObject({ qte: 2, unite: 'c. à soupe', aliment: 'sauce soja' })
    expect(a('1 cuil. à café de cumin')).toMatchObject({ qte: 1, unite: 'c. à café', aliment: 'cumin' })
  })

  it('complète un nombre entier de la fraction sous un écrite après l’unité', () => {
    expect(a('1 boite 1/2 de petit pois fin étuvé')).toMatchObject({ qte: 1.5, unite: 'boîte', aliment: 'petit pois fin étuvé' })
    expect(a('2 sachets ½ de levure')).toMatchObject({ qte: 2.5, unite: 'sachet', aliment: 'levure' })
    expect(a('1,5 boîte 1/2 de petits pois')).toMatchObject({ qte: 1.5, aliment: '1/2 de petits pois' })
    expect(a('1 boîte 3/2 de petits pois')).toMatchObject({ qte: 1, aliment: '3/2 de petits pois' })
  })

  it('ne lit pas la puce d’une liste', () => {
    expect(a('- 2 oeufs')).toMatchObject({ brut: '- 2 oeufs', qte: 2, unite: null, aliment: 'oeufs' })
    expect(a('-3 flûtes de rosé')).toMatchObject({ qte: 3, unite: 'flûte', aliment: 'rosé' })
    expect(a('• 200 g de farine')).toMatchObject({ qte: 200, unite: 'g', aliment: 'farine' })
    expect(a('-2 verres à shot de sirop de figue')).toMatchObject({ qte: 2, unite: 'verre' })
  })

  // « fondu » retiré du nom emportait aussi « fond » : « Fond de volaille » se lisait « de volaille ».
  it('retire « fondu » du nom, mais garde un fond', () => {
    expect(a('50 g de beurre fondu')).toMatchObject({ aliment: 'beurre', preparation: 'fondu' })
    expect(a('10 cl Fond de volaille')).toMatchObject({ aliment: 'Fond de volaille', preparation: null })
  })

  it('lit les unités abrégées de jow', () => {
    expect(a('2 tran. Jambon cru')).toMatchObject({ qte: 2, unite: 'tranche', aliment: 'Jambon cru' })
    expect(a('1/4 gou. Ail')).toMatchObject({ qte: 0.25, unite: 'gousse', aliment: 'Ail' })
    expect(a('1/10 bou. Menthe')).toMatchObject({ qte: 0.1, unite: 'bouquet', aliment: 'Menthe' })
    expect(a('1 pinc. Paprika')).toMatchObject({ qte: 1, unite: 'pincée', aliment: 'Paprika' })
  })

  it('ne laisse pas la taille écrite devant l’unité la cacher', () => {
    expect(a('1 petit pot de crème')).toMatchObject({ unite: 'pot', aliment: 'crème' })
    expect(a('1 grosse poignée d\'épinards')).toMatchObject({ unite: 'poignée', aliment: 'épinards' })
    expect(a('2 gros oignons')).toMatchObject({ unite: null, aliment: 'gros oignons' })
    expect(a('1 gros bouquet garni')).toMatchObject({ unite: null, aliment: 'gros bouquet garni' })
    expect(a('1 bonne pincée de sel')).toMatchObject({ unite: 'pincée', aliment: 'sel' })
    expect(a('1 belle branche de thym')).toMatchObject({ unite: 'branche', aliment: 'thym' })
  })

  it('ne compte rien après « quelques », mais l’unité n’est pas l’aliment', () => {
    expect(a('quelques brins de coriandre')).toMatchObject({ qte: null, unite: null, aliment: 'coriandre', forme: 'aucune' })
  })

  it('retire du nom le calibre, l’élevage et « sans la peau »', () => {
    expect(a('400 g de lieu noir sans la peau')).toMatchObject({ aliment: 'lieu noir', preparation: 'sans la peau' })
    expect(a('2 pavés de saumon sans peau')).toMatchObject({ aliment: 'pavés de saumon', preparation: 'sans peau' })
    expect(a('300 g de cabillaud sans arêtes')).toMatchObject({ aliment: 'cabillaud', preparation: 'sans arêtes' })
    expect(a('4 oeufs moyens extra frais')).toMatchObject({ aliment: 'oeufs', preparation: 'moyens, extra frais' })
    expect(a('6 œufs de plein air')).toMatchObject({ aliment: 'œufs', preparation: 'de plein air' })
  })

  it('lit une briquette comme une unité', () => {
    expect(a('1 briquette de crème liquide')).toMatchObject({ qte: 1, unite: 'briquette', aliment: 'crème liquide' })
  })

  // Vérification du 17/12, tour 7 : la mesure entre parenthèses devant « de », l'adjectif de l'unité, ce qui suit
  // la première virgule, la destination et la marque du distributeur ne nomment pas l'aliment.
  it.each([
    ['225 g (1 tasse) de beurre non salé, froid et coupé en dés', 225, 'g', 'beurre non salé'],
    ['250 ml (1 tasse) d’eau, bouillante', 250, 'ml', 'eau'],
    ['5 tranches fines de jambon blanc', 5, 'tranche', 'jambon blanc'],
    ['1 c. à café rase de sel', 1, 'c. à café', 'sel'],
    ['200 g de crème liquide entière ( 30% de MG ) pour la mousse', 200, 'g', 'crème liquide entière'],
    ['4 Œuf(s) plein air U Bleu-Blanc-Cœur', 4, null, 'Œuf'],
    ['1 l Bouillon de légumes U', 1, 'l', 'Bouillon de légumes'],
    ['1 pièce(s) Demi-baguette', 0.5, null, 'baguette'],
    ["1 demi cuillère à café d'extrait de vanille", 0.5, 'c. à café', 'extrait de vanille'],
  ])('ne garde que l’aliment : %s', (ligne, qte, unite, aliment) => {
    expect(a(ligne)).toMatchObject({ qte, unite, aliment })
  })

  // Vérification du 18/12, tour 8 : marmiton abrège « c-a-soupe » ; ricardo écrit « émietté », « mondées »,
  // « fraîchement moulu », « non pelées », « du commerce », « au goût » et le poids du paquet après « de » ;
  // Jow écrit « selon le goût » en tête.
  it.each([
    ['2 c-a-soupe miel', 2, 'c. à soupe', 'miel'],
    ['1 c-a-café cumin (moulu)', 1, 'c. à café', 'cumin'],
    ['60 g (1/2 tasse) de fromage feta émietté', 60, 'g', 'fromage feta'],
    ['15 ml (1 c. à soupe) de feuilles de sauge ciselées', 15, 'ml', 'feuilles de sauge'],
    ['1 cuillère à soupe de noisettes concassées', 1, 'c. à soupe', 'noisettes'],
    ['105 g (3/4 tasse) de noisettes mondées (pelées), grillées', 105, 'g', 'noisettes'],
    ['35 g (1/4 tasse) de pistaches écalées, grillées', 35, 'g', 'pistaches'],
    ["Une poignée d'amandes effilées", 1, 'poignée', 'amandes'],
    ['1,4 kg (3 lb) de rôti de palette de boeuf désossé, coupé', 1.4, 'kg', 'rôti de palette de boeuf'],
    ['50 ml de jus de citron filtré', 50, 'ml', 'jus de citron'],
    ['2,5 ml (1/2 c. à thé) de poivre noir fraîchement moulu', 2.5, 'ml', 'poivre noir'],
    ['2 pommes de terre à chair jaune moyennes non pelées, tranchées', 2, null, 'pommes de terre à chair jaune'],
    ['1 pâte feuilletée toute faite ou fait maison', 1, null, 'pâte feuilletée'],
    ['1 rouleau de pâte brisée du commerce', 1, null, 'pâte brisée'],
    ['5 belles échalotes', 5, null, 'échalotes'],
    ['1 paquet de 12 g de morilles séchées', 12, 'g', 'morilles séchées'],
    ['1 pot de 680 g ou 540 ml de griottes', 680, 'g', 'griottes'],
    ['selon le goût Poivre et sel', null, null, 'Poivre et sel'],
    ['Sel au goût', null, null, 'Sel'],
    ['Glaçons à volonté', null, null, 'Glaçons'],
    // Banc du 18/12, tour 4 : « écrasées », ce qu'on ajoute après « + » et la décoration aussi.
    ["2 gousses d'ail écrasées", 2, 'gousse', 'ail'],
    ['100 g de beurre + une noix pour le moule', 100, 'g', 'beurre'],
    ['75 g de beurre + une noisette pour beurrer le plat', 75, 'g', 'beurre'],
    ['persil pour décorer', null, null, 'persil'],
    ['coriandre pour servir', null, null, 'coriandre'],
  ])('ne garde que l’aliment écrit autrement : %s', (ligne, qte, unite, aliment) => {
    expect(a(ligne)).toMatchObject({ qte, unite, aliment })
  })

  it.each([
    ['1 kg de pommes de terre belle de Fontenay', 'pommes de terre belle de Fontenay'],
    ['1 poire belle Hélène', 'poire belle Hélène'],
    ["100 g d'amandes mondées", 'amandes mondées'],
  ])('garde le calibre et la préparation qui nomment l’aliment : %s', (ligne, aliment) => {
    expect(a(ligne).aliment).toBe(aliment)
  })

  it.each([
    ['12 fines de claire', 'fines de claire'],
    ['250 g de beurre demi-sel', 'beurre demi-sel'],
    ['1 citron en U', 'citron en U'],
    ['Sel, poivre', 'Sel'],
    ['2 citrons, le zeste râpé', 'citrons, le zeste'],
    ['200 g de pâtes pour lardons', 'pâtes pour lardons'],
  ])('garde ce qui nomme l’aliment : %s', (ligne, aliment) => {
    expect(a(ligne).aliment).toBe(aliment)
  })

  // Vérification du 18/12, tour 10 : le rouleau, le morceau, le fragment et le bâton se comptent comme des pièces
  // de l'aliment ; la brique, le centimètre, la cuillerée et ⅗ n'étaient pas lus, et le nom gardait l'unité ;
  // « très menu », « couper » et « label rouge vidée et attachée » ne nomment pas l'aliment.
  it.each([
    ['2 rouleaux de pâte feuilletée', 2, null, 'pâte feuilletée'],
    ['1 morceau de gingembre', 1, null, 'gingembre'],
    ['1 à 2 morceaux sucre de canne selon le goût', 1.5, null, 'sucre de canne'],
    ['1 fragment bâton de cannelle', 1, null, 'cannelle'],
    ['2 bâtons de citronnelle', 2, null, 'citronnelle'],
    ['2 brique(s) Crème à fouetter', 2, 'brique', 'Crème à fouetter'],
    ['1 cm Gingembre frais', 1, 'cm', 'Gingembre'],
    ['3 cuillerées eau chaude', 3, 'cuillère', 'eau chaude'],
    ['⅗ pot(s) Crème épaisse', 0.6, 'pot', 'Crème épaisse'],
    ['2 unité oignon haché très menu', 2, null, 'oignon'],
    ['oignon couper en petit morceau', null, null, 'oignon'],
    ['1 belle pintade label rouge vidée et attachée.', 1, null, 'pintade'],
    ['4 rouleaux de printemps', 4, null, 'rouleaux de printemps'],
  ])('lit l’unité du catalogue sans la garder dans le nom : %s', (ligne, qte, unite, aliment) => {
    expect(a(ligne)).toMatchObject({ qte, unite, aliment })
  })
})
