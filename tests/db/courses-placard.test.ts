/**
 * Ce que la migration 0378 doit tenir : « Je n'en ai plus » sur une ligne de « Déjà chez toi » (spec § 9.2).
 * `public.cuisiner_sort_du_placard(p_line, p_version)` retire l'aliment du placard et lève les « Je les ai déjà »
 * des sessions qui le demandent : la ligne repasse à acheter, et une session prête redevient `shopping` (T17).
 * Les cas ordinaires jouent dans une transaction annulée ; ceux de deux connexions, sur un foyer à eux, validés.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession, type SessionState } from './helpers/courses'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

type Result = { status: string; version?: number }

let sam: Actor
let neighbour: Actor
let stranger: string
let owner: pg.Client
const opened: pg.Client[] = []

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

const outAs = (person: string, line: string | null, version: number | null) =>
  as(person, 'public.cuisiner_sort_du_placard($1, $2)', [line, version])

const out = (line: string, version = 0) => outAs(sam.userId, line, version)

const keyOf = (food: string) => `food:${food}`

async function lineOf(key: string, household = sam.householdId) {
  const { rows } = await owner.query(
    `select l.state, l.to_buy, l.at_home, l.version from private.cuisiner_liste($1) l where l.line_key = $2`,
    [household, key])
  return rows[0]
}

async function stock(food: string | null, quantity: number | null, unit: string | null,
  location = 'placard', household = sam.householdId) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'Article du banc', $2, $3, $4, $5)`, [household, food, quantity, unit, location])
}

async function pantry(household = sam.householdId) {
  const { rows } = await owner.query(
    `select food_id, quantity::float as quantity, unit from public.stock_item where household_id = $1
      order by food_id, quantity`, [household])
  return rows
}

async function overrides(session: string) {
  const { rows } = await owner.query(
    'select food_id, mode from public.cook_need_override where session_id = $1 order by food_id', [session])
  return rows
}

async function sessionState(session: string) {
  const { rows } = await owner.query('select state from public.cook_session where id = $1', [session])
  return rows[0].state as string
}

/** Une recette du foyer qui demande deux pièces de chaque aliment, au menu d'une session. */
async function needed(foods: string[], state: SessionState = 'shopping', household = sam.householdId) {
  const recipe = await addRecipe(owner, household, foods.map(food => ({ food, qty: 2 })))
  return addSession(owner, household, state, [{ recipe, servings: 4, title: 'Soupe' }])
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
  sam = await makeActor('sam-placard-0378')
  neighbour = await makeActor('voisin-placard-0378')
  stranger = (await makeOrphan()).userId
  owner = await connexion()
})

afterAll(async () => {
  for (const client of opened) await client.end().catch(() => {})
  const fail = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, neighbour.userId, stranger])
    fail(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  fail('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('« Je n’en ai plus » (§ 9.2)', () => {
  it('l’aliment quitte le placard, partout, et la ligne repasse à acheter', rolledBack(async () => {
    const [onion, leek] = [await addFood(owner, 'Oignon'), await addFood(owner, 'Poireau')]
    await needed([onion, leek])
    await stock(onion, 2, 'u')
    await stock(onion, 1, 'u', 'frigo')
    await stock(onion, null, 'un filet')
    await stock(leek, 2, 'u')
    await stock(onion, 5, 'u', 'placard', neighbour.householdId)
    expect(await lineOf(keyOf(onion))).toMatchObject({ state: 'at_home', version: 0 })

    expect(await out(keyOf(onion))).toEqual({ status: 'ok', version: 0 })

    expect(await lineOf(keyOf(onion))).toMatchObject({ state: 'to_buy', to_buy: { piece: 2 }, at_home: {} })
    expect(await pantry()).toEqual([{ food_id: leek, quantity: 2, unit: 'u' }])
    expect(await pantry(neighbour.householdId)).toEqual([{ food_id: onion, quantity: 5, unit: 'u' }])
  }))

  it('redit, il n’a plus rien à sortir : `already_done`, quelle que soit la version', rolledBack(async () => {
    const onion = await addFood(owner, 'Oignon')
    await needed([onion])
    await stock(onion, 2, 'u')
    await out(keyOf(onion))
    expect(await out(keyOf(onion), 7)).toEqual({ status: 'already_done', version: 0 })
  }))

  it('« Je les ai déjà » est levé pour cet aliment seul ; « On fait sans » reste', rolledBack(async () => {
    const [onion, leek, salt] = [await addFood(owner, 'Oignon'), await addFood(owner, 'Poireau'),
      await addFood(owner, 'Sel')]
    const session = await needed([onion, leek, salt])
    await owner.query(
      `insert into public.cook_need_override (session_id, food_id, mode)
       values ($1, $2, 'have'), ($1, $3, 'have'), ($1, $4, 'without')`, [session, onion, leek, salt])
    expect(await lineOf(keyOf(onion))).toMatchObject({ state: 'at_home' })

    expect(await out(keyOf(onion))).toEqual({ status: 'ok', version: 0 })

    expect(await lineOf(keyOf(onion))).toMatchObject({ state: 'to_buy', to_buy: { piece: 2 } })
    expect(await overrides(session)).toEqual(
      [{ food_id: leek, mode: 'have' }, { food_id: salt, mode: 'without' }]
        .sort((a, b) => a.food_id.localeCompare(b.food_id)))
  }))

  it('un aliment gardé (`kept`) pour une autre session est levé aussi : rien ne le couvre plus', rolledBack(async () => {
    const onion = await addFood(owner, 'Oignon')
    const [first, second] = [await needed([onion]), await needed([onion])]
    await owner.query(
      `insert into public.cook_need_override (session_id, food_id, mode) values ($1, $3, 'have'), ($2, $3, 'kept')`,
      [first, second, onion])
    expect(await lineOf(keyOf(onion))).toMatchObject({ state: 'at_home' })

    expect(await out(keyOf(onion))).toEqual({ status: 'ok', version: 0 })

    expect(await lineOf(keyOf(onion))).toMatchObject({ state: 'to_buy', to_buy: { piece: 4 } })
    expect([...await overrides(first), ...await overrides(second)]).toEqual([])
  }))

  it('une session prête redevient `shopping`', rolledBack(async () => {
    const onion = await addFood(owner, 'Oignon')
    await stock(onion, 2, 'u')
    const session = await needed([onion], 'ready')
    await out(keyOf(onion))
    expect(await sessionState(session)).toBe('shopping')
  }))

  it('une ligne qui n’est plus dans « Déjà chez toi » : `ligne_changee`, rien ne sort', rolledBack(async () => {
    const [partly, checked, stray] = [await addFood(owner, 'Oignon'), await addFood(owner, 'Poireau'),
      await addFood(owner, 'Ail')]
    await needed([partly, checked])
    await stock(partly, 1, 'u')
    await stock(stray, 1, 'u')
    await as(sam.userId, 'public.cuisiner_coche($1, $2, 0)', [keyOf(checked), JSON.stringify([{ amount: 2, unit: 'piece' }])])
    expect(await lineOf(keyOf(partly))).toMatchObject({ state: 'to_buy' })
    expect(await lineOf(keyOf(checked))).toMatchObject({ state: 'checked', version: 1 })

    expect(await out(keyOf(partly))).toEqual({ status: 'ligne_changee' })
    expect(await out(keyOf(checked), 1)).toEqual({ status: 'ligne_changee' })
    expect(await out(keyOf(stray))).toEqual({ status: 'ligne_changee' })
    expect(await pantry()).toHaveLength(3)
  }))

  it('une version périmée : `ligne_changee`, rien ne sort', rolledBack(async () => {
    const onion = await addFood(owner, 'Oignon')
    await needed([onion])
    await stock(onion, 2, 'u')
    await as(sam.userId, `public.cuisiner_change_le_rayon($1, 'produce', 0)`, [keyOf(onion)])
    expect(await out(keyOf(onion), 0)).toEqual({ status: 'ligne_changee' })
    expect(await pantry()).toHaveLength(1)
    expect(await out(keyOf(onion), 1)).toEqual({ status: 'ok', version: 1 })
  }))

  it('l’autre foyer ne voit pas ma ligne, et ne sort rien de mon placard', rolledBack(async () => {
    const onion = await addFood(owner, 'Oignon')
    await needed([onion])
    await stock(onion, 2, 'u')
    expect(await outAs(neighbour.userId, keyOf(onion), 0)).toEqual({ status: 'ligne_changee' })
    expect(await pantry()).toHaveLength(1)
  }))

  it('sans foyer, ou sans ligne ni version : refusé', rolledBack(async () => {
    expect(await outAs(stranger, 'label:piles', 0)).toEqual({ status: 'aucun_foyer' })
    expect(await outAs(sam.userId, null, 0)).toEqual({ status: 'parametre_invalide' })
    expect(await outAs(sam.userId, 'label:piles', null)).toEqual({ status: 'parametre_invalide' })
    expect(await outAs(sam.userId, 'label:piles', -1)).toEqual({ status: 'parametre_invalide' })
  }))

  it('seul `authenticated` l’exécute', async () => {
    const { rows } = await owner.query(
      `select r.rolname::text as role from pg_roles r
        where has_function_privilege(r.oid, 'public.cuisiner_sort_du_placard(text, int)', 'execute')
          and r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')`)
    expect(rows.map(row => row.role)).toEqual(['authenticated'])
  })
})

describe('deux connexions', () => {
  async function phone() {
    const client = await connexion()
    opened.push(client)
    return client
  }

  /** Un foyer à lui, validé pour que deux connexions le voient : un article au placard, qu'une session demande.
   * L'aliment validé porte un nom qu'aucune recette ne dit : il ne détourne pas le rattachement des ingrédients. */
  async function household(name: string) {
    const actor = await makeActor(name)
    const partner = (await makeOrphan()).userId
    await owner.query(`insert into public.user_profile (id, household_id, display_name) values ($1, $2, 'Léa')`,
      [partner, actor.householdId])
    const onion = await addFood(owner, 'Article du banc 0378')
    await needed([onion], 'shopping', actor.householdId)
    await stock(onion, 2, 'u', 'placard', actor.householdId)
    return { actor, partner, onion }
  }

  async function forget({ actor, partner, onion }: { actor: Actor; partner: string; onion: string }) {
    for (const user of [actor.userId, partner]) await admin().auth.admin.deleteUser(user)
    await admin().from('household').delete().eq('id', actor.householdId)
    await owner.query(
      'delete from public.recipe where id in (select recipe_id from public.recipe_ingredient where food_id = $1)', [onion])
    await owner.query('delete from public.food where id = $1', [onion])
  }

  async function gesture(client: pg.Client, person: string, onion: string, commit = true) {
    await commeLui(client, person)
    const { rows } = await client.query('select public.cuisiner_sort_du_placard($1, 0) as result', [keyOf(onion)])
    if (commit) await client.query('commit')
    return rows[0].result as Result
  }

  it('deux téléphones le disent ensemble : un seul sort l’oignon', async () => {
    const home = await household('sam-deux-placards-0378')
    try {
      const [samPhone, leaPhone] = [await phone(), await phone()]
      expect(await gesture(samPhone, home.actor.userId, home.onion, false)).toEqual({ status: 'ok', version: 0 })
      const second = suivie(gesture(leaPhone, home.partner, home.onion))
      await attends(500)
      expect(second.fini, 'Léa n’a pas attendu Sam').toBe(false)
      await samPhone.query('commit')
      expect(await second.p).toEqual({ status: 'already_done', version: 0 })
    } finally {
      await forget(home)
    }
  })

  it('les sessions, puis le placard : qui tient les sessions puis le placard ne s’interbloque pas', async () => {
    const home = await household('sam-ordre-placard-0378')
    try {
      const [holder, samPhone] = [await phone(), await phone()]
      await holder.query('begin')
      await holder.query('select 1 from public.cook_session where household_id = $1 for update',
        [home.actor.householdId])
      const emptying = suivie(gesture(samPhone, home.actor.userId, home.onion))
      await attends(500)
      expect(emptying.fini, 'le geste n’a pas attendu les sessions').toBe(false)
      await holder.query('select 1 from public.stock_item where household_id = $1 for update',
        [home.actor.householdId])
      await holder.query('commit')
      expect(await emptying.p).toEqual({ status: 'ok', version: 0 })
    } finally {
      await forget(home)
    }
  })
})
