/**
 * Ce que la migration 0700 doit tenir : une ligne de recette dont l'aliment reste à confirmer (état `to_confirm`, ou
 * confiance sous 0,80 sans état écrit) ne fait jamais nommer l'aliment deviné par la liste de courses. Elle y est une
 * ligne à elle, sous le nom que la recette écrit (sans sa quantité depuis 0751) : jamais cumulée avec l'aliment
 * deviné, jamais couverte par son placard (seulement, depuis 1320, par un article sans aliment de son nom), et rangée
 * au frigo sous ce nom, sans aliment. Les gestes de la liste la traitent comme une ligne qu'aucun voisin ne remplace.
 * Chaque cas joue dans une transaction annulée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { addRecipe, addSession, type Ingredient, type SessionState } from './helpers/courses'
import { connexion } from './helpers/pg'

type Result = { status: string; [field: string]: unknown }

const BEANS = '200 g de haricots noirs'
const BEANS_NAME = 'Haricots noirs'
const HOUR = 3_600_000

let sam: Actor
let owner: pg.Client

/** Appelle `sql` comme le client : rôle `authenticated`, `auth.uid()` = Sam, dans la transaction en cours. */
async function asSam(sql: string, params: unknown[]): Promise<Result> {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: sam.userId, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query(`select ${sql} as result`, params)
    return rows[0].result
  } finally {
    await owner.query('reset role')
  }
}

async function list() {
  const { rows } = await owner.query(
    `select line_key, food_id, label, aisle, state, to_buy, at_home, recipe_ids, sessions, covered, version
       from private.cuisiner_liste($1) order by line_key`, [sam.householdId])
  return rows
}

const lineOf = async (key: string) => (await list()).find(line => line.line_key === key)

async function ciqual(code: string) {
  const { rows } = await owner.query(`select id from public.food where source = 'ciqual' and source_code = $1`, [code])
  return rows[0].id as string
}

async function ingredientOf(recipe: string) {
  const { rows } = await owner.query('select id from public.recipe_ingredient where recipe_id = $1', [recipe])
  return rows[0].id as string
}

/**
 * Un menu de deux recettes de 4 parts pour 4, ouvert il y a deux jours : le chili demande `doubtful` (des haricots
 * noirs que la lecture a pris pour du lieu noir cru, voisin du surgelé), le poisson 300 g de vrai lieu noir. 100 g
 * de lieu noir attendent au placard.
 */
async function menu(doubtful: Partial<Ingredient> = { confidence: 0.5 }, state: SessionState = 'shopping') {
  const blackCod = await ciqual('26134')
  const chili = await addRecipe(owner, sam.householdId,
    [{ food: blackCod, qty: 200, unit: 'g', text: BEANS, ...doubtful }])
  const fish = await addRecipe(owner, sam.householdId, [{ food: blackCod, qty: 300, unit: 'g' }])
  const session = await addSession(owner, sam.householdId, state,
    [{ recipe: chili, servings: 4, title: 'Chili' }, { recipe: fish, servings: 4, title: 'Poisson' }],
    new Date(Date.now() - 48 * HOUR))
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'Lieu noir', $2, 100, 'g', 'frigo')`, [sam.householdId, blackCod])
  const doubtfulKey = `label:a-confirmer--${await ingredientOf(chili)}`
  return { blackCod, chili, fish, session, doubtfulKey, foodKey: `food:${blackCod}` }
}

/** Joue `body` dans une transaction annulée à la fin. */
const rolledBack = (body: () => Promise<void>) => async () => {
  await owner.query('begin')
  try {
    await body()
  } finally {
    await owner.query('rollback')
  }
}

beforeAll(async () => {
  sam = await makeActor('sam-a-confirmer-0608')
  owner = await connexion()
})

afterAll(async () => {
  const { error } = await admin().auth.admin.deleteUser(sam.userId)
  if (error) throw new Error(`le banc n’a pas rendu le compte ${sam.email} : ${error.message}`)
  const { error: household } = await admin().from('household').delete().eq('id', sam.householdId)
  if (household) throw new Error(`le banc n’a pas rendu le foyer : ${household.message}`)
  await owner.end()
})

describe('une ligne de recette à confirmer, sur la liste', () => {
  it('se lit sous le nom que la recette écrit, sans cumul avec l’aliment deviné ni son placard', rolledBack(async () => {
    const { chili, fish, session, doubtfulKey, foodKey } = await menu()
    expect(await list()).toEqual([
      expect.objectContaining({
        line_key: foodKey, label: 'Lieu noir', state: 'to_buy', to_buy: { g: 200 }, at_home: { g: 100 },
        recipe_ids: [fish],
      }),
      expect.objectContaining({
        line_key: doubtfulKey, food_id: null, label: BEANS_NAME, aisle: 'other', state: 'to_buy', to_buy: { g: 200 },
        at_home: {}, recipe_ids: [chili], sessions: [session], covered: [],
      }),
    ])
  }))

  it('suit l’état écrit sur la ligne avant sa confiance', rolledBack(async () => {
    const { doubtfulKey } = await menu({ state: 'to_confirm', confidence: null })
    expect(await lineOf(doubtfulKey)).toMatchObject({ label: BEANS_NAME, to_buy: { g: 200 } })
  }))

  it('redevient l’aliment une fois la ligne reconnue, même de faible confiance', rolledBack(async () => {
    const { doubtfulKey, foodKey } = await menu({ state: 'recognized', confidence: 0.5 })
    expect(await lineOf(doubtfulKey)).toBeUndefined()
    expect(await lineOf(foodKey)).toMatchObject({ to_buy: { g: 400 } })
  }))

  /** Une session de 4 parts d'une recette pour 4, faite de `lines`, et la clé de liste de chacune. */
  async function recipeOf(lines: Ingredient[]) {
    const recipe = await addRecipe(owner, sam.householdId, lines)
    const session = await addSession(owner, sam.householdId, 'shopping', [{ recipe, servings: 4, title: 'Lasagnes' }])
    const { rows } = await owner.query(
      'select id from public.recipe_ingredient where recipe_id = $1 order by ordinal', [recipe])
    return { recipe, session, keys: rows.map(row => `label:a-confirmer--${row.id}`) }
  }

  // Vérification du monde Cuisiner (17/12) : « 50 cl de béchamel », pas reconnue, ne faisait aucune ligne, et « J'ai
  // fini » disait « Tout est là ! » sans elle.
  it('pas reconnue, elle se lit sous le nom que la recette écrit, et retient sa session', rolledBack(async () => {
    const { recipe, session, keys: [bechamel] } = await recipeOf(
      [{ food: null, qty: 50, unit: 'cl', text: '50 cl de béchamel', state: 'not_recognized' }])
    expect(await lineOf(bechamel!)).toMatchObject({
      food_id: null, label: 'Béchamel', aisle: 'other', state: 'to_buy', to_buy: { cl: 50 }, recipe_ids: [recipe],
      sessions: [session], covered: [],
    })
  }))

  // Vérification du monde Cuisiner (17/12, tour 5) : « 1 boîte (400 g) de tomates concassées » faisait « De tomates
  // concassées ».
  it('se lit sans le « de » qui suit le poids du contenant entre parenthèses', rolledBack(async () => {
    const { keys: [tomatoes, yogurt] } = await recipeOf([
      { food: null, qty: 400, unit: 'g', text: '1 boîte (400 g) de tomates concassées', state: 'not_recognized' },
      { food: null, qty: 250, unit: 'g', text: '2 pots (125 g) d’yaourt nature', state: 'not_recognized' },
    ])
    expect(await lineOf(tomatoes!)).toMatchObject({ label: 'Tomates concassées', to_buy: { g: 400 } })
    expect(await lineOf(yogurt!)).toMatchObject({ label: 'Yaourt nature', to_buy: { g: 250 } })
  }))

  // Vérification finale (verif-banc, tour 4, T4-7) : jow écrit « 1 cuil. à café Piment doux », « 2 Cuil. à soupe » ; le
  // nom de la ligne gardait la mesure abrégée (« Cuil. à café Piment doux »).
  it('se lit sans la mesure que la recette écrit, même abrégée', rolledBack(async () => {
    const { keys: [pepper, velvet, tomato, rose, bouquet] } = await recipeOf([
      { food: null, qty: 1, unit: 'c. à café', grams: 5, text: '1 cuil. à café Piment doux', state: 'to_confirm' },
      { food: null, qty: 2, unit: 'c. à soupe', grams: 30, text: '2 Cuil. à soupe Velouté de tomates',
        state: 'to_confirm' },
      { food: null, qty: 1, unit: 'c. à soupe', grams: 15, text: '1 c-a-soupe de concentré de tomate',
        state: 'to_confirm' },
      { food: null, qty: 2, unit: 'verre', grams: 250, text: '2 flûtes de rosé', state: 'to_confirm' },
      { food: null, qty: 1, unit: null, grams: 10, text: '1 bouquet garni', state: 'to_confirm' },
    ])
    expect(await lineOf(pepper!)).toMatchObject({ label: 'Piment doux' })
    expect(await lineOf(velvet!)).toMatchObject({ label: 'Velouté de tomates' })
    expect(await lineOf(tomato!)).toMatchObject({ label: 'Concentré de tomate' })
    expect(await lineOf(rose!)).toMatchObject({ label: 'Rosé' })
    expect(await lineOf(bouquet!)).toMatchObject({ label: 'Bouquet garni' })
  }))

  it('comptée dans une unité que la liste ne mesure pas, elle garde cette unité dans son nom', rolledBack(async () => {
    const dish = await ciqual('25081')
    const { keys: [sheets] } = await recipeOf([
      { food: dish, qty: 12, unit: 'feuille', grams: 6, text: '12 feuilles de lasagnes (fraîches)', state: 'to_confirm' },
    ])
    expect(await lineOf(sheets!)).toMatchObject({ label: 'Feuilles de lasagnes', to_buy: { piece: 12 } })
  }))

  it('une pincée ne s’achète pas, même d’un aliment à confirmer', rolledBack(async () => {
    const { keys: [nutmeg] } = await recipeOf(
      [{ food: await ciqual('11048'), qty: 1, unit: 'pincée', text: '1 pincée de muscade', state: 'to_confirm' }])
    expect(await lineOf(nutmeg!)).toBeUndefined()
  }))
})

describe('une ligne de recette à confirmer, et les gestes de la liste', () => {
  it('cochée, elle entre au frigo sous le nom que la recette écrit, sans aliment', rolledBack(async () => {
    const { session, doubtfulKey, foodKey } = await menu()
    expect(await asSam('public.cuisiner_coche($1, $2, 0)', [doubtfulKey, JSON.stringify([{ amount: 200, unit: 'g' }])]))
      .toMatchObject({ status: 'ok', version: 1 })
    const { rows } = await owner.query(
      'select label, food_id, quantity::float, unit, location from public.stock_item where shopping_line_id = $1',
      [doubtfulKey])
    expect(rows).toEqual([{ label: BEANS_NAME, food_id: null, quantity: 200, unit: 'g', location: 'frigo' }])
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'checked', covered: [session] })
    expect(await lineOf(foodKey)).toMatchObject({ state: 'to_buy', to_buy: { g: 200 } })
  }))

  /** `doubtfulKey` prise il y a 30 h, et ce qu'elle a fait entrer au frigo. */
  async function checkedYesterday(doubtfulKey: string) {
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, label, taken, checked_by, checked_at)
       values ($1, $2, $3, '[{"amount": 200, "unit": "g"}]', $4, $5)`,
      [sam.householdId, doubtfulKey, BEANS, sam.userId, new Date(Date.now() - 30 * HOUR)])
    await owner.query(
      `insert into public.stock_item (household_id, label, quantity, unit, location, source, shopping_line_id)
       values ($1, $2, 200, 'g', 'frigo', 'courses', $3)`, [sam.householdId, BEANS, doubtfulKey])
  }

  it('cochée il y a plus de 24 h, elle reste prise tant que la session la demande', rolledBack(async () => {
    const { doubtfulKey } = await menu()
    await checkedYesterday(doubtfulKey)
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'checked', label: BEANS_NAME })
  }))

  it('cochée il y a plus de 24 h, elle reste prise un jour après une session finie', rolledBack(async () => {
    const { session, doubtfulKey } = await menu(undefined, 'stored')
    await owner.query('update public.cook_session set ended_at = $2 where id = $1', [session, new Date(Date.now() - HOUR)])
    await checkedYesterday(doubtfulKey)
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'checked', label: BEANS, recipe_ids: [] })
  }))

  it('« Non, j’en ai » la dit chez toi sans couvrir l’aliment deviné', rolledBack(async () => {
    const { session, doubtfulKey, foodKey } = await menu()
    expect(await asSam('public.cuisiner_en_ai($1, 0)', [doubtfulKey])).toMatchObject({ status: 'ok' })
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'at_home', covered: [session] })
    expect(await lineOf(foodKey)).toMatchObject({ state: 'to_buy', to_buy: { g: 200 }, covered: [] })
  }))

  it('« Je n’en ai plus » la remet à acheter', rolledBack(async () => {
    const { doubtfulKey } = await menu()
    await asSam('public.cuisiner_en_ai($1, 0)', [doubtfulKey])
    expect(await asSam('public.cuisiner_sort_du_placard($1, 0)', [doubtfulKey])).toMatchObject({ status: 'ok' })
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'to_buy', to_buy: { g: 200 } })
  }))

  it('« Pas trouvé » ne propose aucun voisin et fait retirer sa seule recette', rolledBack(async () => {
    const { chili, session, doubtfulKey } = await menu()
    expect(await asSam(`public.cuisiner_pas_trouve($1, 'replace', 0)`, [doubtfulKey]))
      .toMatchObject({ status: 'ok', proposal: null })
    expect(await asSam(`public.cuisiner_pas_trouve($1, 'without', 0)`, [doubtfulKey])).toEqual({
      status: 'remove_recipe', recipes: [{ session_id: session, recipe_id: chili, title: 'Chili' }],
    })
  }))

  it('« D’accord » sur un remplaçant de l’aliment deviné est refusé', rolledBack(async () => {
    const { doubtfulKey } = await menu()
    expect(await asSam('public.cuisiner_remplace($1, $2, 0)', [doubtfulKey, await ciqual('26047')]))
      .toEqual({ status: 'remplacant_refuse' })
  }))

  it('retirée, elle ne fait retirer que sa recette', rolledBack(async () => {
    const { chili, session, doubtfulKey } = await menu()
    expect(await asSam('public.cuisiner_retire_une_ligne($1, 0)', [doubtfulKey])).toEqual({
      status: 'remove_recipe', recipes: [{ session_id: session, recipe_id: chili, title: 'Chili' }],
    })
  }))

  it('retirée une fois sa session finie, elle part pour de bon et se coche de nouveau', rolledBack(async () => {
    const { session, doubtfulKey } = await menu(undefined, 'stored')
    await owner.query('update public.cook_session set ended_at = $2 where id = $1', [session, new Date(Date.now() - HOUR)])
    await checkedYesterday(doubtfulKey)
    expect(await asSam('public.cuisiner_retire_une_ligne($1, 1)', [doubtfulKey])).toEqual({ status: 'ok' })
    const { rows } = await owner.query('select 1 from public.shopping_line where household_id = $1 and line_key = $2',
      [sam.householdId, doubtfulKey])
    expect(rows).toEqual([])
  }))

  it('« J’ai fini, je les ai » la couvre comme les autres articles', rolledBack(async () => {
    const { session, doubtfulKey, foodKey } = await menu()
    expect(await asSam(`public.cuisiner_finit_les_courses($1, 'have_them')`, [session]))
      .toMatchObject({ status: 'ok', blocking: [] })
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'at_home', covered: [session] })
    expect(await lineOf(foodKey)).toMatchObject({ state: 'at_home', covered: [session] })
  }))
})

// Vérification du monde Cuisiner (18/12, tour 7) : « 300 g de riz arborio » restait à acheter avec 500 g de « Riz
// arborio » rangés au frigo à la main, sans aliment.
describe('une ligne de recette à confirmer, et le placard du même nom', () => {
  /** Un article rangé à la main, sans aliment sauf `food`, et que nulle ligne de la liste n'a fait entrer. */
  async function shelved(label: string, quantity: number, food: string | null = null) {
    const { rows } = await owner.query(
      `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
       values ($1, $2, $3, $4, 'g', 'frigo') returning id`, [sam.householdId, label, food, quantity])
    return rows[0].id as string
  }

  it('un article sans aliment au même nom la dit chez toi', rolledBack(async () => {
    const { doubtfulKey, foodKey } = await menu()
    await shelved('haricots NOIRS', 500)
    await shelved('Haricots rouges', 1000)
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'at_home', to_buy: {}, at_home: { g: 500 } })
    expect(await lineOf(foodKey)).toMatchObject({ state: 'to_buy', to_buy: { g: 200 }, at_home: { g: 100 } })
  }))

  it('un article du même nom rangé sous un aliment ne la couvre pas', rolledBack(async () => {
    const { blackCod, doubtfulKey } = await menu()
    await shelved(BEANS_NAME, 500, blackCod)
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'to_buy', to_buy: { g: 200 }, at_home: {} })
  }))

  it('deux lignes du même nom ne comptent l’article qu’une fois', rolledBack(async () => {
    const blackCod = await ciqual('26134')
    const beans = { food: blackCod, qty: 200, unit: 'g', text: BEANS, confidence: 0.5 }
    const [chili, salad] = [await addRecipe(owner, sam.householdId, [beans]),
      await addRecipe(owner, sam.householdId, [beans])]
    await addSession(owner, sam.householdId, 'shopping',
      [{ recipe: chili, servings: 4, title: 'Chili' }, { recipe: salad, servings: 4, title: 'Salade' }])
    const keys = [`label:a-confirmer--${await ingredientOf(chili)}`, `label:a-confirmer--${await ingredientOf(salad)}`]
    await shelved(BEANS_NAME, 300)
    const lines = (await list()).filter(line => keys.includes(line.line_key))
    expect(lines.map(line => line.at_home.g ?? 0).reduce((sum, grams) => sum + grams, 0)).toBe(300)
    expect(lines.map(line => line.state).sort()).toEqual(['at_home', 'to_buy'])
  }))

  it('« Je n’en ai plus » le sort du placard et la remet à acheter', rolledBack(async () => {
    const { doubtfulKey } = await menu()
    const beans = await shelved(BEANS_NAME, 500)
    const other = await shelved('Haricots rouges', 1000)
    const { version } = (await lineOf(doubtfulKey))!
    expect(await asSam('public.cuisiner_sort_du_placard($1, $2)', [doubtfulKey, version]))
      .toMatchObject({ status: 'ok' })
    const { rows } = await owner.query('select id from public.stock_item where id = any($1)', [[beans, other]])
    expect(rows).toEqual([{ id: other }])
    expect(await lineOf(doubtfulKey)).toMatchObject({ state: 'to_buy', to_buy: { g: 200 } })
  }))
})

describe('une ligne de recette à confirmer, hors de la liste', () => {
  it('rend inconnue l’estimation d’un menu plutôt que de la tirer du prix de l’aliment deviné', rolledBack(async () => {
    const { blackCod, chili, fish, session } = await menu()
    await owner.query(
      `insert into public.household_price (household_id, label, food_id, unit, avg_price_eur, last_price_eur)
       values ($1, 'Lieu noir', $2, 'kg', 20, 20)`, [sam.householdId, blackCod])
    const estimate = async (recipes: string[]) => {
      const { rows } = await owner.query('select private.cuisiner_estimation_du_menu($1, $2, $3) as cents',
        [sam.householdId, session, JSON.stringify(recipes.map(recipe => ({ recipe_id: recipe, servings: 4 })))])
      return rows[0].cents
    }
    expect(await estimate([fish])).toBe(400)
    expect(await estimate([chili, fish])).toBeNull()
  }))
})
