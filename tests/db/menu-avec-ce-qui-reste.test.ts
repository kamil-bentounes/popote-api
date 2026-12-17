/**
 * Ce que la migration 0982 doit tenir pour « Avec ce qui reste » (spec Cuisiner § 6.2 et § 9.1) : les entrées du menu
 * (`public.cuisiner_entrees_du_menu`) ne disent un aliment au placard que s'il en reste une fois servies les sessions
 * ouvertes plus anciennes, celles que la liste de courses sert d'abord. Chaque cas joue dans une transaction annulée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession } from './helpers/courses'
import { connexion } from './helpers/pg'

const NOW = new Date('2026-12-17T12:00:00Z')
const hoursAgo = (hours: number) => new Date(NOW.getTime() - hours * 3_600_000)

let sam: Actor
let owner: pg.Client
let beef: string
let hachis: string

/** Les aliments du placard que les entrées du menu de cette session prêtent au hachis. */
async function leftoversForHachis(session: string): Promise<string[]> {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: sam.userId, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query('select public.cuisiner_entrees_du_menu($1) as inputs', [session])
    const recipe = rows[0].inputs.recipes.find((entry: { id: string }) => entry.id === hachis)
    return recipe.stock.map((food: { food_id: string }) => food.food_id)
  } finally {
    await owner.query('reset role')
  }
}

async function stock(quantity: number | null, unit: string | null) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'Bœuf haché', $2, $3, $4, 'frigo')`, [sam.householdId, beef, quantity, unit])
}

/** Le menu de Léa : le hachis pour 4, qui demande 500 g de bœuf. */
const leasMenu = (createdAt: Date, state: 'menu' | 'cooking' = 'menu') =>
  addSession(owner, sam.householdId, state, [{ recipe: hachis, servings: 4, title: 'Hachis parmentier' }], createdAt)

/** La session de Sam, qui demande un menu à Popote. */
const samsSession = (createdAt: Date) => addSession(owner, sam.householdId, 'menu', [], createdAt)

const rolledBack = (body: () => Promise<void>) => async () => {
  await owner.query('begin')
  try {
    await owner.query(`select set_config('popote.maintenant', $1, true)`, [NOW.toISOString()])
    beef = await addFood(owner, 'Bœuf, haché')
    hachis = await addRecipe(owner, sam.householdId, [{ food: beef, qty: 500, unit: 'g', grams: 500 }])
    await owner.query('update public.recipe set plannable = true where id = $1', [hachis])
    await body()
  } finally {
    await owner.query('rollback')
  }
}

beforeAll(async () => {
  sam = await makeActor('sam-avec-ce-qui-reste-0982')
  owner = await connexion()
})

afterAll(async () => {
  const fail = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  fail('le compte', (await admin().auth.admin.deleteUser(sam.userId)).error)
  fail('le foyer', (await admin().from('household').delete().eq('id', sam.householdId)).error)
  await owner.end()
})

describe('« Avec ce qui reste » (§ 6.2, § 9.1)', () => {
  it('le bœuf que le menu plus ancien de Léa demande en entier n’est plus un reste', rolledBack(async () => {
    await stock(500, 'g')
    await leasMenu(hoursAgo(2))

    expect(await leftoversForHachis(await samsSession(hoursAgo(1)))).toEqual([])
  }))

  it('ce qui dépasse le menu de Léa reste, même compté dans une autre unité', rolledBack(async () => {
    await stock(0.6, 'kg')
    await leasMenu(hoursAgo(2))

    expect(await leftoversForHachis(await samsSession(hoursAgo(1)))).toEqual([beef])
  }))

  it('une session en cuisine passe avant, quelle que soit son heure', rolledBack(async () => {
    await stock(500, 'g')
    await leasMenu(hoursAgo(1), 'cooking')

    expect(await leftoversForHachis(await samsSession(hoursAgo(2)))).toEqual([])
  }))

  it('un menu plus récent ne prend rien à la session de Sam', rolledBack(async () => {
    await stock(500, 'g')
    const session = await samsSession(hoursAgo(2))
    await leasMenu(hoursAgo(1))

    expect(await leftoversForHachis(session)).toEqual([beef])
  }))

  it('un menu qui fait sans, ou qui dit l’avoir déjà, ne prend rien au placard', rolledBack(async () => {
    await stock(500, 'g')
    for (const mode of ['without', 'have']) {
      const lea = await leasMenu(hoursAgo(3))
      await owner.query('insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, $3)',
        [lea, beef, mode])
    }

    expect(await leftoversForHachis(await samsSession(hoursAgo(1)))).toEqual([beef])
  }))

  it('des boîtes que le menu demande en boîtes, en entier, ne sont plus un reste', rolledBack(async () => {
    await owner.query(`update public.recipe_ingredient set qty = 2, unit = 'boîte', grams_reference = null
                        where recipe_id = $1`, [hachis])
    await stock(2, 'boîtes')
    await leasMenu(hoursAgo(2))

    expect(await leftoversForHachis(await samsSession(hoursAgo(1)))).toEqual([])
  }))

  it('des boîtes ne se comptent pas contre les grammes que le menu demande', rolledBack(async () => {
    await stock(2, 'boîte')
    await leasMenu(hoursAgo(2))

    expect(await leftoversForHachis(await samsSession(hoursAgo(1)))).toEqual([beef])
  }))

  it('un aliment deviné sans certitude n’est pas un reste : la liste ne le prend pas au placard (0700)',
    rolledBack(async () => {
      await stock(500, 'g')
      await owner.query(`update public.recipe_ingredient set state = 'to_confirm' where recipe_id = $1`, [hachis])

      expect(await leftoversForHachis(await samsSession(hoursAgo(1)))).toEqual([])
    }))

  it('un aliment sûr sur une autre ligne de la recette reste un reste', rolledBack(async () => {
    await stock(500, 'g')
    await owner.query(
      `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, state)
       values ($1, 1, 'du bœuf, peut-être', $2, 1, 'to_confirm')`, [hachis, beef])

    expect(await leftoversForHachis(await samsSession(hoursAgo(1)))).toEqual([beef])
  }))

  it('un article du placard sans quantité comparable reste un reste : on ne sait pas qu’il est pris',
    rolledBack(async () => {
      await stock(null, null)
      await leasMenu(hoursAgo(2))

      expect(await leftoversForHachis(await samsSession(hoursAgo(1)))).toEqual([beef])
    }))
})
