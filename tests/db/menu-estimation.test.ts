/**
 * Ce que la migration 0408 doit tenir : `public.cuisiner_estime_un_menu`, l'estimation du menu proposé (« ≈ 62 € »,
 * spec § 6.2 et § 13). C'est ce que ce menu ajoute à la liste du foyer, aux derniers prix du foyer : le placard sert
 * d'abord les besoins des autres sessions, et rien ne s'affiche dès qu'un aliment à acheter n'a pas de prix. Chaque
 * cas joue dans une transaction annulée : le banc ne laisse rien sur la pile partagée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession, type Ingredient } from './helpers/courses'
import { connexion } from './helpers/pg'

type Line = { recipe: string; servings: number }

const NOW = new Date('2026-11-20T12:00:00Z')
const hoursAgo = (hours: number) => new Date(NOW.getTime() - hours * 3_600_000)

let sam: Actor
let neighbour: Actor
let stranger: string
let owner: pg.Client

async function price(food: string, unit: 'kg' | 'l' | 'u', euros: number, household = sam.householdId) {
  await owner.query(
    `insert into public.household_price (household_id, label, food_id, unit, avg_price_eur, last_price_eur,
                                         last_seen_at)
     values ($1, $2, $3, $4, $5, $5, $6)`,
    [household, `prix ${crypto.randomUUID()}`, food, unit, euros, hoursAgo(24)])
}

async function stock(food: string, quantity: number, unit: string, household = sam.householdId) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'au placard', $2, $3, $4, 'placard')`, [household, food, quantity, unit])
}

/** Une session de Sam au menu, d'une recette de 4 parts qui demande ces ingrédients. */
async function session(ingredients: Ingredient[], createdAt = hoursAgo(2)) {
  const recipe = await addRecipe(owner, sam.householdId, ingredients)
  return addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4 }], createdAt)
}

/** Le menu que `cuisiner_propose_un_menu` aurait gardé pour la session, sous son empreinte. */
async function propose(sessionId: string, lines: Line[], expiresAt = new Date(NOW.getTime() + 3_600_000)) {
  const hash = [...crypto.getRandomValues(new Uint8Array(32))].map(byte => byte.toString(16).padStart(2, '0'))
    .join('')
  await owner.query(
    `insert into public.cook_menu_proposal (session_id, hash, menu, inputs_epoch, created_at, expires_at)
     values ($1, $2, $3, 0, $4, $5)`,
    [sessionId, hash, JSON.stringify(lines.map(({ recipe, servings }) => ({ recipe_id: recipe, servings }))),
      hoursAgo(0), expiresAt])
  return hash
}

/** Estime comme le client : rôle `authenticated`, `auth.uid()` = cette personne. */
async function estimateAs(person: string, sessionId: string, hash: string) {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: person, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query('select public.cuisiner_estime_un_menu($1, $2) as result', [sessionId, hash])
    return rows[0].result
  } finally {
    await owner.query('reset role')
  }
}

async function estimate(sessionId: string, lines: Line[]): Promise<number | null> {
  const result = await estimateAs(sam.userId, sessionId, await propose(sessionId, lines))
  expect(result.status).toBe('ok')
  return result.estimate_cents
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
  sam = await makeActor('sam-estimation-0408')
  neighbour = await makeActor('voisin-estimation-0408')
  stranger = (await makeOrphan()).userId
  owner = await connexion()
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, neighbour.userId, stranger])
    check(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('l’estimation d’un menu proposé (§ 6.2, § 13)', () => {
  it('prend les recettes du menu proposé, à ses parts, à la place de celles de la session', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const milk = await addFood(owner, 'Lait')
    const flour = await addFood(owner, 'Farine')
    await price(rice, 'kg', 2.4)
    await price(milk, 'l', 1.1)
    const sessionId = await session([{ food: flour, qty: 500, unit: 'g' }])
    const proposed = await addRecipe(owner, sam.householdId,
      [{ food: rice, qty: 200, unit: 'g' }, { food: milk, qty: 50, unit: 'cl' }])
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 8 }])).toBe(96 + 110)
  }))

  it('le placard sert d’abord les autres sessions ; l’achat s’arrondit comme la liste', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await price(rice, 'kg', 2.4)
    await stock(rice, 480, 'g')
    await session([{ food: rice, qty: 300, unit: 'g' }], hoursAgo(5))
    const sessionId = await session([])
    const proposed = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 400, unit: 'g' }])
    // 300 + 400 demandés, 480 au placard : la liste passe de rien à 250 g (220 g arrondis à 50 g).
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 4 }])).toBe(60)
  }))

  it('« Je les ai » et « On fait sans » de la session ne s’achètent pas', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const milk = await addFood(owner, 'Lait')
    const egg = await addFood(owner, 'Œuf')
    await price(egg, 'u', 0.25)
    const sessionId = await session([])
    await owner.query(
      `insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, 'have'), ($1, $3, 'without')`,
      [sessionId, rice, milk])
    const proposed = await addRecipe(owner, sam.householdId,
      [{ food: rice, qty: 300, unit: 'g' }, { food: milk, qty: 50, unit: 'cl' }, { food: egg, qty: 6 }])
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 4 }])).toBe(150)
  }))

  it('une pièce de poids connu se compte en grammes, avec ce que demandent les autres', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette')
    await owner.query(`insert into public.unit_weight (food_id, label, grams, confidence) values ($1, 'pièce', 150, 1)`,
      [zucchini])
    await price(zucchini, 'kg', 3)
    await session([{ food: zucchini, qty: 100, unit: 'g' }], hoursAgo(5))
    const sessionId = await session([])
    const proposed = await addRecipe(owner, sam.householdId, [{ food: zucchini, qty: 2 }])
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 4 }])).toBe(90)
  }))

  it('rien sans prix pour chaque aliment à acheter, ni quand le placard couvre tout', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const onion = await addFood(owner, 'Oignon')
    await price(rice, 'kg', 2.4)
    const sessionId = await session([])
    const proposed = await addRecipe(owner, sam.householdId,
      [{ food: rice, qty: 300, unit: 'g' }, { food: onion, qty: 2 }])
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 4 }])).toBeNull()
    await stock(onion, 2, 'u')
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 4 }])).toBe(72)
    await stock(rice, 300, 'g')
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 4 }])).toBeNull()
  }))

  it('les prix et le placard d’un autre foyer ne comptent pas', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await price(rice, 'kg', 9, neighbour.householdId)
    await stock(rice, 1000, 'g', neighbour.householdId)
    const sessionId = await session([])
    const proposed = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }])
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 4 }])).toBeNull()
    await price(rice, 'kg', 2.4)
    expect(await estimate(sessionId, [{ recipe: proposed, servings: 4 }])).toBe(72)
  }))

  it('un menu inconnu, expiré ou d’un autre foyer est périmé ; sans foyer, rien', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const sessionId = await session([])
    const proposed = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }])
    const hash = await propose(sessionId, [{ recipe: proposed, servings: 4 }])
    const expired = await propose(sessionId, [{ recipe: proposed, servings: 2 }], hoursAgo(0))
    expect(await estimateAs(neighbour.userId, sessionId, hash)).toEqual({ status: 'menu_perime' })
    expect(await estimateAs(sam.userId, sessionId, expired)).toEqual({ status: 'menu_perime' })
    expect(await estimateAs(sam.userId, sessionId, '0'.repeat(64))).toEqual({ status: 'menu_perime' })
    expect(await estimateAs(stranger, sessionId, hash)).toEqual({ status: 'aucun_foyer' })
  }))

  it('n’est exécutable que par une personne connectée', rolledBack(async () => {
    await owner.query('set local role anon')
    await expect(owner.query('select public.cuisiner_estime_un_menu(gen_random_uuid(), $1)', ['0'.repeat(64)]))
      .rejects.toThrow(/permission denied/)
  }))
})
