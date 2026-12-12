/**
 * Les règles qui remplissent `food_allergen` depuis CIQUAL, qui ne dit rien des allergènes : seuls le nom et le
 * sous-groupe d'un aliment sont lus. Le sens d'une erreur compte : déclarer à tort qu'un aliment contient un allergène
 * gêne, oublier qu'il le contient expose. Tout ce que les règles ne savent pas classer devient donc invérifiable.
 */
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { connexion } from './helpers/pg'
import { ALLERGENS, allergensOf, buildReport, compileRules, readCiqualFoods, readRules } from '../../scripts/allergens.mjs'

const rules = readRules()
const of = (name: string, subgroup: string | null) => allergensOf({ name, subgroup }, rules)
const allExcept = (...present: string[]) => ALLERGENS.filter(allergen => !present.includes(allergen))

describe('les pièges des noms', () => {
  it.each([
    ['Veau, noix, rôtie', 'viandes cuites'],
    ['Bœuf, gîte à la noix, cru', 'viandes crues'],
    ['Noix de coco, amande mûre, fraîche', 'fruits à coque et graines oléagineuses'],
    ['Noix de muscade', 'épices'],
  ])('« %s » ne contient pas de fruit à coque', (name, subgroup) => {
    expect(of(name, subgroup).contains).not.toContain('tree_nut')
  })

  it.each([
    ['Champignon de Paris ou champignon de couche, cru', 'légumes', 'tree_nut'],
    ['Pomme cajou, pulpe, crue, prélevée à la Martinique', 'fruits', 'tree_nut'],
    ['Tamarin, fruit mûr, pulpe, cru', 'fruits', 'soy'],
    ['Groseille à maquereau, crue', 'fruits', 'fish'],
    ['Haricot mungo germé ou pousse de "soja", cru', 'légumes', 'soy'],
    ['Oeufs de lompe, semi-conserve', 'produits à base de poissons et produits de la mer', 'egg'],
    ['Gâteau moelleux aux fruits à coque, prémballé', 'gâteaux et pâtisseries', 'mollusc'],
  ])('« %s » ne contient pas ce que son nom évoque', (name, subgroup, allergen) => {
    expect(of(name, subgroup).contains).not.toContain(allergen)
  })

  it('les fruits à coque d’un gâteau sont des fruits à coque', () => {
    expect(of('Gâteau moelleux aux fruits à coque, prémballé', 'gâteaux et pâtisseries').contains).toEqual(['tree_nut'])
  })

  it('une noix de Saint-Jacques est un mollusque, pas un fruit à coque', () => {
    expect(of('Crêpe ou Galette aux noix de St Jacques, préemballée', 'pizzas, tartes et crêpes salées').contains)
      .toEqual(['mollusc'])
    expect(of('Coquille Saint-Jacques, noix, crue', 'mollusques et crustacés crus').contains).toEqual(['mollusc'])
  })

  it('le beurre de cacahuète contient de l’arachide, pas de lait', () => {
    expect(of('Beurre de cacahuète ou Pâte d’arachide', 'fruits à coque et graines oléagineuses').contains)
      .toEqual(['peanut'])
  })

  it.each([
    ['Haricot beurre, cru', 'légumes'],
    ['Lait de coco ou Crème de coco', 'boissons sans alcool'],
    ['Crème de marrons', 'fruits à coque et graines oléagineuses'],
    ['Huile ou beurre de cacao', 'huiles et graisses végétales'],
  ])('« %s » ne contient pas de lait', (name, subgroup) => {
    expect(of(name, subgroup).contains).not.toContain('milk')
  })

  it('« sans » retire l’allergène qu’il nomme, pas les autres', () => {
    expect(of('Biscuit apéritif soufflé, à base de maïs, sans cacahuète', 'biscuits apéritifs').contains)
      .not.toContain('peanut')
    expect(of('Dessert végétal sans soja (amande, avoine, chanvre, coco, riz)', 'produits laitiers frais et assimilés')
      .contains).toEqual(['tree_nut', 'gluten'])
  })

  it('des pâtes sans gluten ne contiennent pas de gluten', () => {
    expect(of('Pâtes sèches, sans gluten, crues', 'pâtes, riz et céréales').contains).not.toContain('gluten')
    expect(of('Pâtes sèches standard, crues', 'pâtes, riz et céréales').contains).toContain('gluten')
  })

  it('la pâte d’amande contient un fruit à coque', () => {
    expect(of('Pâte d’amande, préemballée', 'fruits à coque et graines oléagineuses').contains).toContain('tree_nut')
  })

  it('le Vieux Pané est un fromage, pas un aliment pané', () => {
    expect(of('Fromage à pâte molle à croûte lavée, au lait pasteurisé (type Vieux Pané)', 'fromages et assimilés'))
      .toEqual({ contains: ['milk'], unverifiable: [] })
  })

  it('un oeuf à la coque est un oeuf, pas un mollusque', () => {
    expect(of('Oeuf, à la coque', 'œufs')).toEqual({ contains: ['egg'], unverifiable: [] })
  })

  it('le céleri se trouve aussi dans un sel', () => {
    expect(of('Sel au céleri', 'sels').contains).toEqual(['celery'])
  })

  it('le vin contient des sulfites, la bière du gluten', () => {
    expect(of('Vin rouge', 'boisson alcoolisées').contains).toEqual(['sulphite'])
    expect(of('Bière brune', 'boisson alcoolisées').contains).toEqual(['gluten'])
  })
})

describe('la nature d’un aliment', () => {
  it('un aliment composé ne garantit l’absence de rien', () => {
    expect(of('Paella aux fruits de mer, crevettes et moules', 'plats composés')).toEqual({
      contains: ['shellfish', 'mollusc'],
      unverifiable: allExcept('shellfish', 'mollusc'),
    })
  })

  it('un sous-groupe que les règles ne citent pas vaut composé', () => {
    expect(of('Aliment inconnu', 'sous-groupe inconnu')).toEqual({ contains: [], unverifiable: ALLERGENS })
    expect(of('Pâte brisée, crue', null)).toEqual({ contains: ['gluten'], unverifiable: allExcept('gluten') })
  })

  it('un nom composé l’emporte sur un sous-groupe simple', () => {
    expect(of('Poisson pané, frit', 'poissons cuits')).toEqual({
      contains: ['fish'],
      unverifiable: allExcept('fish'),
    })
  })

  it('une farine hors du blé reste simple, mais son gluten ne se vérifie pas', () => {
    expect(of('Farine de riz', null)).toEqual({ contains: [], unverifiable: ['gluten'] })
  })

  it('un allergène présent ne se dit pas aussi invérifiable', () => {
    expect(of('Pain, baguette, courante', 'pains et assimilés').contains).toContain('gluten')
    expect(of('Pain, baguette, courante', 'pains et assimilés').unverifiable).not.toContain('gluten')
  })

  it('une règle bornée à des sous-groupes ne déborde pas', () => {
    expect(of('Abricot, sec', 'fruits').unverifiable).toContain('sulphite')
    expect(of('Nori (Porphyra sp.), séchée ou déshydratée', 'algues').unverifiable).not.toContain('sulphite')
  })

  it('rend les allergènes dans l’ordre de la liste', () => {
    expect(of('Cabillaud aux oeufs', 'poissons cuits').contains).toEqual(['egg', 'fish'])
  })

  it('lit un nom à l’apostrophe typographique comme à l’apostrophe droite', () => {
    expect(of('Flocon d’avoine', null)).toEqual({ contains: ['gluten'], unverifiable: [] })
  })

  it('un sous-groupe peut rendre un allergène invérifiable sans qu’il soit présent', () => {
    expect(of('Galette de riz soufflé complet', 'pains et assimilés'))
      .toEqual({ contains: [], unverifiable: ['milk', 'egg', 'gluten', 'soy', 'sesame', 'lupin'] })
  })
})

describe('le fichier des règles', () => {
  it('cite chaque sous-groupe de CIQUAL', () => {
    const subgroups = new Set(readCiqualFoods().map(food => food.subgroup).filter(subgroup => subgroup !== null))
    expect([...subgroups].filter(subgroup => !rules.subgroups.has(subgroup))).toEqual([])
  })

  it('refuse un allergène inconnu', () => {
    const raw = JSON.parse(readFileSync(new URL('../../seed/allergens.json', import.meta.url), 'utf8'))
    raw.keywords.push({ allergen: 'nuts', contains: ['noix'] })
    expect(() => compileRules(raw)).toThrow(/nuts/)
  })

  it('refuse une nature inconnue', () => {
    const raw = JSON.parse(readFileSync(new URL('../../seed/allergens.json', import.meta.url), 'utf8'))
    raw.subgroups.fruits.kind = 'simpel'
    expect(() => compileRules(raw)).toThrow(/simpel/)
  })
})

it('le rapport des règles est à jour (`npm run allergens:report`)', () => {
  const committed = readFileSync(new URL('../../docs/allergenes.md', import.meta.url), 'utf8')
  expect(buildReport(readCiqualFoods(), rules)).toBe(committed)
})

describe('la base', () => {
  it('admet exactement les allergènes des règles', async () => {
    const owner = await connexion()
    try {
      const { rows } = await owner.query(
        `select pg_get_constraintdef(oid) as definition from pg_constraint
          where conrelid = 'public.food_allergen'::regclass and contype = 'c'`)
      const codes = rows.map(row => [...row.definition.matchAll(/'(\w+)'::text/g)].map(match => match[1]))
      expect(codes.filter(found => found.length > 0)).toEqual([ALLERGENS])
    } finally {
      await owner.end()
    }
  })

  it('a une ligne pour chaque aliment chargé de CIQUAL après `npm run seed`', async () => {
    const owner = await connexion()
    try {
      const codes = readCiqualFoods().map(food => food.code)
      const { rows } = await owner.query(
        `select f.source_code from public.food f
          where f.source = 'ciqual' and f.source_code = any($1)
            and not exists (select from public.food_allergen a where a.food_id = f.id)`, [codes])
      expect(rows).toEqual([])
      const { rows: peanut } = await owner.query(
        `select a.contains from public.food_allergen a join public.food f on f.id = a.food_id
          where f.source = 'ciqual' and f.name = 'Beurre de cacahuète ou Pâte d''arachide'`)
      expect(peanut).toEqual([{ contains: ['peanut'] }])
    } finally {
      await owner.end()
    }
  })
})
