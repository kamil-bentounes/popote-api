/**
 * Ce que la migration 0375 doit tenir : `public.cuisiner_decoche`, décocher une ligne de la liste (spec § 9.2,
 * critère 46). Décocher défait ce que la coche a écrit, sans jamais retirer du placard plus qu'il n'en contient.
 * Les cas ordinaires jouent dans une transaction annulée ; ceux de deux téléphones, sur un foyer à eux, validés.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession } from './helpers/courses'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

type Quantity = { amount: number; unit: string }
type Result = { status: string; version?: number; removed?: Quantity[]; kept?: Quantity[] }

const NOW = new Date('2026-11-20T12:00:00Z')
const hoursAgo = (hours: number) => new Date(NOW.getTime() - hours * 3_600_000)
const CEREALS = 'produits céréaliers'
const RICE_300 = [{ amount: 300, unit: 'g' }]

let sam: Actor
let neighbour: Actor
let lea: string
let stranger: string
let owner: pg.Client
const opened: pg.Client[] = []

const foodKey = (food: string) => `food:${food}`

/** Appelle `fn` comme le client : rôle `authenticated`, `auth.uid()` = cette personne, dans la transaction en cours. */
async function as(person: string, sql: string, params: unknown[]): Promise<Result> {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: person, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query(`select ${sql} as result`, params)
    return rows[0].result
  } finally {
    await owner.query('reset role')
  }
}

const checkAs = (person: string, line: string, taken: Quantity[], version: number) =>
  as(person, 'public.cuisiner_coche($1, $2, $3)', [line, JSON.stringify(taken), version])

const uncheckAs = (person: string, line: string | null, version: number | null) =>
  as(person, 'public.cuisiner_decoche($1, $2)', [line, version])

async function lineOf(key: string) {
  const { rows } = await owner.query(
    `select l.state, l.to_buy, l.taken, l.checked_by, l.version
       from private.cuisiner_liste($1) l where l.line_key = $2`, [sam.householdId, key])
  return rows[0]
}

/** Le placard de cet aliment (ou de ce libellé), du plus ancien au plus récent. */
async function stockOf(food: string | null, label?: string) {
  const { rows } = await owner.query(
    `select quantity::float as quantity, unit, shopping_line_id from public.stock_item
      where household_id = $1 and (food_id = $2 or (food_id is null and label = $3)) order by created_at, id`,
    [sam.householdId, food, label ?? null])
  return rows
}

async function stock(food: string | null, label: string, quantity: number | null, unit: string,
  line: string | null, createdAt: Date) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location, source, shopping_line_id,
                                    created_at)
     values ($1, $2, $3, $4, $5, 'placard', 'manuel', $6, $7)`,
    [sam.householdId, label, food, quantity, unit, line, createdAt])
}

/** Ce que le placard en a mangé depuis la coche (une recette cuisinée). */
async function eat(line: string, quantity: number, unit = 'g') {
  const { rowCount } = await owner.query(
    `update public.stock_item set quantity = $3 where household_id = $1 and shopping_line_id = $2 and unit = $4`,
    [sam.householdId, line, quantity, unit])
  expect(rowCount).toBe(1)
}

async function sessionState(session: string) {
  const { rows } = await owner.query('select state from public.cook_session where id = $1', [session])
  return rows[0].state as string
}

/** Une session de Sam, dans cet état, d'une recette de 4 parts qui demande ces quantités (sans unité : pièces). */
async function menu(ingredients: { food: string; qty: number; unit?: string }[], state: 'menu' | 'shopping' = 'menu') {
  const recipe = await addRecipe(owner, sam.householdId, ingredients)
  const session = await addSession(owner, sam.householdId, state, [{ recipe, servings: 4 }], hoursAgo(1))
  return { recipe, session }
}

/** Du riz à 300 g sur la liste, coché par Sam : la ligne en version 1, 300 g au placard. */
async function checkedRice() {
  const rice = await addFood(owner, 'Riz', null, CEREALS)
  const { recipe, session } = await menu([{ food: rice, qty: 300, unit: 'g' }], 'shopping')
  expect(await checkAs(sam.userId, foodKey(rice), RICE_300, 0)).toMatchObject({ status: 'ok', version: 1 })
  return { rice, key: foodKey(rice), recipe, session }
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
  sam = await makeActor('sam-decocher-0375')
  neighbour = await makeActor('voisin-decocher-0375')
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

describe('décocher une ligne (§ 9.2)', () => {
  it('décocher défait la coche : la ligne est à acheter, l’article sort du placard', rolledBack(async () => {
    const { rice, key } = await checkedRice()
    expect(await uncheckAs(sam.userId, key, 1))
      .toEqual({ status: 'ok', version: 2, removed: RICE_300, kept: [] })
    expect(await lineOf(key)).toEqual({ state: 'to_buy', to_buy: { g: 300 }, taken: null, checked_by: null,
      version: 2 })
    expect(await stockOf(rice)).toEqual([])
  }))

  it('décocher pose un état : rejouer, ou décocher une ligne jamais cochée, ne fait rien', rolledBack(async () => {
    const { rice, key } = await checkedRice()
    await uncheckAs(sam.userId, key, 1)
    expect(await uncheckAs(sam.userId, key, 1)).toEqual({ status: 'already_done', version: 2 })
    expect(await lineOf(key)).toMatchObject({ version: 2 })
    const onion = await addFood(owner, 'Oignon', 'légumes')
    await menu([{ food: onion, qty: 2 }])
    expect(await uncheckAs(sam.userId, foodKey(onion), 0)).toEqual({ status: 'already_done', version: 0 })
    const { rows } = await owner.query('select count(*)::int as n from public.shopping_line where line_key = $1',
      [foodKey(onion)])
    expect(rows[0].n).toBe(0)
    expect(await stockOf(rice)).toEqual([])
  }))

  it('une version périmée, ou une ligne qui n’est plus sur la liste : la ligne a changé', rolledBack(async () => {
    const { rice, key } = await checkedRice()
    expect(await uncheckAs(sam.userId, key, 0)).toEqual({ status: 'ligne_changee' })
    expect(await uncheckAs(sam.userId, key, 2)).toEqual({ status: 'ligne_changee' })
    expect(await uncheckAs(sam.userId, 'label:jamais-vue', 0)).toEqual({ status: 'ligne_changee' })
    expect(await uncheckAs(sam.userId, `food:${rice.toUpperCase()}`, 1)).toEqual({ status: 'ligne_changee' })
    expect(await lineOf(key)).toMatchObject({ state: 'checked', version: 1 })
    expect(await stockOf(rice)).toEqual([{ quantity: 300, unit: 'g', shopping_line_id: key }])
  }))

  it('Léa décoche la ligne de Sam : permis, et la ligne garde qui l’a décochée', rolledBack(async () => {
    const { key } = await checkedRice()
    expect(await uncheckAs(lea, key, 1)).toMatchObject({ status: 'ok', version: 2 })
    const { rows } = await owner.query(
      'select taken, checked_by, checked_at from public.shopping_line where household_id = $1 and line_key = $2',
      [sam.householdId, key])
    expect(rows).toEqual([{ taken: null, checked_by: lea, checked_at: null }])
  }))

  it('critère 46 : décocher après le débit du placard ne le fait pas passer sous zéro', rolledBack(async () => {
    const { rice, key } = await checkedRice()
    await eat(key, 100)
    expect(await uncheckAs(sam.userId, key, 1))
      .toEqual({ status: 'ok', version: 2, removed: [{ amount: 100, unit: 'g' }], kept: [{ amount: 200, unit: 'g' }] })
    expect(await stockOf(rice)).toEqual([])
    const { rows } = await owner.query('select count(*)::int as n from public.stock_item where quantity <= 0')
    expect(rows[0].n).toBe(0)
  }))

  it('l’entrée de la ligne d’abord, puis les autres du même aliment, des plus récentes aux plus anciennes',
    rolledBack(async () => {
      const { rice, key } = await checkedRice()
      await eat(key, 50)
      await owner.query('update public.stock_item set created_at = $2 where shopping_line_id = $1', [key, hoursAgo(96)])
      await stock(rice, 'Riz', 500, 'g', null, hoursAgo(72))
      await stock(rice, 'Riz', 200, 'g', null, hoursAgo(24))
      expect(await uncheckAs(sam.userId, key, 1))
        .toEqual({ status: 'ok', version: 2, removed: RICE_300, kept: [] })
      expect(await stockOf(rice)).toEqual([{ quantity: 450, unit: 'g', shopping_line_id: null }])
    }))

  it('le placard comparable : même aliment, même mesure, une quantité connue', rolledBack(async () => {
    const { rice, key } = await checkedRice()
    await eat(key, 20)
    await stock(rice, 'Riz', 1, 'kg', null, hoursAgo(48))
    await stock(rice, 'Riz', 2, 'u', null, hoursAgo(2))
    await stock(rice, 'Riz', null, 'g', null, hoursAgo(3))
    await stock(rice, 'Riz', 1, 'pot', null, hoursAgo(4))
    const pasta = await addFood(owner, 'Pâtes', null, CEREALS)
    await stock(pasta, 'Pâtes', 500, 'g', null, hoursAgo(1))
    expect(await uncheckAs(sam.userId, key, 1))
      .toEqual({ status: 'ok', version: 2, removed: RICE_300, kept: [] })
    expect(await stockOf(rice)).toEqual([
      { quantity: 0.72, unit: 'kg', shopping_line_id: null },
      { quantity: 1, unit: 'pot', shopping_line_id: null },
      { quantity: null, unit: 'g', shopping_line_id: null },
      { quantity: 2, unit: 'u', shopping_line_id: null },
    ])
    expect(await stockOf(pasta)).toEqual([{ quantity: 500, unit: 'g', shopping_line_id: null }])
  }))

  it('deux quantités prises : chacune rend ce que le placard en a encore', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette', 'légumes')
    await menu([{ food: zucchini, qty: 300, unit: 'g' }, { food: zucchini, qty: 2 }])
    const key = foodKey(zucchini)
    await checkAs(sam.userId, key, [{ amount: 300, unit: 'g' }, { amount: 2, unit: 'piece' }], 0)
    await eat(key, 1, 'u')
    expect(await uncheckAs(sam.userId, key, 1)).toEqual({ status: 'ok', version: 2,
      removed: [{ amount: 300, unit: 'g' }, { amount: 1, unit: 'piece' }], kept: [{ amount: 1, unit: 'piece' }] })
    expect(await stockOf(zucchini)).toEqual([])
  }))

  it('ce qui reste de l’entrée de la ligne n’est plus la sienne', rolledBack(async () => {
    const { rice, key } = await checkedRice()
    await eat(key, 400)
    expect(await uncheckAs(sam.userId, key, 1)).toMatchObject({ status: 'ok', removed: RICE_300, kept: [] })
    expect(await stockOf(rice)).toEqual([{ quantity: 100, unit: 'g', shopping_line_id: null }])
  }))

  it('une ligne sans aliment ne rend que son entrée ; l’entretien n’a rien au placard', rolledBack(async () => {
    const candles = await detached('Bougies', 'other')
    const paper = await detached('Essuie-tout', 'cleaning')
    await stock(null, 'Bougies', 3, 'u', null, hoursAgo(1))
    for (const key of [candles, paper])
      expect(await checkAs(sam.userId, key, [{ amount: 1, unit: 'piece' }], 1)).toMatchObject({ status: 'ok' })
    await owner.query('delete from public.stock_item where shopping_line_id = $1', [candles])
    expect(await uncheckAs(sam.userId, candles, 2))
      .toEqual({ status: 'ok', version: 3, removed: [], kept: [{ amount: 1, unit: 'piece' }] })
    expect(await stockOf(null, 'Bougies')).toEqual([{ quantity: 3, unit: 'u', shopping_line_id: null }])
    expect(await uncheckAs(sam.userId, paper, 2)).toEqual({ status: 'ok', version: 3, removed: [], kept: [] })
    expect(await lineOf(paper)).toMatchObject({ state: 'to_buy', taken: null })
  }))

  it('une session prête redevient `shopping` quand on décoche ce qu’elle demande', rolledBack(async () => {
    const { key, session } = await checkedRice()
    expect(await sessionState(session)).toBe('ready')
    await uncheckAs(sam.userId, key, 1)
    expect(await sessionState(session)).toBe('shopping')
  }))

  it('critère 46 : la coche restée valable sans la recette se décoche, et quitte la liste', rolledBack(async () => {
    const { rice, key, recipe, session } = await checkedRice()
    await owner.query(
      'update public.cook_session_recipe set dropped_at = now() where session_id = $1 and recipe_id = $2',
      [session, recipe])
    expect(await lineOf(key)).toMatchObject({ state: 'checked', version: 1 })
    expect(await uncheckAs(lea, key, 1)).toEqual({ status: 'ok', version: 2, removed: RICE_300, kept: [] })
    expect(await lineOf(key)).toBeUndefined()
    expect(await stockOf(rice)).toEqual([])
  }))

  it('une ligne et une version nulles, ou une version négative, sont refusées', rolledBack(async () => {
    const { key } = await checkedRice()
    for (const [line, version] of [[key, -1], [key, null], [null, 1]] as const)
      expect(await uncheckAs(sam.userId, line, version)).toEqual({ status: 'parametre_invalide' })
    expect(await lineOf(key)).toMatchObject({ state: 'checked', version: 1 })
  }))

  it('un autre foyer ne décoche pas la ligne de Sam ; sans foyer, rien', rolledBack(async () => {
    const { rice, key } = await checkedRice()
    expect(await uncheckAs(neighbour.userId, key, 1)).toEqual({ status: 'ligne_changee' })
    expect(await uncheckAs(stranger, key, 1)).toEqual({ status: 'aucun_foyer' })
    expect(await lineOf(key)).toMatchObject({ state: 'checked', version: 1 })
    expect(await stockOf(rice)).toHaveLength(1)
  }))

  it('n’est exécutable que par `authenticated`', async () => {
    const { rows } = await owner.query(
      `select r.rolname from pg_roles r
        where has_function_privilege(r.oid, 'public.cuisiner_decoche(text, integer)', 'execute')
          and r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')`)
    expect(rows.map(row => row.rolname)).toEqual(['authenticated'])
  })
})

describe('deux téléphones', () => {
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

  /** Un geste du client, à la version que la ligne a maintenant : sa transaction, un appel. */
  async function gesture(client: pg.Client, person: string, household: string, food: string,
    grams: number | null, commit = true) {
    const { rows: [line] } = await owner.query(
      'select version from public.shopping_line where household_id = $1 and line_key = $2', [household, foodKey(food)])
    await commeLui(client, person)
    const { rows } = grams === null
      ? await client.query('select public.cuisiner_decoche($1, $2) as result', [foodKey(food), line?.version ?? 0])
      : await client.query('select public.cuisiner_coche($1, $2, $3) as result',
        [foodKey(food), JSON.stringify([{ amount: grams, unit: 'g' }]), line?.version ?? 0])
    if (commit) await client.query('commit')
    return rows[0].result as Result
  }

  async function forget({ actor, partner }: { actor: Actor; partner: string }) {
    for (const user of [actor.userId, partner]) await admin().auth.admin.deleteUser(user)
    await admin().from('household').delete().eq('id', actor.householdId)
  }

  it('deux téléphones décochent la même ligne : le placard ne la rend qu’une fois', async () => {
    const home = await household('sam-deux-decoches-0375', 1)
    const [food] = home.foods
    try {
      const [samPhone, leaPhone] = [await phone(), await phone()]
      expect(await gesture(samPhone, home.actor.userId, home.actor.householdId, food, 100))
        .toMatchObject({ status: 'ok' })
      await owner.query(
        `insert into public.stock_item (household_id, label, food_id, quantity, unit, location, source)
         values ($1, 'Article 0', $2, 100, 'g', 'placard', 'manuel')`, [home.actor.householdId, food])
      expect(await gesture(samPhone, home.actor.userId, home.actor.householdId, food, null, false))
        .toMatchObject({ status: 'ok', removed: [{ amount: 100, unit: 'g' }] })
      const second = suivie(gesture(leaPhone, home.partner, home.actor.householdId, food, null))
      await attends(500)
      expect(second.fini, 'Léa n’a pas attendu le décochage de Sam').toBe(false)
      await samPhone.query('commit')
      expect(await second.p).toEqual({ status: 'already_done', version: 2 })
      const { rows } = await owner.query(
        'select quantity::float as quantity from public.stock_item where household_id = $1', [home.actor.householdId])
      expect(rows).toEqual([{ quantity: 100 }])
    } finally {
      await forget(home)
    }
  })

  it('la ligne se verrouille avant son placard : qui tient la ligne puis le placard ne s’interbloque pas', async () => {
    const home = await household('sam-ordre-decoche-0375', 1)
    const [food] = home.foods
    try {
      const [holder, samPhone] = [await phone(), await phone()]
      await gesture(samPhone, home.actor.userId, home.actor.householdId, food, 100)
      await holder.query('begin')
      await holder.query('select 1 from public.shopping_line where household_id = $1 for update',
        [home.actor.householdId])
      const unchecking = suivie(gesture(samPhone, home.actor.userId, home.actor.householdId, food, null))
      await attends(500)
      expect(unchecking.fini, 'le décochage n’a pas attendu la ligne').toBe(false)
      await holder.query('select 1 from public.stock_item where household_id = $1 for update',
        [home.actor.householdId])
      await holder.query('commit')
      expect(await unchecking.p).toMatchObject({ status: 'ok', version: 2 })
    } finally {
      await forget(home)
    }
  })

  it('les sessions se verrouillent avant la ligne : qui tient les sessions puis la ligne ne s’interbloque pas',
    async () => {
      const home = await household('sam-sessions-decoche-0375', 1)
      const [food] = home.foods
      try {
        const [holder, samPhone] = [await phone(), await phone()]
        await gesture(samPhone, home.actor.userId, home.actor.householdId, food, 100)
        await holder.query('begin')
        await holder.query('select 1 from public.cook_session where household_id = $1 for update',
          [home.actor.householdId])
        const unchecking = suivie(gesture(samPhone, home.actor.userId, home.actor.householdId, food, null))
        await attends(500)
        expect(unchecking.fini, 'le décochage n’a pas attendu les sessions').toBe(false)
        await holder.query('select 1 from public.shopping_line where household_id = $1 for update',
          [home.actor.householdId])
        await holder.query('commit')
        expect(await unchecking.p).toMatchObject({ status: 'ok', version: 2 })
      } finally {
        await forget(home)
      }
    })

  it('trois cents tirages croisés de coches et de décoches : jamais d’interblocage, le placard suit les prises',
    async () => {
      const home = await household('sam-tirages-decoche-0375', 10)
      try {
        const [samPhone, leaPhone] = [await phone(), await phone()]
        let seed = 375
        const draw = (size: number) => (seed = (seed * 1_103_515_245 + 12_345) % 2_147_483_648) % size
        const grams = () => (draw(3) === 0 ? null : 10 + draw(2))
        for (let round = 0; round < 300; round++) {
          const [a, b] = [home.foods[draw(10)], home.foods[draw(10)]]
          const moves = [grams(), grams(), grams(), grams()]
          const outcomes = await Promise.all([
            (async () => [await gesture(samPhone, home.actor.userId, home.actor.householdId, a, moves[0]),
              await gesture(samPhone, home.actor.userId, home.actor.householdId, b, moves[1])])(),
            (async () => [await gesture(leaPhone, home.partner, home.actor.householdId, b, moves[2]),
              await gesture(leaPhone, home.partner, home.actor.householdId, a, moves[3])])(),
          ])
          for (const { status } of outcomes.flat()) expect(['ok', 'already_done', 'ligne_changee']).toContain(status)
          const { rows } = await owner.query(
            `select l.line_key,
                    coalesce((select sum((q ->> 'amount')::numeric) from jsonb_array_elements(l.taken) q), 0)::float
                      as taken,
                    coalesce((select sum(i.quantity) from public.stock_item i
                               where i.household_id = l.household_id and i.food_id = l.food_id), 0)::float as stocked
               from public.shopping_line l where l.household_id = $1`, [home.actor.householdId])
          for (const { line_key, taken, stocked } of rows) expect(stocked, `${round} ${line_key}`).toBe(taken)
        }
      } finally {
        await forget(home)
      }
    }, 600_000)
})
