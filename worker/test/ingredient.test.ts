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
})
