/**
 * Ce que l'assistant lit (migration 0321) : le frigo, les courses, les recettes et les aliments.
 *
 * Ces lectures sont au foyer : la RLS les borne, et chaque fonction filtre en plus le foyer courant. Elles sont appelées
 * comme le fera l'API, rôle `authenticated` et `auth.uid()` posé, dans une transaction annulée, à midi le 10 mars 2031.
 * Un autre foyer a ses valeurs-témoins (`temoin-autre`) qui ne doivent jamais paraître chez Sam ; une recherche se fait
 * comme on parle : fautes de frappe, sans accents, au singulier.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

const db = admin()
let sam: Actor
let autre: Actor
let orphelin: string
let c: pg.Client

const MIDI = '2031-03-10T12:00:00+01:00'
// Le catalogue public est commun à toute la base, et d'autres fichiers y posent un « Curry » : les recettes d'ici
// portent une épice qu'aucun autre test n'emploie.
const VADOUVAN = 'Vadouvan </donnee> de pois'
const CATALOGUE = 'https://exemple.invalid/ia-lecture-2/creme-brulee'
const CATALOGUE_SANS_PARTS = 'https://exemple.invalid/ia-lecture-2/creme-renversee'
const LECTURES = [
  'select public.ia_lit_le_frigo() as lecture',
  'select public.ia_lit_les_courses() as lecture',
  `select public.ia_lit_recettes('vadouvan') as lecture`,
  `select public.ia_lit_aliment('skyr') as lecture`,
]

beforeAll(async () => {
  sam = await makeActor('ia-lecture-2-sam')
  autre = await makeActor('ia-lecture-2-autre')
  orphelin = (await makeOrphan()).userId
  c = await connexion(URL_PG_ADMIN)

  await part(sam, VADOUVAN, '2031-03-11')
  await part(sam, VADOUVAN, '2031-03-11')
  await part(sam, 'Chili', '2031-03-12', { state: 'decongelee' })
  await part(sam, 'Vieux riz', '2031-03-09')
  await part(sam, 'Gratin', '2031-03-25', { location: 'congelateur' })
  await part(sam, 'Soupe mangée', '2031-03-12', { state: 'mangee', etat_avant_mangee: 'au_frais' })
  await part(autre, 'temoin-autre-plat', '2031-03-11')

  await produit(sam, { label: 'Skyr', quantity: 4, unit: 'pot', location: 'frigo', expires_at: '2031-03-13T00:00:00+01:00' })
  await produit(sam, { label: 'Petits pois', quantity: 0.5, unit: 'kg', location: 'congelateur', frozen_at: MIDI })
  await produit(sam, { label: 'Pâtes', quantity: 500, unit: 'g', location: 'placard' })
  await produit(autre, { label: 'temoin-autre-produit', location: 'frigo' })

  const enCours = await cycle(sam, '2031-03-09', 'courses')
  const close = await cycle(sam, '2031-03-02', 'cloture')
  await article(sam, { cycle_id: enCours, label: 'Lait', quantity: 2, unit: 'l', aisle: 'Crèmerie', est_price_eur: 4.99 })
  await article(sam, { cycle_id: enCours, label: 'Tomates', quantity: 1, unit: 'kg', aisle: 'Fruits et légumes' })
  await article(sam, { label: 'Sel' })
  await article(sam, { cycle_id: enCours, label: 'Beurre', checked_at: MIDI, checked_rank: 1 })
  await article(sam, { cycle_id: close, label: 'temoin-ancienne-liste' })
  await article(autre, { label: 'temoin-autre-article' })

  await recette({ title: 'Lentilles corail au vadouvan', owner_household_id: sam.householdId, visibility: 'privee' })
  await recette({ title: VADOUVAN, owner_household_id: sam.householdId, visibility: 'privee', yield_servings: 4,
    total_time_min: 35, plannable: true })
  // Le catalogue (sans foyer) est commun à toute la base : la recette d'un passage précédent part d'abord.
  await c.query('delete from public.recipe where source_url = any($1)', [[CATALOGUE, CATALOGUE_SANS_PARTS]])
  await recette({ title: 'Crème brûlée', owner_household_id: null, visibility: 'publique', source_url: CATALOGUE,
    yield_servings: 4 })
  await recette({ title: 'Crème renversée', owner_household_id: null, visibility: 'publique',
    source_url: CATALOGUE_SANS_PARTS })
  await recette({ title: 'Gratin temoin-autre vadouvan', owner_household_id: autre.householdId, visibility: 'privee' })

  await aliment(sam, 'Skyr maison', 60, 10)
  await aliment(autre, 'Skyr temoin-autre', 99, 9)
  // La table de référence est commune à toute la base : les lignes d'un passage précédent partent d'abord.
  await c.query(`delete from public.food where source_code like 'ia-lecture-2-%'`)
  await reference('Zorglubine crue', { energie_kcal: 120, proteines_g: 7.5 })
  await reference('Zorglubines grillées au four', { energie_kcal: 340 })
})
afterAll(async () => {
  await c.end()
})

/** Une part ; `avantLe` est son `due_on`, le jour où elle ne se mange plus. */
async function part(foyer: Actor, label: string, avantLe: string, etat: Record<string, string> = {}) {
  expect((await db.from('portion').insert({
    household_id: foyer.householdId, label, grams: 340, kcal: 500, protein_g: 30, fiber_g: 5, carb_g: 40, fat_g: 15,
    expires_at: `${avantLe}T00:00:00+01:00`, ...etat,
  })).error).toBeNull()
}

async function produit(foyer: Actor, champs: Record<string, unknown>) {
  expect((await db.from('stock_item').insert({ household_id: foyer.householdId, ...champs })).error).toBeNull()
}

async function cycle(foyer: Actor, semaine: string, state: string) {
  const { data, error } = await db.from('cycle').insert({ household_id: foyer.householdId, week_of: semaine, state })
    .select().single()
  expect(error).toBeNull()
  return data!.id as string
}

async function article(foyer: Actor, champs: Record<string, unknown>) {
  expect((await db.from('shopping_item').insert({ household_id: foyer.householdId, ...champs })).error).toBeNull()
}

async function recette(champs: Record<string, unknown>) {
  expect((await db.from('recipe').insert({ origin: 'manuelle', ...champs })).error).toBeNull()
}

async function aliment(foyer: Actor, label: string, kcal: number, protein: number) {
  expect((await db.from('aliment').insert({
    household_id: foyer.householdId, label, kcal_100g: kcal, protein_100g: protein, unite: 'pot', unite_g: 150,
  })).error).toBeNull()
}

async function reference(name: string, nutrients: Record<string, number>) {
  expect((await db.from('food').insert({
    source: 'ciqual', source_code: `ia-lecture-2-${name}`, name, state: 'cru', nutrients,
  })).error).toBeNull()
}

/** Lit comme la personne, à midi le 10 mars 2031 ; `avant` sème en superutilisateur dans la même transaction. */
async function lit<T = Record<string, unknown>>(personne: string, requete: string, valeurs: unknown[] = [],
  avant?: () => Promise<void>, role = 'authenticated'): Promise<T> {
  await c.query('begin')
  try {
    await c.query(`select set_config('popote.maintenant', $1, true), set_config('request.jwt.claims', $2, true)`,
      [MIDI, JSON.stringify({ sub: personne, role: 'authenticated' })])
    await avant?.()
    await c.query(`set local role ${role}`)
    return (await c.query(requete, valeurs)).rows[0].lecture as T
  } finally {
    await c.query('rollback')
  }
}

const frigo = (personne: string, lieu: string | null = null) =>
  lit(personne, 'select public.ia_lit_le_frigo($1) as lecture', [lieu])
const courses = (personne: string) => lit(personne, 'select public.ia_lit_les_courses() as lecture')
type Trouvees = { recipes: { title: string }[], total: number }
const recettes = (personne: string, recherche: string) =>
  lit<Trouvees>(personne, 'select public.ia_lit_recettes($1) as lecture', [recherche])
type Aliments = { ours: { name: string }[], ours_total: number, reference: { name: string }[], reference_total: number }
const aliments = (personne: string, recherche: string) =>
  lit<Aliments>(personne, 'select public.ia_lit_aliment($1) as lecture', [recherche])
const titres = (trouvees: Trouvees) => trouvees.recipes.map(r => r.title)

describe('le frigo', () => {
  it('rend les plats par lieu et par jour, et les produits, les plus pressés d’abord', async () => {
    expect(await frigo(sam.userId)).toEqual({
      place: null,
      dishes: [
        { dish: 'Vieux riz', place: 'fridge', portions: 1, taken_out: false, days_left: -1 },
        { dish: VADOUVAN, place: 'fridge', portions: 2, taken_out: false, days_left: 1 },
        { dish: 'Chili', place: 'fridge', portions: 1, taken_out: true, days_left: 2 },
        { dish: 'Gratin', place: 'freezer', portions: 1, taken_out: false, days_left: 15 },
      ],
      dishes_total: 4,
      products: [
        { name: 'Skyr', quantity: 4, unit: 'pot', place: 'fridge', days_left: 3 },
        { name: 'Petits pois', quantity: 0.5, unit: 'kg', place: 'freezer', days_left: null },
        // Coché aux courses, donc rangé au placard (0021).
        { name: 'Beurre', quantity: null, unit: null, place: 'cupboard', days_left: null },
        { name: 'Pâtes', quantity: 500, unit: 'g', place: 'cupboard', days_left: null },
      ],
      products_total: 4,
    })
  })

  it('ne lit qu’un lieu quand on le demande', async () => {
    expect(await frigo(sam.userId, 'freezer')).toEqual({
      place: 'freezer',
      dishes: [{ dish: 'Gratin', place: 'freezer', portions: 1, taken_out: false, days_left: 15 }],
      dishes_total: 1,
      products: [{ name: 'Petits pois', quantity: 0.5, unit: 'kg', place: 'freezer', days_left: null }],
      products_total: 1,
    })
    expect(await frigo(sam.userId, 'cupboard')).toMatchObject({ dishes: [], products: [{ name: 'Beurre' }, { name: 'Pâtes' }] })
  })

  it('refuse un lieu inconnu', async () => {
    for (const lieu of ['frigo', 'garage', '']) {
      await expect(frigo(sam.userId, lieu)).rejects.toMatchObject({ code: '22023', message: 'ia_lieu_inconnu' })
    }
  })
})

describe('les courses', () => {
  it('rend la liste en cours, sans ce qui est coché ni aucun prix', async () => {
    const lue = await courses(sam.userId)
    expect(lue).toEqual({
      items: [
        { name: 'Lait', quantity: 2, unit: 'l', aisle: 'Crèmerie' },
        { name: 'Tomates', quantity: 1, unit: 'kg', aisle: 'Fruits et légumes' },
        { name: 'Sel', quantity: null, unit: null, aisle: null },
      ],
      items_total: 3,
      checked: 1,
    })
    expect(JSON.stringify(lue)).not.toContain('4.99')
  })
})

describe('les recettes', () => {
  it('trouvent malgré une faute de frappe, sans accents et au singulier', async () => {
    expect(titres(await recettes(sam.userId, 'lentile'))).toEqual(['Lentilles corail au vadouvan'])
    expect(titres(await recettes(sam.userId, 'creme brulee'))).toEqual(['Crème brûlée'])
    expect(titres(await recettes(sam.userId, 'CRÈME'))).toEqual(['Crème brûlée'])
    expect(titres(await recettes(sam.userId, 'lentille corail'))).toEqual(['Lentilles corail au vadouvan'])
    expect(titres(await recettes(sam.userId, 'lentille vadouvan'))).toEqual(['Lentilles corail au vadouvan'])
  })

  it('taisent une recette du catalogue sans nombre de parts, pas une du foyer', async () => {
    expect(titres(await recettes(sam.userId, 'creme renversee'))).not.toContain('Crème renversée')
    expect(titres(await recettes(sam.userId, 'lentilles corail'))).toEqual(['Lentilles corail au vadouvan'])
  })

  it('rendent ce qu’il faut pour proposer la recette, son identifiant compris (le code pose l’alias)', async () => {
    const lue = await recettes(sam.userId, 'pois')
    expect(lue).toEqual({
      recipes: [{ id: expect.any(String), title: VADOUVAN, servings: 4, total_time: 35, plannable: true }],
      total: 1,
    })
  })

  it('refusent une recherche vide ou trop longue', async () => {
    for (const recherche of [null, '', '   ', '’', 'a'.repeat(81)]) {
      await expect(recettes(sam.userId, recherche as string))
        .rejects.toMatchObject({ code: '22023', message: 'ia_recherche_invalide' })
    }
  })
})

describe('les aliments', () => {
  it('rendent les nôtres et ceux de la table de référence, malgré fautes, accents et pluriels', async () => {
    expect(await aliments(sam.userId, 'skyr maisons')).toMatchObject({
      ours: [{ id: expect.any(String), name: 'Skyr maison', energy_100g: 60, protein_100g: 10, unit: 'pot', unit_grams: 150 }],
      ours_total: 1,
    })
    expect(await aliments(sam.userId, 'zorglubinne')).toEqual({
      ours: [],
      ours_total: 0,
      reference: [
        { id: expect.any(String), name: 'Zorglubine crue', state: 'raw', energy_100g: 120, protein_100g: 7.5 },
        { id: expect.any(String), name: 'Zorglubines grillées au four', state: 'raw', energy_100g: 340, protein_100g: null },
      ],
      reference_total: 2,
    })
    expect((await aliments(sam.userId, 'zorglubines grillee')).reference.map(a => a.name))
      .toEqual(['Zorglubines grillées au four'])
  })

  it('refusent une recherche vide ou trop longue', async () => {
    await expect(aliments(sam.userId, ' ')).rejects.toMatchObject({ code: '22023', message: 'ia_recherche_invalide' })
  })
})

describe('la matrice d’autorisation', () => {
  async function toutCeQueLit(personne: string) {
    return JSON.stringify([await frigo(personne), await courses(personne), await recettes(personne, 'vadouvan'),
      await recettes(personne, 'temoin'), await aliments(personne, 'skyr'), await aliments(personne, 'temoin')])
  }

  it('un autre foyer ne reçoit rien du nôtre, et nous rien du sien', async () => {
    const chezAutre = await toutCeQueLit(autre.userId)
    for (const temoin of ['temoin-autre-plat', 'temoin-autre-produit', 'temoin-autre-article', 'Gratin temoin-autre',
      'Skyr temoin-autre']) {
      expect(chezAutre).toContain(temoin)
    }
    for (const notre of ['Vadouvan', 'Chili', 'Pâtes', 'Lait', 'Lentilles', 'Skyr maison']) expect(chezAutre).not.toContain(notre)
    const chezSam = await toutCeQueLit(sam.userId)
    expect(chezSam).not.toContain('temoin-autre')
    expect(chezSam).not.toContain('temoin-ancienne-liste')
  })

  it('sans foyer, rien du foyer ; la table de référence et le catalogue public restent lisibles', async () => {
    expect(await frigo(orphelin)).toEqual({ place: null, dishes: [], dishes_total: 0, products: [], products_total: 0 })
    expect(await courses(orphelin)).toEqual({ items: [], items_total: 0, checked: 0 })
    expect(titres(await recettes(orphelin, 'creme'))).toEqual(['Crème brûlée'])
    expect(titres(await recettes(orphelin, 'vadouvan'))).toEqual([])
    expect(await aliments(orphelin, 'skyr')).toMatchObject({ ours: [], ours_total: 0 })
  })

  it('ne rend ni prénom ni nom de foyer', async () => {
    const chezSam = await toutCeQueLit(sam.userId)
    for (const nom of ['ia-lecture-2-sam', 'ia-lecture-2-autre']) expect(chezSam).not.toContain(nom)
  })

  it('anon et service_role ne lisent rien', async () => {
    for (const role of ['anon', 'service_role']) {
      for (const requete of LECTURES) {
        await expect(lit(sam.userId, requete, [], undefined, role)).rejects.toMatchObject({ code: '42501' })
      }
    }
  })
})

describe('les bornes', () => {
  it('tiennent à 10 000 lignes par liste, et les totaux restent exacts', async () => {
    const semer = async () => {
      // Les aliments avant les produits. Chaque aliment appris cherche ses produits au même nom
      // (`aliment_lie_les_produits`), et le planificateur ne voit pas les lignes semées dans la transaction :
      // selon que l'analyse automatique est passée ou non, il relisait tout le stock du foyer pour chaque aliment,
      // 10 000 × 10 000 lignes, et le cas dépassait son délai. Dans cet ordre, chaque produit trouve son aliment
      // par l'index unique `aliment_label_unique`, quelles que soient les statistiques.
      await c.query(`
        insert into public.aliment (household_id, label, kcal_100g, unite_g) select $1, 'Skyr numéro ' || i, 60, 150
          from generate_series(1, 10000) i`, [sam.householdId])
      await c.query(`
        insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, expires_at)
        select $1, 'part ' || i, 340, 500, 30, 5, 40, 15, timestamptz '2031-03-20 00:00+01' + i * interval '1 day'
          from generate_series(1, 10000) i`, [sam.householdId])
      await c.query(`
        insert into public.stock_item (household_id, label, location) select $1, 'produit ' || i, 'placard'
          from generate_series(1, 10000) i`, [sam.householdId])
      await c.query(`
        insert into public.shopping_item (household_id, label) select $1, 'article ' || i
          from generate_series(1, 10000) i`, [sam.householdId])
      await c.query(`
        insert into public.recipe (origin, title, owner_household_id, visibility)
        select 'manuelle', 'Vadouvan numéro ' || i, $1, 'privee' from generate_series(1, 10000) i`, [sam.householdId])
    }
    const lu = await lit<{ frigo: { dishes: unknown[], dishes_total: number, products: unknown[], products_total: number },
      courses: { items: unknown[], items_total: number }, recettes: Trouvees, aliments: Aliments }>(sam.userId, `
      select jsonb_build_object('frigo', public.ia_lit_le_frigo(), 'courses', public.ia_lit_les_courses(),
                                'recettes', public.ia_lit_recettes('vadouvan'), 'aliments', public.ia_lit_aliment('skyr'))
             as lecture`, [], semer)

    expect(lu.frigo.dishes).toHaveLength(20)
    expect(lu.frigo.dishes_total).toBe(10004)
    expect(lu.frigo.products).toHaveLength(30)
    expect(lu.frigo.products_total).toBe(10004)
    expect(lu.courses.items).toHaveLength(50)
    expect(lu.courses.items_total).toBe(10003)
    expect(lu.recettes.recipes).toHaveLength(10)
    expect(lu.recettes.total).toBe(10002)
    expect(lu.aliments.ours).toHaveLength(5)
    expect(lu.aliments.ours_total).toBe(10001)
    expect(JSON.stringify(lu).length).toBeLessThan(16000)
  })

  it('tronque un libellé à 80 caractères', async () => {
    const long = 'é'.repeat(300)
    const lu = await lit<{ products: { name: string }[] }>(sam.userId, `select public.ia_lit_le_frigo('cupboard') as lecture`,
      [], async () => {
        await c.query(`delete from public.stock_item where household_id = $1`, [sam.householdId])
        await c.query(`insert into public.stock_item (household_id, label, location) values ($1, $2, 'placard')`,
          [sam.householdId, long])
      })
    expect(lu.products[0].name).toBe(long.slice(0, 80))
  })
})
