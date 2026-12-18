/**
 * Ce que la migration 0373 doit tenir : `private.cuisiner_estimation`, ce que coûtera la liste d'après les derniers
 * prix du foyer (spec § 13), et `public.cuisiner_lit_la_liste`, la liste telle que l'écran la lit (§ 9.2), qui dit
 * depuis 0382 qui a ajouté une ligne à la main, depuis 0383 l'âge du dernier prix (`rayons.test.ts`), et depuis 0751
 * le rayon de l'autre tant que son cochage a moins d'un quart d'heure ; depuis 1160 et 1193, les compteurs et ce rayon
 * laissent les coches gardées d'une session rangée, ou aux courses finies quand d'autres courses ont commencé, et
 * depuis 1220 ces courses ne reprennent pas une coche d'une session aux courses finies, ni depuis 1271 une ligne
 * détachée cochée avant elles ; depuis 1272, `needed` se dit en pièces quand le placard n'en a qu'en pièces ; depuis
 * 1281, une ligne à la main prise aux courses d'avant ne compte plus.
 * Chaque cas joue dans une transaction annulée : le banc ne laisse rien sur la pile partagée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession } from './helpers/courses'
import { connexion } from './helpers/pg'

type Article = { food_id: string; to_buy: Record<string, number>; piece_grams?: number | null }
type Price = { food: string | null; unit: 'kg' | 'l' | 'u'; euros: number; seenAt?: Date; household?: string }
type Quantity = { amount: number; unit: string }
/** Une ligne cochée : celle d'un aliment, entrée au placard comme le fait cocher, ou une ligne détachée sans aliment. */
type CheckedLine = { food: string | null; name: string; taken: Quantity[]; by: string; at: Date; aisle?: string }

const NOW = new Date('2026-11-20T12:00:00Z')
const hoursAgo = (hours: number) => new Date(NOW.getTime() - hours * 3_600_000)
const minutesAgo = (minutes: number) => new Date(NOW.getTime() - minutes * 60_000)
const CEREALS = 'produits céréaliers'

let sam: Actor
let neighbour: Actor
let lea: string
let stranger: string
let owner: pg.Client

async function estimate(articles: Article[], household = sam.householdId): Promise<number | null> {
  const { rows } = await owner.query('select private.cuisiner_estimation($1, $2) as cents',
    [household, JSON.stringify(articles.map(article => ({ piece_grams: null, ...article })))])
  return rows[0].cents
}

async function price({ food, unit, euros, seenAt = hoursAgo(24), household = sam.householdId }: Price) {
  await owner.query(
    `insert into public.household_price (household_id, label, food_id, unit, avg_price_eur, last_price_eur,
                                         last_seen_at)
     values ($1, $2, $3, $4, $5, $5, $6)`, [household, `prix ${crypto.randomUUID()}`, food, unit, euros, seenAt])
}

/** Lit la liste comme le client : rôle `authenticated`, `auth.uid()` = cette personne. */
async function readAs(person: string) {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: person, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query('select public.cuisiner_lit_la_liste() as list')
    return rows[0].list
  } finally {
    await owner.query('reset role')
  }
}

async function check({ food, name, taken, by, at, aisle }: CheckedLine) {
  await owner.query(
    `insert into public.shopping_line (household_id, line_key, food_id, label, aisle, taken, checked_by, checked_at,
                                       detached)
     values ($1, $2, $3, $4, $5, $6, $7, $8, $9)`,
    [sam.householdId, food ? `food:${food}` : `label:${name.toLowerCase()}`, food, name, aisle ?? null,
      JSON.stringify(taken), by, at, food === null])
  if (food)
    for (const { amount, unit } of taken) await stock(food, amount, unit === 'piece' ? 'u' : unit)
}

async function stock(food: string, quantity: number, unit: string) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'au placard', $2, $3, $4, 'placard')`, [sam.householdId, food, quantity, unit])
}

/** Une session de Sam au menu d'une recette nommée, qui demande ces quantités (sans unité : des pièces). */
async function menu(title: string, ingredients: { food: string; qty: number; unit?: string }[]) {
  const recipe = await addRecipe(owner, sam.householdId, ingredients)
  const session = await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4, title }], hoursAgo(1))
  return { recipe, session }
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
  sam = await makeActor('sam-lecture-0373')
  neighbour = await makeActor('voisin-lecture-0373')
  lea = (await makeOrphan()).userId
  stranger = (await makeOrphan()).userId
  owner = await connexion()
  await owner.query(`insert into public.user_profile (id, household_id, display_name) values ($1, $2, 'Léa')`,
    [lea, sam.householdId])
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, neighbour.userId, lea, stranger])
    check(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('l’estimation (§ 13)', () => {
  it('ramène le dernier prix de chaque aliment à la quantité à acheter', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const milk = await addFood(owner, 'Lait')
    const egg = await addFood(owner, 'Œuf')
    await price({ food: rice, unit: 'kg', euros: 2.4 })
    await price({ food: milk, unit: 'l', euros: 1.1 })
    await price({ food: egg, unit: 'u', euros: 0.25 })
    expect(await estimate([
      { food_id: rice, to_buy: { g: 300 } }, { food_id: milk, to_buy: { cl: 50 } },
      { food_id: egg, to_buy: { piece: 6 } }])).toBe(72 + 55 + 150)
  }))

  it('compte une pièce au kilo, et des grammes à la pièce, par le poids d’une pièce', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette')
    const tomato = await addFood(owner, 'Tomate')
    await price({ food: zucchini, unit: 'kg', euros: 3 })
    await price({ food: tomato, unit: 'u', euros: 0.4 })
    expect(await estimate([
      { food_id: zucchini, to_buy: { piece: 2 }, piece_grams: 150 },
      { food_id: tomato, to_buy: { g: 300 }, piece_grams: 100 }])).toBe(90 + 120)
  }))

  it('un contenant se compte au prix de l’unité achetée, pas au kilo', rolledBack(async () => {
    const chickpeas = await addFood(owner, 'Pois chiche')
    await price({ food: chickpeas, unit: 'kg', euros: 3 })
    expect(await estimate([{ food_id: chickpeas, to_buy: { boîte: 2 } }])).toBeNull()
    await price({ food: chickpeas, unit: 'u', euros: 0.95, seenAt: hoursAgo(48) })
    expect(await estimate([{ food_id: chickpeas, to_buy: { boîte: 2 } }])).toBe(190)
  }))

  it('chaque quantité d’un article a son prix : des grammes et des pièces', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette')
    await price({ food: zucchini, unit: 'kg', euros: 3 })
    expect(await estimate([{ food_id: zucchini, to_buy: { g: 300, piece: 2 } }])).toBeNull()
    await price({ food: zucchini, unit: 'u', euros: 0.8, seenAt: hoursAgo(48) })
    expect(await estimate([{ food_id: zucchini, to_buy: { g: 300, piece: 2 } }])).toBe(90 + 160)
  }))

  it('arrondit la somme une seule fois', rolledBack(async () => {
    const foods = [await addFood(owner, 'Sel'), await addFood(owner, 'Poivre'), await addFood(owner, 'Cumin')]
    for (const food of foods) await price({ food, unit: 'kg', euros: 0.5 })
    expect(await estimate(foods.map(food => ({ food_id: food, to_buy: { g: 10 } })))).toBe(2)
  }))

  it('sans prix pour un article alimentaire, pas d’estimation', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const onion = await addFood(owner, 'Oignon')
    await price({ food: rice, unit: 'kg', euros: 2.4 })
    expect(await estimate([{ food_id: rice, to_buy: { g: 300 } }, { food_id: onion, to_buy: { piece: 3 } }]))
      .toBeNull()
  }))

  it('sans conversion possible, pas d’estimation', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const milk = await addFood(owner, 'Lait')
    await price({ food: rice, unit: 'u', euros: 1.9 })
    await price({ food: milk, unit: 'kg', euros: 1.1 })
    expect(await estimate([{ food_id: rice, to_buy: { g: 300 } }])).toBeNull()
    expect(await estimate([{ food_id: milk, to_buy: { cl: 50 } }])).toBeNull()
  }))

  it('un prix vu il y a 12 mois ou plus ne compte plus', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await price({ food: rice, unit: 'kg', euros: 2.4, seenAt: new Date('2025-11-20T12:00:00Z') })
    expect(await estimate([{ food_id: rice, to_buy: { g: 300 } }])).toBeNull()
    await price({ food: rice, unit: 'kg', euros: 3, seenAt: new Date('2025-11-20T12:00:01Z') })
    expect(await estimate([{ food_id: rice, to_buy: { g: 300 } }])).toBe(90)
  }))

  it('le prix vu le plus récemment l’emporte, parmi ceux qui se convertissent', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await price({ food: rice, unit: 'kg', euros: 2, seenAt: hoursAgo(24 * 90) })
    await price({ food: rice, unit: 'kg', euros: 3, seenAt: hoursAgo(24 * 30) })
    await price({ food: rice, unit: 'u', euros: 9.99, seenAt: hoursAgo(1) })
    expect(await estimate([{ food_id: rice, to_buy: { g: 300 } }])).toBe(90)
  }))

  it('seuls les prix du foyer, rattachés à l’aliment, comptent', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await price({ food: rice, unit: 'kg', euros: 2.4, household: neighbour.householdId })
    await price({ food: null, unit: 'kg', euros: 2.4 })
    expect(await estimate([{ food_id: rice, to_buy: { g: 300 } }])).toBeNull()
  }))

  it('un article sans quantité, ou rien à acheter : pas d’estimation', rolledBack(async () => {
    const milk = await addFood(owner, 'Lait')
    await price({ food: milk, unit: 'l', euros: 1.1 })
    expect(await estimate([{ food_id: milk, to_buy: {} }])).toBeNull()
    expect(await estimate([])).toBeNull()
  }))

  // Rien ne borne une quantité (une substitution, une recette mal lue) : la liste doit rester lisible.
  it('une somme hors de l’entier n’est pas une estimation', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await price({ food: rice, unit: 'kg', euros: 10 })
    expect(await estimate([{ food_id: rice, to_buy: { g: 2_147_483_647 } }])).toBe(2_147_483_647)
    expect(await estimate([{ food_id: rice, to_buy: { g: 2_147_483_648 } }])).toBeNull()
  }))
})

describe('la liste lue par l’écran (§ 9.2)', () => {
  it('rend les rayons, « déjà chez toi », les compteurs et l’estimation', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    const onion = await addFood(owner, 'Oignon', 'légumes')
    const { recipe, session } = await menu('Risotto', [{ food: rice, qty: 300, unit: 'g' }, { food: onion, qty: 3 }])
    await stock(rice, 100, 'g')
    await stock(onion, 5, 'u')
    await price({ food: rice, unit: 'kg', euros: 2.4 })
    const forRisotto = { recipes: [{ recipe_id: recipe, title: 'Risotto' }], manual: false }
    expect(await readAs(sam.userId)).toEqual({
      aisles: [{
        aisle: 'dry_savory',
        lines: [{
          line_key: `food:${rice}`, name: 'Riz', state: 'to_buy', to_buy: [{ amount: 200, unit: 'g' }],
          at_home: [{ amount: 100, unit: 'g' }], at_home_unknown: false, taken: null, checked_by: null, added_by: null,
          needs: [{ session_id: session, amount: 300, unit: 'g' }], needed: [{ amount: 300, unit: 'g' }],
          for: forRisotto, recurring: false,
          last_price_age_days: 1, version: 0,
        }],
      }],
      at_home: [{
        line_key: `food:${onion}`, name: 'Oignon', state: 'at_home', to_buy: [], at_home: [{ amount: 5, unit: 'piece' }],
        at_home_unknown: false, taken: null, checked_by: null, added_by: null,
        // Le placard couvre déjà la session : la ligne ne la retient plus (0781).
        needs: [], needed: [{ amount: 3, unit: 'piece' }], for: forRisotto, recurring: false,
        last_price_age_days: null, version: 0,
      }],
      counts: { done: 0, total: 1 },
      estimate_cents: 48,
      checked_by: {},
      added_by: {},
      last_aisle_of_other: null,
    })
  }))

  it('range les rayons dans l’ordre du magasin, et une ligne cochée en bas de son rayon', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    const zucchini = await addFood(owner, 'Courgette', 'légumes')
    const garlic = await addFood(owner, 'Ail', 'légumes')
    const butter = await addFood(owner, 'Beurre', 'beurres')
    await menu('Gratin', [{ food: rice, qty: 300, unit: 'g' }, { food: zucchini, qty: 2 }, { food: garlic, qty: 1 },
      { food: butter, qty: 50, unit: 'g' }])
    await check({ food: garlic, name: 'Ail', taken: [{ amount: 1, unit: 'piece' }], by: lea, at: hoursAgo(1) })
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, label, aisle, detached)
       values ($1, 'label:essuie-tout', 'Essuie-tout', 'cleaning', true)`, [sam.householdId])
    const list = await readAs(sam.userId)
    expect(list.aisles.map((aisle: { aisle: string; lines: { name: string }[] }) =>
      [aisle.aisle, aisle.lines.map(line => line.name)])).toEqual([
      ['produce', ['Courgette', 'Ail']], ['chilled', ['Beurre']], ['dry_savory', ['Riz']], ['cleaning', ['Essuie-tout']]])
    expect(list.counts).toEqual({ done: 1, total: 5 })
  }))

  it('dit qui a coché, et le rayon où l’autre a coché en dernier', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    const zucchini = await addFood(owner, 'Courgette', 'légumes')
    const butter = await addFood(owner, 'Beurre', 'beurres')
    await menu('Gratin', [{ food: rice, qty: 300, unit: 'g' }, { food: zucchini, qty: 2 },
      { food: butter, qty: 50, unit: 'g' }])
    await check({ food: zucchini, name: 'Courgette', taken: [{ amount: 2, unit: 'piece' }], by: lea, at: hoursAgo(2) })
    await check({ food: butter, name: 'Beurre', taken: [{ amount: 50, unit: 'g' }], by: lea, at: minutesAgo(10) })
    await check({ food: rice, name: 'Riz', taken: [{ amount: 300, unit: 'g' }], by: sam.userId, at: minutesAgo(6) })
    const forSam = await readAs(sam.userId)
    expect(forSam.checked_by).toEqual({ [lea]: { name: 'Léa' }, [sam.userId]: { name: 'sam-lecture-0373' } })
    expect(forSam.last_aisle_of_other).toEqual({ person_id: lea, aisle: 'chilled', checked_at: minutesAgo(10)
      .toISOString().replace('.000Z', '+00:00') })
    const butterLine = forSam.aisles.find((aisle: { aisle: string }) => aisle.aisle === 'chilled').lines[0]
    expect(butterLine).toMatchObject({ state: 'checked', checked_by: lea, taken: [{ amount: 50, unit: 'g' }] })
    expect((await readAs(lea)).last_aisle_of_other).toMatchObject({ person_id: sam.userId, aisle: 'dry_savory' })
  }))

  it('un cochage de l’autre d’un quart d’heure ou plus ne dit plus où il est : l’heure est celle de la base',
    rolledBack(async () => {
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      const butter = await addFood(owner, 'Beurre', 'beurres')
      await menu('Gratin', [{ food: rice, qty: 300, unit: 'g' }, { food: butter, qty: 50, unit: 'g' }])
      await check({ food: butter, name: 'Beurre', taken: [{ amount: 50, unit: 'g' }], by: lea, at: minutesAgo(16) })
      expect((await readAs(sam.userId)).last_aisle_of_other).toBeNull()
      await owner.query(`update public.shopping_line set checked_at = $1 where food_id = $2`, [minutesAgo(15), butter])
      expect((await readAs(sam.userId)).last_aisle_of_other).toBeNull()
      await check({ food: rice, name: 'Riz', taken: [{ amount: 300, unit: 'g' }], by: lea, at: minutesAgo(14) })
      expect((await readAs(sam.userId)).last_aisle_of_other).toMatchObject({ person_id: lea, aisle: 'dry_savory' })
    }))

  it('une coche qui ne compte plus ne dit pas où est l’autre', rolledBack(async () => {
    await check({ food: null, name: 'Essuie-tout', taken: [{ amount: 1, unit: 'piece' }], by: lea, at: hoursAgo(30),
      aisle: 'cleaning' })
    expect(await readAs(sam.userId)).toMatchObject({ aisles: [], checked_by: {}, last_aisle_of_other: null })
  }))

  it('les coches gardées d’une session rangée restent en bas, hors des compteurs et sans dire où est l’autre',
    rolledBack(async () => {
      const zucchini = await addFood(owner, 'Courgette', 'légumes')
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      const ratatouille = await addRecipe(owner, sam.householdId, [{ food: zucchini, qty: 2 }])
      const stored = await addSession(owner, sam.householdId, 'stored', [{ recipe: ratatouille, servings: 4 }],
        hoursAgo(1))
      await owner.query('update public.cook_session set ended_at = $2 where id = $1', [stored, minutesAgo(5)])
      await check({ food: zucchini, name: 'Courgette', taken: [{ amount: 2, unit: 'piece' }], by: lea,
        at: minutesAgo(10) })
      await addSession(owner, sam.householdId, 'menu',
        [{ recipe: await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }]), servings: 4 }],
        minutesAgo(2))

      const list = await readAs(sam.userId)
      expect(list.aisles.map((aisle: { aisle: string; lines: { name: string; state: string }[] }) =>
        [aisle.aisle, aisle.lines.map(line => [line.name, line.state])])).toEqual([
        ['produce', [['Courgette', 'checked']]], ['dry_savory', [['Riz', 'to_buy']]]])
      expect(list).toMatchObject({ counts: { done: 0, total: 1 }, last_aisle_of_other: null })
    }))

  it.each(['ready', 'cooking'] as const)(
    'les coches gardées restent hors des compteurs quand une session aux courses finies (%s) les a vues naître',
    (finished) => rolledBack(async () => {
      const zucchini = await addFood(owner, 'Courgette', 'légumes')
      const pepper = await addFood(owner, 'Poivron', 'légumes')
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      const ratatouille = await addRecipe(owner, sam.householdId, [{ food: zucchini, qty: 2 }])
      const stuffed = await addRecipe(owner, sam.householdId, [{ food: pepper, qty: 3 }])
      // Rangée d'abord : elle passe par « en cuisine », où une seule session du foyer peut être à la fois.
      const stored = await addSession(owner, sam.householdId, 'stored', [{ recipe: ratatouille, servings: 4 }],
        hoursAgo(1))
      await owner.query('update public.cook_session set ended_at = $2 where id = $1', [stored, minutesAgo(5)])
      await addSession(owner, sam.householdId, finished, [{ recipe: stuffed, servings: 4 }], hoursAgo(2))
      await check({ food: zucchini, name: 'Courgette', taken: [{ amount: 2, unit: 'piece' }], by: lea,
        at: minutesAgo(10) })
      await check({ food: pepper, name: 'Poivron', taken: [{ amount: 3, unit: 'piece' }], by: lea,
        at: minutesAgo(9) })
      await addSession(owner, sam.householdId, 'menu',
        [{ recipe: await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }]), servings: 4 }],
        minutesAgo(2))

      const list = await readAs(sam.userId)
      expect(list.aisles.map((aisle: { aisle: string; lines: { name: string; state: string }[] }) =>
        [aisle.aisle, aisle.lines.map(line => [line.name, line.state])])).toEqual([
        ['produce', [['Courgette', 'checked'], ['Poivron', 'checked']]], ['dry_savory', [['Riz', 'to_buy']]]])
      expect(list).toMatchObject({ counts: { done: 0, total: 1 }, last_aisle_of_other: null })
    })())

  // Vérification finale du 18/12 : cinq lignes écrites à la main et cochées aux courses d'une session rangée ; la
  // session suivante s'ouvrait sur « 12 articles », « 5 / 12 » avant tout achat.
  it.each(['stored', 'cooking'] as const)(
    'les lignes à la main prises aux courses d’avant (session %s) restent hors des compteurs ; les autres comptent',
    (before) => rolledBack(async () => {
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      await addSession(owner, sam.householdId, before, [], hoursAgo(2))
      await check({ food: null, name: 'Essuie-tout', taken: [{ amount: 1, unit: 'piece' }], by: lea,
        at: minutesAgo(10), aisle: 'cleaning' })
      await owner.query(
        `insert into public.shopping_line (household_id, line_key, label, aisle, detached)
         values ($1, 'label:farine', 'Farine', 'dry_savory', true)`, [sam.householdId])
      await addSession(owner, sam.householdId, 'menu',
        [{ recipe: await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }]), servings: 4 }],
        minutesAgo(2))

      const list = await readAs(sam.userId)
      expect(Object.fromEntries(list.aisles.map((aisle: { aisle: string; lines: { name: string; state: string }[] }) =>
        [aisle.aisle, aisle.lines.map(line => [line.name, line.state])]))).toEqual({
        dry_savory: [['Farine', 'to_buy'], ['Riz', 'to_buy']], cleaning: [['Essuie-tout', 'checked']]})
      expect(list).toMatchObject({ counts: { done: 0, total: 2 }, last_aisle_of_other: null })
    })())

  it('une session rangée depuis, sans autres courses : ses lignes à la main cochées ne comptent plus',
    rolledBack(async () => {
      const stored = await addSession(owner, sam.householdId, 'stored', [], hoursAgo(2))
      await check({ food: null, name: 'Essuie-tout', taken: [{ amount: 1, unit: 'piece' }], by: lea,
        at: minutesAgo(10), aisle: 'cleaning' })
      await owner.query('update public.cook_session set ended_at = $2 where id = $1', [stored, minutesAgo(5)])
      await owner.query(
        `insert into public.shopping_line (household_id, line_key, label, aisle, detached)
         values ($1, 'label:farine', 'Farine', 'dry_savory', true)`, [sam.householdId])

      expect(await readAs(sam.userId)).toMatchObject({ counts: { done: 0, total: 1 }, last_aisle_of_other: null })
    }))

  it('sans aucune session, une ligne à la main cochée compte et dit où est l’autre', rolledBack(async () => {
    await check({ food: null, name: 'Essuie-tout', taken: [{ amount: 1, unit: 'piece' }], by: lea, at: minutesAgo(5),
      aisle: 'cleaning' })

    expect(await readAs(sam.userId)).toMatchObject({
      counts: { done: 1, total: 1 },
      last_aisle_of_other: { person_id: lea, aisle: 'cleaning' },
    })
  }))

  it('après « J’ai fini », sans autres courses, les coches de la session prête comptent encore',
    rolledBack(async () => {
      const pepper = await addFood(owner, 'Poivron', 'légumes')
      const stuffed = await addRecipe(owner, sam.householdId, [{ food: pepper, qty: 3 }])
      await addSession(owner, sam.householdId, 'ready', [{ recipe: stuffed, servings: 4 }], hoursAgo(1))
      await check({ food: pepper, name: 'Poivron', taken: [{ amount: 3, unit: 'piece' }], by: lea,
        at: minutesAgo(9) })

      expect(await readAs(sam.userId)).toMatchObject({
        counts: { done: 1, total: 1 },
        last_aisle_of_other: { person_id: lea, aisle: 'produce' },
      })
    }))

  // Vérification finale du 18/12 : après « J’ai fini », Léa ouvre d’autres courses qui redemandent l’ail, les pois
  // chiches et le chocolat ; l’écran disait « 1 / 9 », « Sam est à l’épicerie sucrée » et « coché par Sam ».
  it('les courses ouvertes après « J’ai fini » ne reprennent pas les coches de la session prête',
    rolledBack(async () => {
      const garlic = await addFood(owner, 'Ail', 'légumes')
      const chickpea = await addFood(owner, 'Pois chiche', null, CEREALS)
      const chocolate = await addFood(owner, 'Chocolat noir', 'chocolats et produits à base de chocolat',
        'produits sucrés')
      const zucchini = await addFood(owner, 'Courgette', 'légumes')
      const wanted = [{ food: garlic, qty: 1 }, { food: chickpea, qty: 200, unit: 'g' },
        { food: chocolate, qty: 100, unit: 'g' }]
      await addSession(owner, sam.householdId, 'ready',
        [{ recipe: await addRecipe(owner, sam.householdId, [...wanted, { food: zucchini, qty: 2 }]), servings: 4 }],
        hoursAgo(2))
      await check({ food: garlic, name: 'Ail', taken: [{ amount: 2, unit: 'piece' }], by: lea, at: minutesAgo(12) })
      await check({ food: chickpea, name: 'Pois chiche', taken: [{ amount: 200, unit: 'g' }], by: lea,
        at: minutesAgo(11) })
      await check({ food: zucchini, name: 'Courgette', taken: [{ amount: 2, unit: 'piece' }], by: lea,
        at: minutesAgo(10) })
      await check({ food: chocolate, name: 'Chocolat noir', taken: [{ amount: 100, unit: 'g' }], by: lea,
        at: minutesAgo(9) })
      await addSession(owner, sam.householdId, 'menu',
        [{ recipe: await addRecipe(owner, sam.householdId, wanted), servings: 4 }], minutesAgo(2))

      const list = await readAs(sam.userId)
      expect(list.aisles.map((aisle: { aisle: string; lines: { name: string; state: string }[] }) =>
        [aisle.aisle, aisle.lines.map(line => [line.name, line.state])])).toEqual([
        ['produce', [['Courgette', 'checked']]], ['dry_savory', [['Pois chiche', 'to_buy']]],
        ['dry_sweet', [['Chocolat noir', 'to_buy']]]])
      expect(list.at_home.map((line: { name: string }) => line.name)).toEqual(['Ail'])
      expect(list).toMatchObject({ checked_by: {}, counts: { done: 0, total: 2 }, last_aisle_of_other: null })
    }))

  it('une ligne ajoutée à la main ou gardée par « Je repasserai », cochée, compte et dit où est l’autre',
    rolledBack(async () => {
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      const milk = await addFood(owner, 'Lait', 'laits')
      await menu('Riz blanc', [{ food: rice, qty: 300, unit: 'g' }])
      await check({ food: null, name: 'Essuie-tout', taken: [{ amount: 1, unit: 'piece' }], by: lea, at: minutesAgo(5),
        aisle: 'cleaning' })
      await owner.query(
        `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at,
                                           detached)
         values ($1, $2, $3, 'Lait', '[{"amount": 1, "unit": "piece"}]', $4, $5, true)`,
        [sam.householdId, `food:${milk}`, milk, lea, minutesAgo(8)])

      expect(await readAs(sam.userId)).toMatchObject({
        counts: { done: 2, total: 3 },
        last_aisle_of_other: { person_id: lea, aisle: 'cleaning' },
      })
    }))

  // Vérification finale du 18/12 (T4-42) : l'ail gardé par « Je repasserai » et coché par Sam à la fin de ses courses
  // faisait ouvrir celles de Léa sur « 1 / 6 » et « Sam est aux fruits et légumes ».
  it('les courses ouvertes après une ligne détachée cochée ne la comptent plus ; sans courses, elle compte',
    rolledBack(async () => {
      const garlic = await addFood(owner, 'Ail', 'légumes')
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      await owner.query(
        `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at,
                                           detached, detached_amount, detached_unit)
         values ($1, $2, $3, 'Ail', '[{"amount": 50, "unit": "g"}]', $4, $5, true, 50, 'g')`,
        [sam.householdId, `food:${garlic}`, garlic, lea, minutesAgo(9)])
      expect(await readAs(sam.userId)).toMatchObject({
        counts: { done: 1, total: 1 },
        last_aisle_of_other: { person_id: lea, aisle: 'produce' },
      })

      await addSession(owner, sam.householdId, 'menu',
        [{ recipe: await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }]), servings: 4 }],
        minutesAgo(2))

      const list = await readAs(sam.userId)
      expect(list.aisles.map((aisle: { aisle: string; lines: { name: string; state: string }[] }) =>
        [aisle.aisle, aisle.lines.map(line => [line.name, line.state])])).toEqual([
        ['produce', [['Ail', 'checked']]], ['dry_savory', [['Riz', 'to_buy']]]])
      expect(list).toMatchObject({ counts: { done: 0, total: 1 }, last_aisle_of_other: null })
    }))

  it('une coche que la session encore ouverte ne demande plus reste comptée, et dit où est l’autre',
    rolledBack(async () => {
      const zucchini = await addFood(owner, 'Courgette', 'légumes')
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      const ratatouille = await addRecipe(owner, sam.householdId, [{ food: zucchini, qty: 2 }])
      const plainRice = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }])
      const session = await addSession(owner, sam.householdId, 'shopping',
        [{ recipe: ratatouille, servings: 4 }, { recipe: plainRice, servings: 4 }], hoursAgo(1))
      await check({ food: zucchini, name: 'Courgette', taken: [{ amount: 2, unit: 'piece' }], by: lea,
        at: minutesAgo(5) })
      await owner.query(
        'update public.cook_session_recipe set dropped_at = $3 where session_id = $1 and recipe_id = $2',
        [session, ratatouille, minutesAgo(1)])

      expect(await readAs(sam.userId)).toMatchObject({
        counts: { done: 1, total: 2 },
        last_aisle_of_other: { person_id: lea, aisle: 'produce' },
      })
    }))

  it('une ligne ajoutée à la main le dit ; sans aliment, elle n’entre pas dans l’estimation', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu('Riz blanc', [{ food: rice, qty: 300, unit: 'g' }])
    await price({ food: rice, unit: 'kg', euros: 2.4 })
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, label, aisle, detached, detached_amount, detached_unit)
       values ($1, 'label:essuie-tout', 'Essuie-tout', 'cleaning', true, 2, 'piece')`, [sam.householdId])
    const list = await readAs(sam.userId)
    expect(list.aisles[1].lines[0]).toMatchObject({
      name: 'Essuie-tout', to_buy: [{ amount: 2, unit: 'piece' }], for: { recipes: [], manual: true } })
    expect(list.estimate_cents).toBe(72)
  }))

  it('dit qui a ajouté une ligne à la main (0382)', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu('Riz blanc', [{ food: rice, qty: 300, unit: 'g' }])
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, label, aisle, detached, added_by)
       values ($1, 'label:essuie-tout', 'Essuie-tout', 'cleaning', true, $2)`, [sam.householdId, lea])
    const list = await readAs(sam.userId)
    expect(list.aisles.map((aisle: { lines: { name: string; added_by: string | null }[] }) =>
      aisle.lines.map(line => [line.name, line.added_by]))).toEqual([[['Riz', null]], [['Essuie-tout', lea]]])
    expect(list.added_by).toEqual({ [lea]: { name: 'Léa' } })
  }))

  it('un aliment ajouté à la main sans quantité retire l’estimation', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    const milk = await addFood(owner, 'Lait', null, 'produits laitiers et assimilés')
    await menu('Riz blanc', [{ food: rice, qty: 300, unit: 'g' }])
    await price({ food: rice, unit: 'kg', euros: 2.4 })
    await price({ food: milk, unit: 'l', euros: 1.1 })
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, food_id, label, detached)
       values ($1, $2, $3, 'Lait', true)`, [sam.householdId, `food:${milk}`, milk])
    expect((await readAs(sam.userId)).estimate_cents).toBeNull()
  }))

  it('rend les unités dans l’ordre grammes, centilitres, pièces', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette', 'légumes')
    await menu('Tian', [{ food: zucchini, qty: 2 }])
    await menu('Soupe', [{ food: zucchini, qty: 300, unit: 'g' }])
    const [line] = (await readAs(sam.userId)).aisles[0].lines
    expect(line.to_buy).toEqual([{ amount: 300, unit: 'g' }, { amount: 2, unit: 'piece' }])
    expect(line.for.recipes.map((recipe: { title: string }) => recipe.title).sort()).toEqual(['Soupe', 'Tian'])
  }))

  it('« Déjà chez toi » dit ce qu’en demandent les menus, sans les sessions qui font sans', rolledBack(async () => {
    const butter = await addFood(owner, 'Beurre', 'matières grasses')
    await menu('Hachis', [{ food: butter, qty: 40, unit: 'g' }])
    await menu('Gratin', [{ food: butter, qty: 20, unit: 'g' }])
    const without = await menu('Crêpes', [{ food: butter, qty: 50, unit: 'g' }])
    await owner.query(`insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, 'without')`,
      [without.session, butter])
    await stock(butter, 125, 'g')

    const [line] = (await readAs(sam.userId)).at_home
    expect(line).toMatchObject({ name: 'Beurre', at_home: [{ amount: 125, unit: 'g' }], needs: [],
      needed: [{ amount: 60, unit: 'g' }] })
  }))

  // Vérification finale du 18/12 : un yaourt demandé en grammes, contre « Yaourt nature 4 pièces » au frigo, disait
  // « il t'en faut 125 g, tu en as 4 ».
  it.each<[string, [number, string][], Quantity[], Quantity[]]>([
    ['en pièces seulement, le besoin pesé se dit en pièces',
      [[4, 'u']], [{ amount: 4, unit: 'piece' }], [{ amount: 2, unit: 'piece' }]],
    ['aussi en grammes, il reste en grammes',
      [[4, 'u'], [100, 'g']], [{ amount: 100, unit: 'g' }, { amount: 4, unit: 'piece' }], [{ amount: 160, unit: 'g' }]],
  ])('« Déjà chez toi » au placard %s', (_, held, atHome, needed) => rolledBack(async () => {
    const yogurt = await addFood(owner, 'Yaourt nature')
    await owner.query(
      `insert into public.unit_weight (food_id, label, grams, confidence) values ($1, 'pot de yaourt', 125, 0.8)`,
      [yogurt])
    await menu('Raïta', [{ food: yogurt, qty: 100, unit: 'g' }])
    await menu('Tzatziki', [{ food: yogurt, qty: 60, unit: 'g' }])
    for (const [quantity, unit] of held) await stock(yogurt, quantity, unit)

    const [line] = (await readAs(sam.userId)).at_home
    expect(line).toMatchObject({ name: 'Yaourt nature', at_home: atHome, needed })
  })())

  it('un foyer ne lit que sa liste', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    await menu('Riz blanc', [{ food: rice, qty: 300, unit: 'g' }])
    expect(await readAs(neighbour.userId)).toEqual({
      aisles: [], at_home: [], counts: { done: 0, total: 0 }, estimate_cents: null, checked_by: {}, added_by: {},
      last_aisle_of_other: null,
    })
  }))

  it('sans foyer, rien à lire', rolledBack(async () => {
    expect(await readAs(stranger)).toBeNull()
  }))
})
