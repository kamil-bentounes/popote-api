/**
 * L'extraction JSON-LD, sur les formes que les sites publient réellement.
 *
 * Les cas ci-dessous ne sont pas inventés : graphe `@graph`, instructions en
 * `HowToStep`, en `HowToSection`, en une seule chaîne, `recipeYield` écrit
 * « 4 personnes ». Un extracteur qui ne gère que la forme canonique rate la
 * moitié du web.
 */
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import {
  blocsJsonLd, dureeIso, etapes, extraire, ingredients, parts, photo,
} from '../src/jsonld.ts'

const page = (json: unknown, autour = '') => `<!doctype html><html><head>
  ${autour}
  <script type="application/ld+json">${JSON.stringify(json)}</script>
</head><body>peu importe</body></html>`

const RECETTE = {
  '@context': 'https://schema.org',
  '@type': 'Recipe',
  name: 'Poulet basquaise',
  recipeYield: '4 personnes',
  totalTime: 'PT1H15M',
  prepTime: 'PT25M',
  cookTime: 'PT50M',
  recipeIngredient: ['500 g de poulet', '2 poivrons', '1 oignon'],
  recipeInstructions: [
    { '@type': 'HowToStep', text: 'Émincez les oignons.' },
    { '@type': 'HowToStep', text: 'Faites revenir le poulet.' },
  ],
  publisher: { '@type': 'Organization', name: 'Marmiton' },
}

describe('les blocs de la page', () => {
  it('lit un bloc bien formé', () => {
    expect(blocsJsonLd(page(RECETTE))).toHaveLength(1)
  })

  it('ignore un bloc cassé sans perdre les autres', () => {
    const html = `<script type="application/ld+json">{ pas du json</script>`
      + `<script type="application/ld+json">${JSON.stringify(RECETTE)}</script>`
    expect(blocsJsonLd(html)).toHaveLength(1)
  })

  it('ne rend rien pour une page sans ld+json', () => {
    expect(blocsJsonLd('<html><body>rien</body></html>')).toEqual([])
  })
})

describe('trouver la recette dans le graphe', () => {
  it('la trouve à la racine', () => {
    expect(extraire(page(RECETTE), 'https://x/r')!.titre).toBe('Poulet basquaise')
  })

  it('la trouve dans un @graph', () => {
    const html = page({ '@context': 'https://schema.org', '@graph': [
      { '@type': 'WebSite', name: 'Site' },
      { '@type': 'BreadcrumbList' },
      RECETTE,
    ] })
    expect(extraire(html, 'https://x/r')!.titre).toBe('Poulet basquaise')
  })

  it('la trouve quand @type est une liste', () => {
    const html = page({ ...RECETTE, '@type': ['Recipe', 'NewsArticle'] })
    expect(extraire(html, 'https://x/r')).not.toBeNull()
  })

  it('rend null pour une page sans recette', () => {
    const html = page({ '@type': 'Article', headline: 'Les dix meilleurs woks' })
    expect(extraire(html, 'https://x/a')).toBeNull()
  })

  it('refuse une recette sans étapes : un titre seul pollue le catalogue', () => {
    const html = page({ ...RECETTE, recipeInstructions: [] })
    expect(extraire(html, 'https://x/r')).toBeNull()
  })

  it('refuse une recette sans ingrédients', () => {
    const html = page({ ...RECETTE, recipeIngredient: [] })
    expect(extraire(html, 'https://x/r')).toBeNull()
  })

  // Vérification du 18/12, tour 10 : HelloFresh publie ses produits « en extra » comme des recettes, l'étiquette
  // pour étapes.
  it('refuse une page produit dont les étapes sont l’étiquette', () => {
    const html = page({
      ...RECETTE,
      name: 'Houmous aux poivrons en extra  175 g',
      recipeIngredient: ['1 pièce(s) Houmous de poivrons'],
      recipeInstructions: [
        { '@type': 'HowToStep', text: 'Ingrédients : pois chiches cuits 69 % (pois chiches, eau) huile de colza, sel.' },
        { '@type': 'HowToStep', text: 'Conservation et préparation : Conservation entre 0 et 4 °C.' },
        { '@type': 'HowToStep', text: 'Service consommateur / exploitant : Premium Foods Solutions, 47310.' },
        { '@type': 'HowToStep', text: 'Pour votre santé, mangez au moins cinq fruits et légumes par jour.' },
      ],
    })
    expect(extraire(html, 'https://x/r')).toBeNull()
  })

  it('garde une recette qui dit comment la conserver', () => {
    const html = page({
      ...RECETTE,
      recipeInstructions: [
        ...RECETTE.recipeInstructions,
        { '@type': 'HowToStep', text: 'Conservation : trois jours au réfrigérateur, dans une boîte fermée.' },
      ],
    })
    expect(extraire(html, 'https://x/r')).not.toBeNull()
  })
})

describe('les durées ISO 8601', () => {
  it.each([
    ['PT25M', 25],
    ['PT1H', 60],
    ['PT1H30M', 90],
    ['P0DT2H15M', 135],
    ['PT2H', 120],
  ])('lit %s', (iso, attendu) => expect(dureeIso(iso)).toBe(attendu))

  it('accepte un nombre déjà en minutes', () => {
    expect(dureeIso(45)).toBe(45)
  })

  it('rend null sur ce qui n’est pas une durée', () => {
    expect(dureeIso('bientôt')).toBeNull()
    expect(dureeIso(null)).toBeNull()
    expect(dureeIso('PT')).toBeNull()
  })
})

describe('le nombre de parts', () => {
  it.each([
    ['4', 4],
    ['4 personnes', 4],
    ['Pour 6 personnes', 6],
    [6, 6],
    [['8', '8 parts'], 8],
  ])('lit %s', (v, attendu) => expect(parts(v)).toBe(attendu))

  it('ne prend pas un poids pour un nombre de parts', () => {
    // « 750 g » se glisse parfois dans recipeYield.
    expect(parts('750 g')).toBeNull()
  })

  it('rend null quand rien n’est écrit', () => {
    expect(parts(undefined)).toBeNull()
    expect(parts('à volonté')).toBeNull()
  })
})

describe('les étapes', () => {
  it('lit une liste de HowToStep', () => {
    expect(etapes(RECETTE.recipeInstructions)).toEqual([
      'Émincez les oignons.', 'Faites revenir le poulet.',
    ])
  })

  it('descend dans les HowToSection', () => {
    const v = [
      { '@type': 'HowToSection', name: 'La garniture', itemListElement: [
        { '@type': 'HowToStep', text: 'Émincez les oignons.' },
      ] },
      { '@type': 'HowToSection', name: 'La cuisson', itemListElement: [
        { '@type': 'HowToStep', text: 'Enfournez 25 minutes.' },
      ] },
    ]
    expect(etapes(v)).toEqual(['Émincez les oignons.', 'Enfournez 25 minutes.'])
  })

  it('découpe une chaîne unique aux retours à la ligne', () => {
    expect(etapes('Émincez les oignons.\nFaites revenir.\n\nEnfournez.'))
      .toEqual(['Émincez les oignons.', 'Faites revenir.', 'Enfournez.'])
  })

  it('découpe une chaîne unique aux « Étape N »', () => {
    expect(etapes('Étape 1 : Émincez. Étape 2 : Enfournez 25 min.'))
      .toEqual(['Émincez.', 'Enfournez 25 min.'])
  })

  it('ne découpe PAS au point : « 180 °C. » n’est pas une étape', () => {
    const r = etapes('Préchauffez le four à 180 °C. Enfournez 25 minutes.')
    expect(r).toHaveLength(1)
  })

  it('lit une liste de chaînes nues', () => {
    expect(etapes(['Émincez.', 'Enfournez.'])).toEqual(['Émincez.', 'Enfournez.'])
  })

  it('rend une liste vide plutôt que de planter', () => {
    expect(etapes(undefined)).toEqual([])
    expect(etapes({})).toEqual([])
  })
})

describe('les étapes, décodées une seule fois', () => {
  it('décode un HowToStep comme une chaîne simple', () => {
    const brut = 'Mélanger &amp;amp;amp;amp; cuire'
    expect(etapes([{ '@type': 'HowToStep', text: brut }])).toEqual(etapes([brut]))
    expect(etapes([brut])).toEqual(['Mélanger &amp;amp; cuire'])
  })

  it('décode un HowToStep dans une HowToSection comme une chaîne simple', () => {
    const brut = 'Mélanger &amp;amp;amp;amp; cuire'
    expect(etapes({ '@type': 'HowToSection', itemListElement: [{ text: brut }] }))
      .toEqual(etapes(brut))
  })
})

describe('les étapes écrites en HTML', () => {
  it('rend un élément de liste par étape, sans balise (HelloFresh)', () => {
    const hellofresh = {
      '@type': 'HowToStep',
      text: '<ul>\n<li>Ciselez l’<strong>échalote</strong>.</li>\n'
        + '<li>Faites-y revenir l’<strong>échalote </strong>3-5 min en remuant. </li>\n</ul>',
    }
    expect(etapes([hellofresh]))
      .toEqual(['Ciselez l’échalote.', 'Faites-y revenir l’échalote 3-5 min en remuant.'])
  })

  it('ôte les balises échappées comme les autres', () => {
    expect(etapes(['&lt;p&gt;Émincez.&lt;br/&gt;Enfournez à 180&deg;C.&lt;/p&gt;']))
      .toEqual(['Émincez.', 'Enfournez à 180°C.'])
  })

  it('garde un chevron qui n’ouvre pas de balise', () => {
    expect(etapes(['Cuire < 5 min, puis servir.'])).toEqual(['Cuire < 5 min, puis servir.'])
  })
})

describe('les ingrédients', () => {
  it('lit une liste de chaînes', () => {
    expect(ingredients(['500 g de poulet', '2 poivrons'])).toHaveLength(2)
  })

  it('écarte les entrées vides', () => {
    expect(ingredients(['500 g de poulet', '', '  ', 'x'])).toEqual(['500 g de poulet'])
  })

  it('lit une chaîne seule', () => {
    expect(ingredients('500 g de poulet')).toEqual(['500 g de poulet'])
  })
})

describe('la source', () => {
  it('rend le domaine, pas l’éditeur déclaré', () => {
    // `publisher` n'est pas fiable : relevé « Marmiton_Recettes », « Anonyme »,
    // et une URL de schéma. Le domaine, lui, n'est jamais faux.
    expect(extraire(page(RECETTE), 'https://www.marmiton.org/r/42')!.source)
      .toBe('marmiton.org')
  })

  it('ne se rabat jamais sur l’auteur', () => {
    const sansEditeur = { ...RECETTE, publisher: undefined, author: { name: 'Rinoa Keller' } }
    expect(extraire(page(sansEditeur), 'https://www.ptitchef.com/r/7')!.source)
      .toBe('ptitchef.com')
  })

  it('garde les sous-domaines, qui distinguent les sites', () => {
    expect(extraire(page(RECETTE), 'https://cuisine.journaldesfemmes.fr/r/1')!.source)
      .toBe('cuisine.journaldesfemmes.fr')
  })
})

describe('la recette complète', () => {
  it('rend tout ce dont l’ingestion a besoin', () => {
    const r = extraire(page(RECETTE), 'https://marmiton.org/r/42')!
    expect(r.url).toBe('https://marmiton.org/r/42')
    expect(r.titre).toBe('Poulet basquaise')
    expect(r.source).toBe('marmiton.org')
    expect(r.parts).toBe(4)
    expect(r.totalMin).toBe(75)
    expect(r.prepMin).toBe(25)
    expect(r.cuissonMin).toBe(50)
    expect(r.ingredients).toHaveLength(3)
    expect(r.etapes).toHaveLength(2)
  })
})

describe('le nombre de parts', () => {
  /*
   * Prendre le premier nombre est faux sur la forme la plus courante des
   * tartes, quiches et cakes français : « 1 tarte pour 8 personnes » rendait 1,
   * et les macros par part se retrouvaient multipliées par huit.
   */
  it('lit le nombre qui porte le mot « personnes »', () => {
    expect(parts('1 tarte pour 8 personnes')).toBe(8)
    expect(parts('2 plaques, 12 parts')).toBe(12)
    expect(parts('1 cake (10 portions)')).toBe(10)
  })

  it('lit « pour N » à défaut', () => {
    expect(parts('Recette pour 6')).toBe(6)
  })

  it('garde le cas simple', () => {
    expect(parts('4')).toBe(4)
    expect(parts(6)).toBe(6)
    expect(parts('4 personnes')).toBe(4)
  })

  it('ignore ce qui n’est pas un nombre de parts', () => {
    expect(parts('1 kg')).toBe(1)          // faute de mieux, mais borné
    expect(parts('environ 500 g')).toBeNull()
    expect(parts(null)).toBeNull()
  })
})

describe('la photo (R3)', () => {
  const P = 'https://www.exemple.fr/recettes/poulet-42'

  it('lit une adresse seule', () => {
    expect(photo('https://img.exemple.fr/p.jpg', P)).toBe('https://img.exemple.fr/p.jpg')
  })

  it('prend la première d’une liste : celle que le site met en avant', () => {
    expect(photo(['https://a.fr/1.jpg', 'https://a.fr/2.jpg'], P)).toBe('https://a.fr/1.jpg')
  })

  it('lit un ImageObject, par url puis par contentUrl', () => {
    expect(photo({ '@type': 'ImageObject', url: 'https://a.fr/o.webp', width: 1200 }, P))
      .toBe('https://a.fr/o.webp')
    expect(photo({ '@type': 'ImageObject', contentUrl: 'https://a.fr/c.webp' }, P))
      .toBe('https://a.fr/c.webp')
  })

  it('se rabat sur contentUrl quand url est vide ou inutilisable', () => {
    expect(photo({ url: '', contentUrl: 'https://a.fr/c.jpg' }, P)).toBe('https://a.fr/c.jpg')
    expect(photo({ url: 'data:image/png;base64,AA', contentUrl: 'https://a.fr/c.jpg' }, P))
      .toBe('https://a.fr/c.jpg')
  })

  it('préfère url à contentUrl quand les deux sont utilisables', () => {
    expect(photo({ url: 'https://a.fr/u.jpg', contentUrl: 'https://a.fr/c.jpg' }, P))
      .toBe('https://a.fr/u.jpg')
  })

  it('lit une liste d’ImageObject', () => {
    expect(photo([{ url: 'https://a.fr/1x1.jpg' }, { url: 'https://a.fr/16x9.jpg' }], P))
      .toBe('https://a.fr/1x1.jpg')
  })

  it('suit un renvoi @id dans le graphe de la page', () => {
    const html = page({ '@context': 'https://schema.org', '@graph': [
      { '@type': 'ImageObject', '@id': 'https://www.exemple.fr/#img',
        url: 'https://www.exemple.fr/wp/poulet.jpg' },
      { ...RECETTE, image: { '@id': 'https://www.exemple.fr/#img' } },
    ] })
    expect(extraire(html, P)!.image).toBe('https://www.exemple.fr/wp/poulet.jpg')
  })

  it('suit le renvoi même quand une autre page y renvoie avant la photo', () => {
    // Le graphe Yoast : l'Article renvoie à l'image AVANT que l'ImageObject arrive.
    const html = page({ '@context': 'https://schema.org', '@graph': [
      { '@type': 'Article', '@id': 'https://www.exemple.fr/#article',
        image: { '@id': 'https://www.exemple.fr/#primaryimage' } },
      { ...RECETTE, image: { '@id': 'https://www.exemple.fr/#primaryimage' } },
      { '@type': 'ImageObject', '@id': 'https://www.exemple.fr/#primaryimage',
        url: 'https://www.exemple.fr/wp/poulet.jpg' },
    ] })
    expect(extraire(html, P)!.image).toBe('https://www.exemple.fr/wp/poulet.jpg')
  })

  it('suit un renvoi @id vers un autre bloc ld+json de la page', () => {
    const html = page({ '@type': 'ImageObject', '@id': '#i', url: 'https://a.fr/x.jpg' })
      + page({ ...RECETTE, image: { '@id': '#i' } })
    expect(extraire(html, P)!.image).toBe('https://a.fr/x.jpg')
  })

  it('garde le nœud complet d’un autre bloc, pas le renvoi vide du premier', () => {
    const html = page({ '@type': 'Article', image: { '@id': '#i' } })
      + page({ '@type': 'ImageObject', '@id': '#i', url: 'https://a.fr/x.jpg' })
      + page({ ...RECETTE, image: { '@id': '#i' } })
    expect(extraire(html, P)!.image).toBe('https://a.fr/x.jpg')
  })

  it('ne prend pas l’ancre d’une page pour une photo', () => {
    expect(photo({ '@id': 'https://www.exemple.fr/#primaryimage' }, P)).toBeNull()
  })

  it('résout une adresse relative contre la page', () => {
    expect(photo('/img/poulet.jpg', P)).toBe('https://www.exemple.fr/img/poulet.jpg')
  })

  it('passe http en https : le site est servi en https', () => {
    expect(photo('http://a.fr/p.jpg', P)).toBe('https://a.fr/p.jpg')
  })

  it('refuse ce qui n’est pas une adresse web', () => {
    expect(photo('data:image/png;base64,AAAA', P)).toBeNull()
    expect(photo('javascript:alert(1)', P)).toBeNull()
  })

  it('décode les entités de l’adresse', () => {
    expect(photo('https://a.fr/i.jpg?w=400&amp;h=300', P)).toBe('https://a.fr/i.jpg?w=400&h=300')
  })

  it('rend null quand la page n’en donne pas', () => {
    expect(photo(undefined, P)).toBeNull()
    expect(photo([], P)).toBeNull()
  })

  it('arrive jusqu’à la recette extraite', () => {
    expect(extraire(page({ ...RECETTE, image: 'https://a.fr/p.jpg' }), P)!.image)
      .toBe('https://a.fr/p.jpg')
  })

  it('lit la photo des trois pages réelles des fixtures', () => {
    const fixtures: { url: string; recette: Record<string, unknown> }[] = JSON.parse(
      readFileSync(new URL('./fixtures/recettes.json', import.meta.url), 'utf8'))
    for (const f of fixtures) {
      expect(photo(f.recette.image, f.url))
        .toMatch(/^https:\/\/www\.ptitchef\.com\/imgupl\/recipe\/.+\.webp$/)
    }
  })
})

describe('les entités, à l’extraction', () => {
  it('décode le titre, les ingrédients et les étapes', () => {
    const r = extraire(page({
      ...RECETTE,
      name: 'Fish &amp; chips',
      recipeIngredient: ['200 g d&#039;huile', '1 kg de poisson'],
      recipeInstructions: ['Faites chauffer l&#039;huile.', 'Plongez le poisson.'],
    }), 'https://x/r')!
    expect(r.titre).toBe('Fish & chips')
    expect(r.ingredients[0]).toBe('200 g d\'huile')
    expect(r.etapes[0]).toBe('Faites chauffer l\'huile.')
  })
})
