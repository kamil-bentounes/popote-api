/**
 * Ce que les migrations 0374 et 0381 doivent tenir : `public.cuisiner_coche`, cocher une ligne de la liste (spec
 * § 9.2, critères 9 et 46) ; et 0771 : `public.cuisiner_coche_rejouee`, la réponse d'une coche rejouée, sans verrou. Cocher pose un état : la quantité prise, qui l'a prise, et l'article au placard, une fois.
 * Une ligne prise en partie se complète de ce qui manque ; une ligne sans quantité se coche sans quantité (0381).
 * Les cas ordinaires jouent dans une transaction annulée ; ceux de deux téléphones, sur un foyer à eux, validés.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession } from './helpers/courses'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

type Quantity = { amount: number; unit: string }
type Result = { status: string; version?: number; ready?: string[] }

const NOW = new Date('2026-11-20T12:00:00Z')
const hoursAgo = (hours: number) => new Date(NOW.getTime() - hours * 3_600_000)
const CEREALS = 'produits céréaliers'

let sam: Actor
let neighbour: Actor
let lea: string
let stranger: string
let owner: pg.Client
const opened: pg.Client[] = []

const foodKey = (food: string) => `food:${food}`

/**
 * Coche comme le client : rôle `authenticated`, `auth.uid()` = cette personne, dans la transaction en cours. Une
 * chaîne passe telle quelle (`300.0` : `JSON.stringify` l'écrirait `300`).
 */
async function checkAs(person: string, line: string, taken: unknown, version: number | null): Promise<Result> {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: person, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query('select public.cuisiner_coche($1, $2, $3) as result',
      [line, typeof taken === 'string' ? taken : JSON.stringify(taken), version])
    return rows[0].result
  } finally {
    await owner.query('reset role')
  }
}

/** La réponse d'une coche rejouée, comme la route la demande avant de cocher (0771) : `null` s'il faut cocher. */
async function replayAs(person: string, line: string, taken: unknown, version: number): Promise<Result | null> {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: person, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query('select public.cuisiner_coche_rejouee($1, $2, $3) as result',
      [line, typeof taken === 'string' ? taken : JSON.stringify(taken), version])
    return rows[0].result
  } finally {
    await owner.query('reset role')
  }
}

async function lineOf(key: string, household = sam.householdId) {
  const { rows } = await owner.query(
    `select l.state, l.to_buy, l.taken, l.checked_by, l.version
       from private.cuisiner_liste($1) l where l.line_key = $2`, [household, key])
  return rows[0]
}

async function stockOf(key: string, household = sam.householdId) {
  const { rows } = await owner.query(
    `select label, food_id, quantity::float as quantity, unit, location, source, frozen_at, expires_at
       from public.stock_item where household_id = $1 and shopping_line_id = $2 order by unit`, [household, key])
  return rows
}

async function sessionState(session: string) {
  const { rows } = await owner.query('select state from public.cook_session where id = $1', [session])
  return rows[0].state as string
}

/** Une session de Sam, dans cet état, d'une recette de 4 parts qui demande ces quantités (sans unité : pièces). */
async function menu(ingredients: { food: string; qty: number; unit?: string }[], state: 'menu' | 'shopping' = 'menu',
  household = sam.householdId, client = owner) {
  const recipe = await addRecipe(client, household, ingredients)
  const session = await addSession(client, household, state, [{ recipe, servings: 4 }], hoursAgo(1))
  return { recipe, session }
}

/** Une ligne détachée, gardée comme « Ajouter » la gardera (C4). */
async function detached(name: string, aisle: string) {
  const key = `label:${name.toLowerCase()}`
  await owner.query(
    `insert into public.shopping_line (household_id, line_key, label, aisle, detached, detached_amount, detached_unit)
     values ($1, $2, $3, $4, true, 1, 'piece')`, [sam.householdId, key, name, aisle])
  return key
}

/** Joue `body` dans une transaction annulée à la fin, à l'heure `NOW`. */
const rolledBack = (body: () => Promise<void>) => async () => {
  await owner.query('begin')
  try {
    await owner.query(`select set_config('popote.maintenant', $1, true)`, [NOW.toISOString()])
    await body()
  } finally {
    await owner.query('rollback')
  }
}

beforeAll(async () => {
  sam = await makeActor('sam-cocher-0374')
  neighbour = await makeActor('voisin-cocher-0374')
  lea = (await makeOrphan()).userId
  stranger = (await makeOrphan()).userId
  owner = await connexion()
  await owner.query(`insert into public.user_profile (id, household_id, display_name) values ($1, $2, 'Léa')`,
    [lea, sam.householdId])
})

afterAll(async () => {
  for (const client of opened) await client.end().catch(() => {})
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, neighbour.userId, lea, stranger])
    check(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('cocher une ligne (§ 9.2)', () => {
  it('une ligne jamais écrite naît cochée en version 1, et l’article entre au placard', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu([{ food: rice, qty: 300, unit: 'g' }])
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 300, unit: 'g' }], 0))
      .toEqual({ status: 'ok', version: 1, ready: [] })
    expect(await lineOf(foodKey(rice))).toEqual({ state: 'checked', to_buy: {},
      taken: [{ amount: 300, unit: 'g' }], checked_by: sam.userId, version: 1 })
    expect(await stockOf(foodKey(rice))).toEqual([{ label: 'Riz', food_id: rice, quantity: 300, unit: 'g',
      location: 'placard', source: 'courses', frozen_at: null, expires_at: null }])
  }))

  it('cocher pose un état : la même quantité, de l’un ou de l’autre, ne fait rien de plus', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu([{ food: rice, qty: 300, unit: 'g' }])
    await checkAs(sam.userId, foodKey(rice), [{ amount: 300, unit: 'g' }], 0)
    expect(await checkAs(lea, foodKey(rice), '[{"unit": "g", "amount": 300.0}]', 0))
      .toEqual({ status: 'already_done', version: 1 })
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 300, unit: 'g' }], 1))
      .toEqual({ status: 'already_done', version: 1 })
    expect(await lineOf(foodKey(rice))).toMatchObject({ checked_by: sam.userId, version: 1 })
    const { rows } = await owner.query('select count(*)::int as n from public.stock_item where food_id = $1', [rice])
    expect(rows[0].n).toBe(1)
  }))

  it('une autre quantité, ou une version périmée : la ligne a changé', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu([{ food: rice, qty: 300, unit: 'g' }])
    await checkAs(sam.userId, foodKey(rice), [{ amount: 300, unit: 'g' }], 0)
    expect(await checkAs(lea, foodKey(rice), [{ amount: 400, unit: 'g' }], 1)).toEqual({ status: 'ligne_changee' })
    expect(await checkAs(lea, foodKey(rice), [{ amount: 300, unit: 'g' }, { amount: 1, unit: 'piece' }], 1))
      .toEqual({ status: 'ligne_changee' })
    const paper = await detached('Essuie-tout', 'cleaning')
    expect(await checkAs(sam.userId, paper, [{ amount: 1, unit: 'piece' }], 0)).toEqual({ status: 'ligne_changee' })
    expect(await lineOf(paper)).toMatchObject({ state: 'to_buy', taken: null, version: 1 })
    expect(await stockOf(foodKey(rice))).toHaveLength(1)
  }))

  it('une ligne qui n’est plus sur la liste a changé', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 300, unit: 'g' }], 0))
      .toEqual({ status: 'ligne_changee' })
    expect(await checkAs(sam.userId, 'label:jamais-vue', [{ amount: 1, unit: 'piece' }], 0))
      .toEqual({ status: 'ligne_changee' })
    const { rows } = await owner.query('select count(*)::int as n from public.shopping_line where household_id = $1',
      [sam.householdId])
    expect(rows[0].n).toBe(0)
  }))

  it('deux quantités prises : deux entrées au placard, une pièce en unités', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette', 'légumes')
    await menu([{ food: zucchini, qty: 300, unit: 'g' }, { food: zucchini, qty: 2 }])
    expect(await checkAs(sam.userId, foodKey(zucchini), [{ amount: 2, unit: 'piece' }, { amount: 300, unit: 'g' }], 0))
      .toMatchObject({ status: 'ok' })
    expect((await stockOf(foodKey(zucchini))).map(({ quantity, unit, location }) => ({ quantity, unit, location })))
      .toEqual([{ quantity: 300, unit: 'g', location: 'frigo' }, { quantity: 2, unit: 'u', location: 'frigo' }])
    expect((await lineOf(foodKey(zucchini))).taken)
      .toEqual([{ amount: 300, unit: 'g' }, { amount: 2, unit: 'piece' }])
  }))

  // « Pois chiche 4 » se cochait en « 4 u » : un placard en pièces, que ni la liste ni le rangement ne comptaient (1171).
  it('des boîtes se cochent en boîtes, entrent au placard en boîtes, et en sortent décochées', rolledBack(async () => {
    const chickpeas = await addFood(owner, 'Pois chiche, appertisé, égoutté', 'légumineuses cuites')
    await menu([{ food: chickpeas, qty: 4, unit: 'boîte' }])
    const key = foodKey(chickpeas)
    expect(await lineOf(key)).toMatchObject({ state: 'to_buy', to_buy: { boîte: 4 } })

    expect(await checkAs(sam.userId, key, [{ amount: 4, unit: 'boîte' }], 0)).toMatchObject({ status: 'ok' })
    expect(await lineOf(key)).toMatchObject({ state: 'checked', to_buy: {}, taken: [{ amount: 4, unit: 'boîte' }] })
    expect((await stockOf(key)).map(({ quantity, unit, location }) => ({ quantity, unit, location })))
      .toEqual([{ quantity: 4, unit: 'boîte', location: 'placard' }])

    await owner.query(`select set_config('request.jwt.claims', $1, true)`,
      [JSON.stringify({ sub: sam.userId, role: 'authenticated' })])
    await owner.query('set local role authenticated')
    const { rows } = await owner.query('select public.cuisiner_decoche($1, 1) as result', [key])
    await owner.query('reset role')
    expect(rows[0].result).toMatchObject({ status: 'ok', removed: [{ amount: 4, unit: 'boîte' }], kept: [] })
    expect(await stockOf(key)).toEqual([])
    expect(await lineOf(key)).toMatchObject({ state: 'to_buy', to_buy: { boîte: 4 } })
  }))

  it('l’article se range selon son rayon ; l’entretien et l’hygiène n’entrent pas au placard', rolledBack(async () => {
    const peas = await addFood(owner, 'Petits pois surgelés', 'légumes')
    const steak = await addFood(owner, 'Steak', 'viandes crues')
    const yoghurt = await addFood(owner, 'Yaourt', null, 'produits laitiers et assimilés')
    await menu([{ food: peas, qty: 500, unit: 'g' }, { food: steak, qty: 2 }, { food: yoghurt, qty: 4 }])
    const paper = await detached('Essuie-tout', 'cleaning')
    const soap = await detached('Savon', 'hygiene')
    const candles = await detached('Bougies', 'other')
    for (const [key, version] of [[foodKey(peas), 0], [foodKey(steak), 0], [foodKey(yoghurt), 0], [paper, 1],
      [soap, 1], [candles, 1]] as const)
      expect(await checkAs(sam.userId, key, [{ amount: 1, unit: 'piece' }], version)).toMatchObject({ status: 'ok' })
    const [frozen] = await stockOf(foodKey(peas))
    expect(frozen).toMatchObject({ location: 'congelateur', frozen_at: NOW,
      expires_at: new Date(NOW.getTime() + 90 * 86_400_000) })
    expect((await stockOf(foodKey(steak)))[0].location).toBe('frigo')
    expect((await stockOf(foodKey(yoghurt)))[0].location).toBe('frigo')
    expect(await stockOf(paper)).toEqual([])
    expect(await stockOf(soap)).toEqual([])
    expect(await stockOf(candles)).toEqual([{ label: 'Bougies', food_id: null, quantity: 1, unit: 'u',
      location: 'placard', source: 'courses', frozen_at: null, expires_at: null }])
    expect(await lineOf(paper)).toMatchObject({ state: 'checked', version: 2 })
  }))

  it('une conserve se range au placard, pas au frigo', rolledBack(async () => {
    const corn = await addFood(owner, 'Maïs doux, appertisé, égoutté', 'légumes')
    await menu([{ food: corn, qty: 150, unit: 'g' }])
    expect(await checkAs(sam.userId, foodKey(corn), [{ amount: 150, unit: 'g' }], 0)).toMatchObject({ status: 'ok' })
    expect((await stockOf(foodKey(corn)))[0].location).toBe('placard')
  }))

  it('une coche qui ne compte plus se recoche : l’ancienne entrée n’est plus celle de la ligne', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at)
       values ($1, $2, $3, 'Riz', '[{"amount": 300, "unit": "g"}]', $4, $5)`,
      [sam.householdId, foodKey(rice), rice, lea, hoursAgo(72)])
    await owner.query(
      `insert into public.stock_item (household_id, label, food_id, quantity, unit, location, source, shopping_line_id)
       values ($1, 'Riz', $2, 50, 'g', 'placard', 'courses', $3)`, [sam.householdId, rice, foodKey(rice)])
    await menu([{ food: rice, qty: 500, unit: 'g' }])
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'to_buy', taken: null, version: 1 })
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 450, unit: 'g' }], 1))
      .toEqual({ status: 'ok', version: 2, ready: [] })
    expect((await stockOf(foodKey(rice))).map(({ quantity }) => quantity)).toEqual([450])
    const { rows } = await owner.query(
      'select quantity::float as quantity, shopping_line_id from public.stock_item where food_id = $1 order by quantity',
      [rice])
    expect(rows).toEqual([{ quantity: 50, shopping_line_id: null }, { quantity: 450, shopping_line_id: foodKey(rice) }])
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'checked', checked_by: sam.userId })
  }))

  it('la coche d’une session rangée ne s’ajoute pas à celle d’une session ouverte après', rolledBack(async () => {
    const tomato = await addFood(owner, 'Tomate', 'légumes')
    const recipe = await addRecipe(owner, sam.householdId, [{ food: tomato, qty: 400, unit: 'g' }])
    const stored = await addSession(owner, sam.householdId, 'stored', [{ recipe, servings: 4 }], hoursAgo(5))
    await owner.query('update public.cook_session set ended_at = $2 where id = $1', [stored, hoursAgo(2)])
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at)
       values ($1, $2, $3, 'Tomate', '[{"amount": 400, "unit": "g"}]', $4, $5)`,
      [sam.householdId, foodKey(tomato), tomato, sam.userId, hoursAgo(3)])
    await menu([{ food: tomato, qty: 300, unit: 'g' }])
    expect(await checkAs(lea, foodKey(tomato), [{ amount: 300, unit: 'g' }], 1))
      .toEqual({ status: 'ok', version: 2, ready: [] })
    expect(await lineOf(foodKey(tomato))).toMatchObject({ state: 'checked', taken: [{ amount: 300, unit: 'g' }],
      checked_by: lea })
  }))

  it('le dernier article d’une session la rend prête, et le dit', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    const onion = await addFood(owner, 'Oignon', 'légumes')
    const { session } = await menu([{ food: rice, qty: 300, unit: 'g' }, { food: onion, qty: 2 }], 'shopping')
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 300, unit: 'g' }], 0))
      .toEqual({ status: 'ok', version: 1, ready: [] })
    expect(await sessionState(session)).toBe('shopping')
    expect(await checkAs(lea, foodKey(onion), [{ amount: 2, unit: 'piece' }], 0))
      .toEqual({ status: 'ok', version: 1, ready: [session] })
    expect(await sessionState(session)).toBe('ready')
  }))

  it('une prise qui ne couvre pas le besoin ne rend pas la session prête', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    const { session } = await menu([{ food: rice, qty: 300, unit: 'g' }], 'shopping')
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 200, unit: 'g' }], 0))
      .toEqual({ status: 'ok', version: 1, ready: [] })
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'partly', to_buy: { g: 100 } })
    expect(await sessionState(session)).toBe('shopping')
  }))

  it('critère 46 : la coche reste valable sans la recette ; le besoin à 500 g redemande 200 g', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    const { recipe, session } = await menu([{ food: rice, qty: 300, unit: 'g' }])
    await checkAs(lea, foodKey(rice), [{ amount: 300, unit: 'g' }], 0)
    await owner.query('update public.cook_session_recipe set dropped_at = now() where session_id = $1 and recipe_id = $2',
      [session, recipe])
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'checked', to_buy: {},
      taken: [{ amount: 300, unit: 'g' }], checked_by: lea })
    await menu([{ food: rice, qty: 500, unit: 'g' }])
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'partly', to_buy: { g: 200 },
      taken: [{ amount: 300, unit: 'g' }], checked_by: lea })
  }))

  it('une quantité prise est une ou deux quantités positives, bornées, d’unités distinctes', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu([{ food: rice, qty: 300, unit: 'g' }])
    for (const taken of [[{ amount: 0, unit: 'g' }], [{ amount: -1, unit: 'g' }], [{ amount: 100_001, unit: 'g' }],
      [{ amount: 10_001, unit: 'cl' }], [{ amount: 1_001, unit: 'piece' }], [{ amount: 1_001, unit: 'boîte' }],
      [{ amount: 1, unit: 'kg' }], [{ amount: 1, unit: 'boîtes' }],
      [{ amount: '300', unit: 'g' }], [{ amount: 300 }], [{ amount: 300, unit: 'g', note: 'x' }],
      [{ amount: 300, unit: 'g' }, { amount: 1, unit: 'g' }],
      [{ amount: 1, unit: 'g' }, { amount: 1, unit: 'cl' }, { amount: 1, unit: 'piece' }], {}, '"riz"', null])
      expect(await checkAs(sam.userId, foodKey(rice), taken, 0), JSON.stringify(taken))
        .toEqual({ status: 'parametre_invalide' })
    for (const [line, version] of [[foodKey(rice), -1], [foodKey(rice), null], [null, 0]] as const)
      expect(await checkAs(sam.userId, line as string, [{ amount: 300, unit: 'g' }], version))
        .toEqual({ status: 'parametre_invalide' })
    for (const line of ['Riz', `food:${rice.toUpperCase()}`, `label:${'x'.repeat(81)}`])
      expect(await checkAs(sam.userId, line, [{ amount: 300, unit: 'g' }], 0)).toEqual({ status: 'ligne_changee' })
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 100_000, unit: 'g' }], 0))
      .toMatchObject({ status: 'ok' })
  }))

  it('un autre foyer ne coche pas la ligne de Sam ; sans foyer, rien', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu([{ food: rice, qty: 300, unit: 'g' }])
    expect(await checkAs(neighbour.userId, foodKey(rice), [{ amount: 300, unit: 'g' }], 0))
      .toEqual({ status: 'ligne_changee' })
    expect(await checkAs(stranger, foodKey(rice), [{ amount: 300, unit: 'g' }], 0))
      .toEqual({ status: 'aucun_foyer' })
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'to_buy', version: 0 })
    const { rows } = await owner.query('select count(*)::int as n from public.stock_item where food_id = $1', [rice])
    expect(rows[0].n).toBe(0)
  }))

  it('n’est exécutable que par `authenticated`', async () => {
    const { rows } = await owner.query(
      `select r.rolname from pg_roles r
        where has_function_privilege(r.oid, 'public.cuisiner_coche(text, jsonb, integer)', 'execute')
          and r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')`)
    expect(rows.map(row => row.rolname)).toEqual(['authenticated'])
  })
})

describe('une coche rejouée (0771)', () => {
  const RICE_300 = [{ amount: 300, unit: 'g' }]

  it('la ligne déjà prise de cette quantité : déjà fait, à sa version, quelle que soit celle lue', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu([{ food: rice, qty: 300, unit: 'g' }])
    expect(await replayAs(sam.userId, foodKey(rice), RICE_300, 0)).toBeNull()
    await checkAs(sam.userId, foodKey(rice), RICE_300, 0)
    expect(await replayAs(lea, foodKey(rice), RICE_300, 0)).toEqual({ status: 'already_done', version: 1 })
    expect(await replayAs(lea, foodKey(rice), '[{"amount": 300.0, "unit": "g"}]', 1))
      .toEqual({ status: 'already_done', version: 1 })
    expect(await stockOf(foodKey(rice))).toHaveLength(1)
  }))

  it('tout le reste revient à la coche : une autre quantité, une ligne jamais vue, un autre foyer, sans foyer',
    rolledBack(async () => {
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      await menu([{ food: rice, qty: 300, unit: 'g' }])
      await checkAs(sam.userId, foodKey(rice), RICE_300, 0)
      expect(await replayAs(sam.userId, foodKey(rice), [{ amount: 400, unit: 'g' }], 1)).toBeNull()
      expect(await replayAs(sam.userId, foodKey(rice), [{ amount: 0, unit: 'g' }], 1)).toBeNull()
      expect(await replayAs(neighbour.userId, foodKey(rice), RICE_300, 1)).toBeNull()
      expect(await replayAs(stranger, foodKey(rice), RICE_300, 1)).toBeNull()
      expect(await replayAs(sam.userId, 'label:jamais-vue', [], 0)).toBeNull()
    }))

  it('une ligne prise en partie se complète à sa version ; à une version périmée, elle est déjà faite',
    rolledBack(async () => {
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      await menu([{ food: rice, qty: 300, unit: 'g' }])
      await checkAs(lea, foodKey(rice), RICE_300, 0)
      await menu([{ food: rice, qty: 300, unit: 'g' }], 'shopping')
      expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'partly', version: 1 })
      expect(await replayAs(sam.userId, foodKey(rice), RICE_300, 1)).toBeNull()
      expect(await replayAs(sam.userId, foodKey(rice), RICE_300, 0)).toEqual({ status: 'already_done', version: 1 })
    }))

  it('n’est exécutable que par `authenticated`', async () => {
    const { rows } = await owner.query(
      `select r.rolname from pg_roles r
        where has_function_privilege(r.oid, 'public.cuisiner_coche_rejouee(text, jsonb, integer)', 'execute')
          and r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')`)
    expect(rows.map(row => row.rolname)).toEqual(['authenticated'])
  })
})

describe('compléter une ligne prise en partie (0381)', () => {
  /** Léa a pris 300 g de riz pour une session ; une autre, en courses, en demande ensuite davantage. */
  async function partly(more: { qty: number; unit?: string }[], food?: string) {
    const rice = food ?? await addFood(owner, 'Riz', null, CEREALS)
    await menu([{ food: rice, qty: 300, unit: 'g' }])
    await checkAs(lea, foodKey(rice), [{ amount: 300, unit: 'g' }], 0)
    const { session } = await menu(more.map(need => ({ food: rice, ...need })), 'shopping')
    return { rice, session }
  }

  it('ce qui manque s’ajoute à la prise : la ligne est cochée, seul le reste entre au placard', rolledBack(async () => {
    const { rice, session } = await partly([{ qty: 200, unit: 'g' }])
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'partly', to_buy: { g: 200 }, version: 1 })
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 200, unit: 'g' }], 1))
      .toEqual({ status: 'ok', version: 2, ready: [session] })
    expect(await lineOf(foodKey(rice))).toEqual({ state: 'checked', to_buy: {},
      taken: [{ amount: 500, unit: 'g' }], checked_by: sam.userId, version: 2 })
    expect((await stockOf(foodKey(rice))).map(({ quantity }) => quantity).sort()).toEqual([200, 300])
    expect(await sessionState(session)).toBe('ready')
  }))

  it('le reste vaut ce qui était déjà pris : il s’ajoute quand même', rolledBack(async () => {
    const { rice } = await partly([{ qty: 300, unit: 'g' }])
    expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 300, unit: 'g' }], 1))
      .toMatchObject({ status: 'ok', version: 2 })
    expect((await lineOf(foodKey(rice))).taken).toEqual([{ amount: 600, unit: 'g' }])
    expect((await stockOf(foodKey(rice))).map(({ quantity }) => quantity)).toEqual([300, 300])
  }))

  it('un reste d’une autre unité se range à côté de la prise', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette', 'légumes')
    await partly([{ qty: 2 }], zucchini)
    expect(await lineOf(foodKey(zucchini))).toMatchObject({ state: 'partly', to_buy: { piece: 2 } })
    expect(await checkAs(sam.userId, foodKey(zucchini), [{ amount: 2, unit: 'piece' }], 1))
      .toMatchObject({ status: 'ok' })
    expect((await lineOf(foodKey(zucchini))).taken).toEqual([{ amount: 300, unit: 'g' }, { amount: 2, unit: 'piece' }])
    expect((await stockOf(foodKey(zucchini))).map(({ quantity, unit }) => ({ quantity, unit })))
      .toEqual([{ quantity: 300, unit: 'g' }, { quantity: 2, unit: 'u' }])
  }))

  it('une version périmée, ou le même complément rejoué : la ligne a changé, rien de plus au placard',
    rolledBack(async () => {
      const { rice } = await partly([{ qty: 200, unit: 'g' }])
      expect(await checkAs(sam.userId, foodKey(rice), [{ amount: 200, unit: 'g' }], 0))
        .toEqual({ status: 'ligne_changee' })
      await checkAs(sam.userId, foodKey(rice), [{ amount: 200, unit: 'g' }], 1)
      expect(await checkAs(lea, foodKey(rice), [{ amount: 200, unit: 'g' }], 1)).toEqual({ status: 'ligne_changee' })
      expect((await lineOf(foodKey(rice))).taken).toEqual([{ amount: 500, unit: 'g' }])
      expect(await stockOf(foodKey(rice))).toHaveLength(2)
    }))

  it('décochée, la ligne rend tout ce qu’elle avait mis au placard', rolledBack(async () => {
    const { rice } = await partly([{ qty: 200, unit: 'g' }])
    await checkAs(sam.userId, foodKey(rice), [{ amount: 200, unit: 'g' }], 1)
    await owner.query(`select set_config('request.jwt.claims', $1, true)`,
      [JSON.stringify({ sub: sam.userId, role: 'authenticated' })])
    await owner.query('set local role authenticated')
    const { rows } = await owner.query(`select public.cuisiner_decoche($1, 2) as result`, [foodKey(rice)])
    await owner.query('reset role')
    expect(rows[0].result).toMatchObject({ status: 'ok' })
    expect(await stockOf(foodKey(rice))).toEqual([])
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'to_buy', to_buy: { g: 500 }, taken: null })
  }))
})

describe('cocher une ligne sans quantité (0381)', () => {
  /** Une ligne ajoutée à la main sans quantité dite. */
  async function withoutQuantity(name: string) {
    const key = `label:${name.toLowerCase()}`
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, label, aisle, detached)
       values ($1, $2, $3, 'other', true)`, [sam.householdId, key, name])
    return key
  }

  it('elle se coche sans quantité, et rien n’entre au placard : on ne sait pas combien', rolledBack(async () => {
    const batteries = await withoutQuantity('Piles')
    expect(await lineOf(batteries)).toMatchObject({ state: 'to_buy', to_buy: {}, version: 1 })
    expect(await checkAs(sam.userId, batteries, [], 1)).toEqual({ status: 'ok', version: 2, ready: [] })
    expect(await lineOf(batteries)).toEqual({ state: 'checked', to_buy: {}, taken: [], checked_by: sam.userId,
      version: 2 })
    expect(await stockOf(batteries)).toEqual([])
    expect(await checkAs(lea, batteries, [], 1)).toEqual({ status: 'already_done', version: 2 })
  }))

  it('une quantité dite se coche toujours, et entre au placard', rolledBack(async () => {
    const batteries = await withoutQuantity('Piles')
    expect(await checkAs(sam.userId, batteries, [{ amount: 4, unit: 'piece' }], 1)).toMatchObject({ status: 'ok' })
    expect(await stockOf(batteries)).toHaveLength(1)
  }))

  it('sans quantité sur une ligne qui en demande une : la ligne a changé, rien n’est écrit', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu([{ food: rice, qty: 300, unit: 'g' }])
    expect(await checkAs(sam.userId, foodKey(rice), [], 0)).toEqual({ status: 'ligne_changee' })
    expect(await lineOf(foodKey(rice))).toMatchObject({ state: 'to_buy', taken: null, version: 0 })
  }))
})

describe('deux téléphones (critère 9)', () => {
  /** Un foyer à lui, validé pour que deux connexions le voient : Sam, Léa, une session qui demande 100 g de chaque. */
  async function household(name: string, size: number) {
    const actor = await makeActor(name)
    const partner = (await makeOrphan()).userId
    await owner.query(`insert into public.user_profile (id, household_id, display_name) values ($1, $2, 'Léa')`,
      [partner, actor.householdId])
    const foods: string[] = []
    for (let n = 0; n < size; n++) foods.push(await addFood(owner, `Article ${n}`, null, CEREALS))
    const recipe = await addRecipe(owner, actor.householdId, foods.map(food => ({ food, qty: 100, unit: 'g' })))
    await addSession(owner, actor.householdId, 'shopping', [{ recipe, servings: 4 }])
    return { actor, partner, foods }
  }

  async function phone() {
    const client = await connexion()
    opened.push(client)
    return client
  }

  /** Un geste du client : sa transaction, un appel. */
  async function check(client: pg.Client, person: string, food: string, grams: number, commit = true, version = 0) {
    await commeLui(client, person)
    const { rows } = await client.query('select public.cuisiner_coche($1, $2, $3) as result',
      [foodKey(food), JSON.stringify([{ amount: grams, unit: 'g' }]), version])
    if (commit) await client.query('commit')
    return rows[0].result as Result
  }

  async function forget({ actor, partner }: { actor: Actor; partner: string }) {
    for (const user of [actor.userId, partner]) await admin().auth.admin.deleteUser(user)
    await admin().from('household').delete().eq('id', actor.householdId)
  }

  it('deux téléphones cochent la même ligne : une coche, une seule entrée au placard', async () => {
    const home = await household('sam-deux-telephones-0374', 1)
    try {
      const [samPhone, leaPhone] = [await phone(), await phone()]
      expect(await check(samPhone, home.actor.userId, home.foods[0], 100, false)).toMatchObject({ status: 'ok' })
      const second = suivie(check(leaPhone, home.partner, home.foods[0], 100))
      await attends(500)
      expect(second.fini, 'Léa n’a pas attendu la coche de Sam').toBe(false)
      await samPhone.query('commit')
      expect(await second.p).toEqual({ status: 'already_done', version: 1 })
      const { rows } = await owner.query('select count(*)::int as n from public.stock_item where household_id = $1',
        [home.actor.householdId])
      expect(rows[0].n).toBe(1)
    } finally {
      await forget(home)
    }
  })

  it('une coche rejouée ne fait pas la queue : elle répond pendant qu’un autre geste tient le foyer', async () => {
    const home = await household('sam-coche-rejouee-0771', 2)
    const [samPhone, leaPhone, holder] = [await phone(), await phone(), await phone()]
    try {
      expect(await check(samPhone, home.actor.userId, home.foods[0], 100)).toMatchObject({ status: 'ok' })
      expect(await check(holder, home.partner, home.foods[1], 100, false)).toMatchObject({ status: 'ok' })
      await commeLui(leaPhone, home.partner)
      const replayed = suivie(leaPhone.query('select public.cuisiner_coche_rejouee($1, $2, 0) as result',
        [foodKey(home.foods[0]), JSON.stringify([{ amount: 100, unit: 'g' }])]))
      await attends(500)
      expect(replayed.fini, 'la coche rejouée a attendu le geste en cours').toBe(true)
      expect((await replayed.p).rows[0].result).toEqual({ status: 'already_done', version: 1 })
    } finally {
      await holder.query('rollback')
      await leaPhone.query('rollback')
      await forget(home)
    }
  })

  it('la ligne se verrouille avant son placard : qui tient la ligne puis le placard ne s’interbloque pas', async () => {
    const home = await household('sam-ordre-0374', 1)
    const key = foodKey(home.foods[0])
    try {
      await owner.query(
        `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at)
         values ($1, $2, $3, 'Article 0', '[{"amount": 30, "unit": "g"}]', $4, now() - interval '3 days')`,
        [home.actor.householdId, key, home.foods[0], home.partner])
      await owner.query(
        `insert into public.stock_item (household_id, label, food_id, quantity, unit, location, source, shopping_line_id)
         values ($1, 'Article 0', $2, 30, 'g', 'placard', 'courses', $3)`, [home.actor.householdId, home.foods[0], key])
      const [holder, samPhone] = [await phone(), await phone()]
      await holder.query('begin')
      await holder.query('select 1 from public.shopping_line where household_id = $1 for update',
        [home.actor.householdId])
      const checking = suivie(check(samPhone, home.actor.userId, home.foods[0], 70, true, 1))
      await attends(500)
      expect(checking.fini, 'le cochage n’a pas attendu la ligne').toBe(false)
      await holder.query('select 1 from public.stock_item where shopping_line_id = $1 for update', [key])
      await holder.query('commit')
      expect(await checking.p).toMatchObject({ status: 'ok', version: 2 })
    } finally {
      await forget(home)
    }
  })

  it('mille tirages de cochages croisés sur 20 lignes : jamais d’interblocage, le placard fait les prises', async () => {
    const home = await household('sam-tirages-0374', 20)
    try {
      const [samPhone, leaPhone] = [await phone(), await phone()]
      let seed = 374
      const draw = (size: number) => (seed = (seed * 1_103_515_245 + 12_345) % 2_147_483_648) % size
      for (let round = 0; round < 1000; round++) {
        const [a, b] = [home.foods[draw(20)], home.foods[draw(20)]]
        const [samGrams, leaGrams] = [10 + draw(2), 10 + draw(2)]
        await Promise.all([
          (async () => { await check(samPhone, home.actor.userId, a, samGrams)
            await check(samPhone, home.actor.userId, b, samGrams) })(),
          (async () => { await check(leaPhone, home.partner, b, leaGrams)
            await check(leaPhone, home.partner, a, leaGrams) })(),
        ])
        if (round % 10 === 9) {
          const { rows } = await owner.query(
            `select l.line_key, (select sum((q ->> 'amount')::numeric) from jsonb_array_elements(l.taken) q)::float
                    as taken,
                    (select sum(i.quantity) from public.stock_item i
                      where i.household_id = l.household_id and i.shopping_line_id = l.line_key)::float as stocked
               from public.shopping_line l where l.household_id = $1`, [home.actor.householdId])
          for (const { line_key, taken, stocked } of rows) expect(stocked, line_key).toBe(taken)
          await owner.query('delete from public.stock_item where household_id = $1', [home.actor.householdId])
          await owner.query('delete from public.shopping_line where household_id = $1', [home.actor.householdId])
        }
      }
    } finally {
      await forget(home)
    }
  }, 600_000)
})
