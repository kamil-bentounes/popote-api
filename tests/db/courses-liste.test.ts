/**
 * Ce que la migration 0372 doit tenir : `private.cuisiner_liste`, la liste de courses du foyer dérivée des besoins
 * des sessions, du placard et des lignes gardées, et `private.cuisiner_besoins_couverts`. Chaque cas joue dans une
 * transaction annulée : le banc ne laisse rien sur la pile partagée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession, type SessionState } from './helpers/courses'
import { connexion } from './helpers/pg'

type Quantities = Record<string, number>
type Line = {
  line_key: string; food_id: string | null; label: string; aisle: string; state: string; to_buy: Quantities;
  at_home: Quantities; at_home_unknown: boolean; piece_grams: number | null;
  taken: { amount: number; unit: string }[] | null;
  checked_by: string | null; needs: { session_id: string; amount: number; unit: string }[]; recipe_ids: string[];
  manual: boolean; recurring: boolean; version: number; sessions: string[]; covered: string[]
}
type SavedLine = { food?: string | null; label?: string; aisle?: string | null; taken?: unknown; checkedAt?: Date;
  detached?: boolean; amount?: number; unit?: string; resumeLater?: boolean; removed?: boolean }

const NOW = new Date('2026-11-20T12:00:00Z')
const hoursAgo = (hours: number) => new Date(NOW.getTime() - hours * 3_600_000)

let sam: Actor
let neighbour: Actor
let owner: pg.Client

async function list(household = sam.householdId): Promise<Line[]> {
  const { rows } = await owner.query(
    `select line_key, food_id, label, aisle, state, to_buy, at_home, at_home_unknown, piece_grams::float, taken,
            checked_by, needs, recipe_ids, manual, recurring, version, sessions, covered
       from private.cuisiner_liste($1) order by line_key`, [household])
  return rows
}

async function lineOf(food: string) {
  return (await list()).find(line => line.food_id === food)
}

async function covers(session: string) {
  const { rows } = await owner.query('select private.cuisiner_besoins_couverts($1) as covered', [session])
  return rows[0].covered as boolean
}

async function stock(food: string | null, quantity: number | null, unit: string | null, household = sam.householdId) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'au placard', $2, $3, $4, 'placard')`, [household, food, quantity, unit])
}

async function saveLine(line: SavedLine) {
  const key = line.food ? `food:${line.food}` : `label:${line.label}`
  await owner.query(
    `insert into public.shopping_line (household_id, line_key, food_id, label, aisle, taken, checked_by, checked_at,
                                       detached, detached_amount, detached_unit, resume_later, removed_at)
     values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)`,
    [sam.householdId, key, line.food ?? null, line.label ?? 'Une ligne', line.aisle ?? null,
      line.taken === undefined ? null : JSON.stringify(line.taken), line.checkedAt ? sam.userId : null,
      line.checkedAt ?? null, line.detached ?? false, line.amount ?? null, line.unit ?? null,
      line.resumeLater ?? false, line.removed ? NOW : null])
  return key
}

/** Une session de Sam au menu d'une seule recette : `amount` de `food` en `unit` (sans unité : des pièces). */
async function sessionNeeding(food: string, qty: number, unit: string | null, state: SessionState = 'menu',
  createdAt = hoursAgo(1)) {
  const recipe = await addRecipe(owner, sam.householdId, [{ food, qty, unit }])
  return { recipe, session: await addSession(owner, sam.householdId, state, [{ recipe, servings: 4 }], createdAt) }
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
  sam = await makeActor('sam-liste-0372')
  neighbour = await makeActor('voisin-liste-0372')
  owner = await connexion()
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const actor of [sam, neighbour])
    check(`le compte ${actor.email}`, (await admin().auth.admin.deleteUser(actor.userId)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('la liste du foyer (critère 8)', () => {
  it('un menu donne sa liste, et un aliment couvert est déjà chez toi', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const onion = await addFood(owner, 'Oignon')
    const recipe = await addRecipe(owner, sam.householdId, [
      { food: rice, qty: 300, unit: 'g' }, { food: onion, qty: 3 }])
    const session = await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4 }])
    await stock(onion, 5, 'u')
    expect(await list()).toEqual(expect.arrayContaining([
      expect.objectContaining({
        line_key: `food:${rice}`, food_id: rice, label: 'Riz', state: 'to_buy', to_buy: { g: 300 }, at_home: {},
        at_home_unknown: false, piece_grams: null, taken: null,
        needs: [{ session_id: session, amount: 300, unit: 'g' }], recipe_ids: [recipe], manual: false, version: 0,
        sessions: [session], covered: [],
      }),
      expect.objectContaining({
        line_key: `food:${onion}`, state: 'at_home', to_buy: {}, at_home: { piece: 5 }, covered: [session],
      }),
    ]))
    expect(await list()).toHaveLength(2)
  }))

  it('retirer une recette retire ses articles', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const leek = await addFood(owner, 'Poireau')
    const risotto = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }])
    const soup = await addRecipe(owner, sam.householdId, [{ food: leek, qty: 2 }])
    const session = await addSession(owner, sam.householdId, 'menu', [
      { recipe: risotto, servings: 4 }, { recipe: soup, servings: 4 }])
    await owner.query('update public.cook_session_recipe set dropped_at = now() where session_id = $1 and recipe_id = $2',
      [session, soup])
    expect((await list()).map(line => line.food_id)).toEqual([rice])
  }))

  it('sans session, la liste est vide', rolledBack(async () => {
    expect(await list()).toEqual([])
  }))

  it.each<SessionState>(['stored', 'stopped', 'cancelled'])('une session %s ne demande plus rien', state =>
    rolledBack(async () => {
      const rice = await addFood(owner, 'Riz')
      await sessionNeeding(rice, 300, 'g', state)
      expect(await list()).toEqual([])
    })())

  it("les sessions d'un autre foyer et son placard ne comptent pas", rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const recipe = await addRecipe(owner, null, [{ food: rice, qty: 300, unit: 'g' }])
    await addSession(owner, neighbour.householdId, 'menu', [{ recipe, servings: 8 }])
    const mine = await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4 }])
    await stock(rice, 300, 'g', neighbour.householdId)
    await stock(null, 300, 'g')
    expect(await lineOf(rice)).toMatchObject({ to_buy: { g: 300 }, sessions: [mine] })
  }))
})

describe("le placard, servi dans l'ordre du rang (critère 26)", () => {
  it("la session en cuisine passe avant celle créée plus tôt", rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const { session: menu } = await sessionNeeding(rice, 300, 'g', 'menu', hoursAgo(5))
    const { session: cooking } = await sessionNeeding(rice, 300, 'g', 'cooking', hoursAgo(1))
    await stock(rice, 300, 'g')
    expect(await lineOf(rice)).toMatchObject({ to_buy: { g: 300 }, covered: [cooking] })
    expect(await covers(cooking)).toBe(true)
    expect(await covers(menu)).toBe(false)
  }))

  it('deux sessions qui se recouvrent : la plus ancienne est servie, le reste à acheter', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const { session: older } = await sessionNeeding(rice, 200, 'g', 'menu', hoursAgo(5))
    const { session: newer } = await sessionNeeding(rice, 300, 'g', 'shopping', hoursAgo(1))
    await stock(rice, 250, 'g')
    const line = await lineOf(rice)
    expect(line).toMatchObject({ to_buy: { g: 250 }, at_home: { g: 250 }, covered: [older] })
    expect(line?.needs).toEqual([
      { session_id: older, amount: 200, unit: 'g' }, { session_id: newer, amount: 300, unit: 'g' }])
  }))

  it("l'arrondi se fait une fois, sur la somme de l'aliment", rolledBack(async () => {
    const cream = await addFood(owner, 'Crème')
    await sessionNeeding(cream, 20, 'g', 'menu', hoursAgo(3))
    await sessionNeeding(cream, 20, 'g', 'menu', hoursAgo(2))
    await sessionNeeding(cream, 20, 'g', 'menu', hoursAgo(1))
    expect(await lineOf(cream)).toMatchObject({ to_buy: { g: 100 } })
  }))
})

describe('les unités', () => {
  it('une pièce sans poids connu : deux quantités sur la ligne', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette')
    await sessionNeeding(zucchini, 300, 'g', 'menu', hoursAgo(2))
    await sessionNeeding(zucchini, 2, null, 'menu', hoursAgo(1))
    expect(await lineOf(zucchini)).toMatchObject({ to_buy: { g: 300, piece: 2 } })
  }))

  it("une pièce au poids connu se compte en grammes, le poids appris du foyer d'abord", rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette')
    await owner.query(`insert into public.unit_weight (food_id, label, grams, confidence) values ($1, 'pièce', 200, 1)`,
      [zucchini])
    await owner.query(
      `insert into public.household_unit_weight (household_id, food_id, unit_label, grams, observations, seuil, actif)
       values ($1, $2, 'pièce', 150, 3, 3, true), ($1, $2, 'grosse', 999, 9, 3, false)`, [sam.householdId, zucchini])
    await sessionNeeding(zucchini, 300, 'g', 'menu', hoursAgo(2))
    await sessionNeeding(zucchini, 2, null, 'menu', hoursAgo(1))
    expect(await lineOf(zucchini)).toMatchObject({ to_buy: { g: 600 }, piece_grams: 150 })
  }))

  it.each<[string, number, string | null, number, string | null, Quantities, Quantities]>([
    ['des kilos contre des grammes', 1500, 'g', 1, 'kg', { g: 500 }, { g: 1000 }],
    ['des millilitres contre des centilitres', 50, 'cl', 250, 'ml', { cl: 30 }, { cl: 25 }],
    ['des litres contre des centilitres', 50, 'cl', 1, 'l', {}, { cl: 100 }],
    ['des œufs sans unité contre des œufs comptés', 6, null, 4, 'u', { piece: 2 }, { piece: 4 }],
    ['des œufs comptés contre des œufs sans unité', 6, 'u', 4, null, { piece: 2 }, { piece: 4 }],
    ['des boîtes écrites au pluriel contre des boîtes', 4, 'boîte', 3, 'Boîtes', { boîte: 1 }, { boîte: 3 }],
    ['des bocaux contre un bocal', 1, 'bocal', 2, 'bocaux', {}, { bocal: 2 }],
  ])('le placard se lit dans les unités de la liste : %s', (_, qty, unit, held, heldUnit, toBuy, atHome) =>
    rolledBack(async () => {
      const food = await addFood(owner, 'Un aliment')
      await sessionNeeding(food, qty, unit)
      await stock(food, held, heldUnit)
      expect(await lineOf(food)).toMatchObject({ to_buy: toBuy, at_home: atHome, at_home_unknown: false })
    })())

  // Vérification du 17/12 : « 2 c. à soupe d'huile d'olive » donnaient « Huile d'olive 150 g » sur la liste.
  it("une huile écrite en cuillères s'achète en centilitres, que sa bouteille au placard couvre",
    rolledBack(async () => {
      const oil = await addFood(owner, "Huile d'olive vierge extra", 'huiles et graisses végétales')
      const recipe = await addRecipe(owner, sam.householdId, [{ food: oil, qty: 2, unit: 'c. à soupe', grams: 150 }])
      await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4 }], hoursAgo(1))
      expect(await lineOf(oil)).toMatchObject({ to_buy: { cl: 20 }, at_home: {} })
      await stock(oil, 75, 'cl')
      expect(await lineOf(oil)).toMatchObject({ to_buy: {}, at_home: { cl: 75 } })
    }))

  it.each<[string, string, string]>([
    ['une graisse solide', 'Huile ou graisse de coco (coprah), raffinée', 'huiles et graisses végétales'],
    ["un aliment d'un autre sous-groupe", 'Beurre à 82% MG, doux', 'beurres'],
  ])('%s écrite en cuillères reste en grammes', (_, name, subgroup) => rolledBack(async () => {
    const fat = await addFood(owner, name, subgroup)
    const recipe = await addRecipe(owner, sam.householdId, [{ food: fat, qty: 2, unit: 'c. à soupe', grams: 30 }])
    await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4 }], hoursAgo(1))
    expect(await lineOf(fat)).toMatchObject({ to_buy: { g: 50 } })
  })())

  // Vérification finale du 18/12 : « 2 pots (125 g) de yaourt » contre « Yaourt nature 4 pièces » au frigo
  // donnaient « 1 pot · tu en as, quantité inconnue », à acheter.
  it.each<[string, [number, string][], Quantities, Quantities]>([
    ['des yaourts comptés', [[4, 'u']], {}, { piece: 4 }],
    ['un yaourt compté et un pot', [[1, 'u'], [1, 'pot']], {}, { piece: 2 }],
    ['un seul yaourt', [[1, 'u']], { piece: 1 }, { piece: 1 }],
  ])('un pot, quand la pièce de l’aliment est ce pot, se compte en pièces : %s', (_, held, toBuy, atHome) =>
    rolledBack(async () => {
      const yogurt = await addFood(owner, 'Yaourt ou spécialité laitière nature (aliment moyen)')
      await owner.query(
        `insert into public.unit_weight (food_id, label, grams, confidence) values ($1, 'pot de yaourt', 125, 0.8)`,
        [yogurt])
      await sessionNeeding(yogurt, 2, 'pot')
      for (const [quantity, unit] of held) await stock(yogurt, quantity, unit)
      expect(await lineOf(yogurt)).toMatchObject({ to_buy: toBuy, at_home: atHome, at_home_unknown: false })
    })())

  it('un pot reste un pot quand la pièce de l’aliment est autre chose', rolledBack(async () => {
    const egg = await addFood(owner, 'Oeuf, cru')
    await owner.query(`insert into public.unit_weight (food_id, label, grams, confidence) values ($1, 'œuf', 60, 1)`,
      [egg])
    await sessionNeeding(egg, 1, 'pot')
    await stock(egg, 6, 'u')
    expect(await lineOf(egg)).toMatchObject({ to_buy: { pot: 1 }, at_home_unknown: true })
  }))

  it.each<[string, number | null, string | null]>([
    ['un pot', 1, 'pot'],
    ['une quantité inconnue', null, 'g'],
  ])('un placard sans quantité comparable (%s) : à acheter en entier', (_, held, heldUnit) => rolledBack(async () => {
    const mustard = await addFood(owner, 'Moutarde')
    await sessionNeeding(mustard, 100, 'g')
    await stock(mustard, held, heldUnit)
    expect(await lineOf(mustard)).toMatchObject({ to_buy: { g: 100 }, at_home: {}, at_home_unknown: true })
  })())
})

describe('les choix et les lignes gardées', () => {
  it.each(['have', 'kept'])('« %s » couvre la session sans le placard', mode => rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const { session } = await sessionNeeding(rice, 300, 'g')
    await owner.query(`insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, $3)`,
      [session, rice, mode])
    expect(await lineOf(rice)).toMatchObject({ state: 'at_home', to_buy: {}, covered: [session] })
    expect(await covers(session)).toBe(true)
  })())

  it('une ligne détachée se rachète, même si le placard en a', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await stock(rice, 500, 'g')
    await saveLine({ food: rice, label: 'Riz', detached: true, amount: 200, unit: 'g' })
    expect(await lineOf(rice)).toMatchObject({ state: 'to_buy', to_buy: { g: 200 }, manual: false, needs: [] })
  }))

  it('un article ajouté sans quantité reste à acheter, dans son rayon', rolledBack(async () => {
    const key = await saveLine({ label: 'sopalin', aisle: 'cleaning', detached: true })
    expect(await list()).toEqual([expect.objectContaining({
      line_key: key, food_id: null, label: 'sopalin', aisle: 'cleaning', state: 'to_buy', to_buy: {}, manual: true,
    })])
  }))

  it('une ligne retirée disparaît', rolledBack(async () => {
    await saveLine({ label: 'sopalin', detached: true, removed: true })
    expect(await list()).toEqual([])
  }))

  it('« Je repasserai » : la ligne est à reprendre, la session pas couverte', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const { session } = await sessionNeeding(rice, 300, 'g')
    await saveLine({ food: rice, label: 'Riz', resumeLater: true })
    expect(await lineOf(rice)).toMatchObject({ state: 'to_resume', version: 1 })
    expect(await covers(session)).toBe(false)
  }))
})

describe('les lignes cochées (T19)', () => {
  it("cochée il y a une heure, puis le besoin monte : la liste redemande la différence (critère 46)",
    rolledBack(async () => {
      const rice = await addFood(owner, 'Riz')
      await sessionNeeding(rice, 500, 'g', 'menu', hoursAgo(48))
      await stock(rice, 300, 'g')
      await saveLine({ food: rice, label: 'Riz', taken: [{ amount: 300, unit: 'g' }], checkedAt: hoursAgo(1) })
      expect(await lineOf(rice)).toMatchObject({
        state: 'partly', to_buy: { g: 200 }, at_home: { g: 300 }, taken: [{ amount: 300, unit: 'g' }],
        checked_by: sam.userId,
      })
    }))

  it("une ligne cochée reste valable quand le besoin retombe", rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await stock(rice, 300, 'g')
    await saveLine({ food: rice, label: 'Riz', taken: [{ amount: 300, unit: 'g' }], checkedAt: hoursAgo(1) })
    expect(await list()).toEqual([expect.objectContaining({ food_id: rice, state: 'checked', to_buy: {}, needs: [] })])
  }))

  it('cochée il y a deux jours pour une session encore active : toujours prise', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await sessionNeeding(rice, 300, 'g', 'shopping', hoursAgo(72))
    await stock(rice, 300, 'g')
    await saveLine({ food: rice, label: 'Riz', taken: [{ amount: 300, unit: 'g' }], checkedAt: hoursAgo(48) })
    expect(await lineOf(rice)).toMatchObject({ state: 'checked', checked_by: sam.userId })
  }))

  it("cochée avant la session qui demande l'aliment, il y a deux jours : oubliée", rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    await sessionNeeding(rice, 300, 'g', 'menu', hoursAgo(24))
    await saveLine({ food: rice, label: 'Riz', taken: [{ amount: 300, unit: 'g' }], checkedAt: hoursAgo(48) })
    expect(await lineOf(rice)).toMatchObject({ state: 'to_buy', to_buy: { g: 300 }, taken: null, checked_by: null })
  }))

  it("cochée il y a 3 h pour une session rangée depuis : la session ouverte après la redemande", rolledBack(async () => {
    const tomato = await addFood(owner, 'Tomate')
    const { session } = await sessionNeeding(tomato, 400, 'g', 'stored', hoursAgo(5))
    await owner.query('update public.cook_session set ended_at = $2 where id = $1', [session, hoursAgo(2)])
    await saveLine({ food: tomato, label: 'Tomate', taken: [{ amount: 400, unit: 'g' }], checkedAt: hoursAgo(3) })
    await sessionNeeding(tomato, 300, 'g', 'menu', hoursAgo(1))
    expect(await lineOf(tomato)).toMatchObject({ state: 'to_buy', to_buy: { g: 300 }, taken: null, checked_by: null })
  }))

  it('une session ouverte avant la coche la garde, même si une autre ouverte après demande aussi l’aliment',
    rolledBack(async () => {
      const rice = await addFood(owner, 'Riz')
      await sessionNeeding(rice, 300, 'g', 'shopping', hoursAgo(5))
      await stock(rice, 300, 'g')
      await saveLine({ food: rice, label: 'Riz', taken: [{ amount: 300, unit: 'g' }], checkedAt: hoursAgo(3) })
      await sessionNeeding(rice, 200, 'g', 'menu', hoursAgo(1))
      expect(await lineOf(rice)).toMatchObject({ state: 'partly', to_buy: { g: 200 },
        taken: [{ amount: 300, unit: 'g' }], checked_by: sam.userId })
    }))

  // Vérification finale du 18/12 : les courses d'une nouvelle session reprenaient les coches d'une session « Prête »
  // (« coché par Sam » sur une case vide, l'ail déjà acheté compté pris).
  it.each<[string, number, Quantities, string]>([
    ['à acheter', 300, { g: 200 }, 'to_buy'], ['déjà chez toi', 500, {}, 'at_home'],
  ])('cochée pour une session aux courses finies : une session aux courses ouverte après ne la reprend pas (%s)',
    (_, held, toBuy, state) => rolledBack(async () => {
      const rice = await addFood(owner, 'Riz')
      await sessionNeeding(rice, 300, 'g', 'ready', hoursAgo(5))
      await stock(rice, held, 'g')
      await saveLine({ food: rice, label: 'Riz', taken: [{ amount: 300, unit: 'g' }], checkedAt: hoursAgo(3) })
      await sessionNeeding(rice, 200, 'g', 'menu', hoursAgo(1))
      expect(await lineOf(rice)).toMatchObject({ state, to_buy: toBuy, taken: null, checked_by: null })
    })())

  it.each<[SessionState, number, boolean]>([
    ['stored', 10, true], ['stopped', 10, true], ['cancelled', 10, true], ['stored', 30, false],
  ])('une session %s il y a %d h garde sa ligne cochée : %s', (state, hours, visible) => rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const { session } = await sessionNeeding(rice, 300, 'g', state, hoursAgo(72))
    await owner.query('update public.cook_session set ended_at = $2 where id = $1', [session, hoursAgo(hours)])
    await saveLine({ food: rice, label: 'Riz', taken: [{ amount: 300, unit: 'g' }], checkedAt: hoursAgo(48) })
    expect((await list()).map(line => [line.food_id, line.state])).toEqual(visible ? [[rice, 'checked']] : [])
  })())

  it("une session finie qui ne demandait pas l'aliment ne garde pas la ligne", rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const leek = await addFood(owner, 'Poireau')
    const { session } = await sessionNeeding(leek, 2, null, 'stored', hoursAgo(72))
    await owner.query('update public.cook_session set ended_at = $2 where id = $1', [session, hoursAgo(10)])
    await saveLine({ food: rice, label: 'Riz', taken: [{ amount: 300, unit: 'g' }], checkedAt: hoursAgo(48) })
    expect(await list()).toEqual([])
  }))

  it.each<[number, boolean]>([[23, true], [25, false]])(
    'une ligne détachée cochée il y a %d h est visible : %s', (hours, visible) => rolledBack(async () => {
      await saveLine({ label: 'sopalin', detached: true, taken: [{ amount: 1, unit: 'piece' }],
        checkedAt: hoursAgo(hours) })
      expect((await list()).map(line => line.state)).toEqual(visible ? ['checked'] : [])
    })())
})

// Vérification finale du 16/12/2026 : la liste disait « Oeuf », « Levure chimique ou Poudre à lever », « Beurre à
// 82% MG ». Un nom d'un mot et son synonyme d'un mot (« Citron ou Lime ») ne gardent que le premier ; une
// alternative qui ne change qu'un mot (« Riz thaï ou basmati ») ne dit pas le même aliment, elle reste. Un nom
// d'un mot suivi d'un nom à complément (« Tahin ou Purée de sésame ») est son synonyme ; un nom suivi d'un
// qualificatif (« Crêpe ou Galette complète ») ne l'est peut-être pas, il reste.
describe('le nom de tous les jours d’un aliment', () => {
  it.each([
    ['Courgette, pulpe et peau, crue', 'Courgette'],
    ['Oeuf, cru', 'Œuf'],
    ['Coeur, boeuf, cru', 'Cœur'],
    ['Moelle osseuse, boeuf, crue', 'Moelle osseuse'],
    ['Levure chimique ou Poudre à lever', 'Levure chimique'],
    ['Lait de coco ou Crème de coco', 'Lait de coco'],
    ['Citron ou Lime, pulpe, cru', 'Citron'],
    ['Beurre à 82% MG, doux', 'Beurre'],
    ['Lait à 1,2% de matière grasse, UHT', 'Lait'],
    ['Matière grasse mélangée (végétale et laitière) à 50-63% MG', 'Matière grasse mélangée'],
    ['Farine de blé tendre ou froment T55 (pour pains)', 'Farine'],
    ['Crêpe ou Galette complète (oeuf, jambon, fromage), préemballée', 'Crêpe ou Galette complète'],
    ['Riz thaï ou basmati, cru', 'Riz thaï ou basmati'],
    ['Huile ou graisse de coco (coprah), raffinée', 'Huile ou graisse de coco'],
    ['Chocolat noir à moins de 70% de cacao, à croquer, tablette', 'Chocolat noir'],
    ['Chocolat noir à 40% de cacao minimum, à pâtisser, tablette', 'Chocolat noir'],
    ['Chocolat noir à 70% cacao minimum, extra, dégustation, tablette', 'Chocolat noir'],
    // Vérification du 17/12 : des mots de la table que le magasin ne dit pas.
    ['Pâtes sèches standard, crues', 'Pâtes sèches'],
    ['Crème de lait, 30% MG, épaisse, rayon frais', 'Crème'],
    ['Crème de lait, 15 à 20% MG, légère, fluide, rayon frais, bio', 'Crème bio'],
    ['Crème de lait ou spécialité à base de crème légère, teneur en matière grasse inconnue',
      'Crème de lait ou spécialité à base de crème légère'],
    // Vérification du 17/12, menu de 40 parts : « Chocolat noir à moins de 70% de cacao », « Tahin ou Purée de
    // sésame », « Farine de blé tendre ou froment », « Sucre blanc », « Huile d'olive vierge extra ».
    ['Farine de blé tendre ou froment avec levure incorporée', 'Farine avec levure incorporée'],
    ['Sucre blanc', 'Sucre'],
    ['Sucre roux', 'Sucre roux'],
    ["Huile d'olive vierge extra", "Huile d'olive"],
    ['Tahin ou Purée de sésame', 'Tahin'],
    ['Tapioca ou Perles du Japon, cru', 'Tapioca'],
    ['Taboulé ou Salade de couscous au poulet, préemballé', 'Taboulé au poulet'],
    ['Crêpe ou Galette fourrée béchamel jambon, préemballée', 'Crêpe ou Galette fourrée béchamel jambon'],
    ['(sans nom)', '(sans nom)'],
    // Ce qui se dit en l'achetant reste (0884) : la ligne remplacée par la table des voisins change de nom.
    ['Oignon, surgelé, cru', 'Oignon surgelé'],
    ['Poulet, filet, sans peau, cru, bio', 'Poulet bio'],
    ['Poulet, entier, label rouge, cru', 'Poulet label rouge'],
    ['Oeuf, cru, bio', 'Œuf bio'],
    ['Beurre à 82% MG, doux, bio', 'Beurre bio'],
    ['Haricots verts (extra-fins), surgelés, crus', 'Haricots verts surgelés'],
    // Vérification du 18/12 : la table des voisins échange aussi le sec et le cuit, à leur rendement ; le cuit le
    // dit, accordé comme le référentiel l'écrit. Ni « précuit », ni « pré-cuite », ni « pour cuisson », ni un « cuit »
    // accordé à un autre nom (« viande cuite »).
    ["Lentille verte, bouillie/cuite à l'eau", 'Lentille verte cuite'],
    ['Lentille verte, sèche', 'Lentille verte'],
    ['Riz blanc, cuit, non salé', 'Riz blanc cuit'],
    // Vérification finale du 18/12 : « Pâtes sèches cuites » se contredisait ; « sec » qui fait partie du nom reste.
    ['Pâtes sèches standard, cuites, non salées', 'Pâtes cuites'],
    ['Pâtes sèches, aux oeufs, cuites, non salées', 'Pâtes cuites'],
    ['Légume sec, cuit (aliment moyen)', 'Légume sec cuit'],
    ['Paupiette de veau, préemballée,  cuite au four', 'Paupiette de veau cuite'],
    ['Palet ou galette de légumes, préfrit, surgelé, cuit', 'Palet ou galette de légumes surgelé cuit'],
    ["Petits pois, bouillis/cuits à l'eau", 'Petits pois cuits'],
    ['Lapin, viande cuite', 'Lapin'],
    ['Blé dur précuit, entier, cru', 'Blé dur précuit'],
    ['Macédoine de légumes, surgelée, pré-cuite (à recuire)', 'Macédoine de légumes surgelée'],
    ['Frites de pommes de terre, surgelées, préfrites, pour cuisson rôtie/ au four',
      'Frites de pommes de terre surgelées'],
    // Vérification finale du 18/12 : « ou spécialité laitière », « ou assimilé » disent « ou un équivalent ».
    ['Yaourt ou spécialité laitière nature (aliment moyen)', 'Yaourt nature'],
    ['Yaourt ou spécialité laitière aux fruits (aliment moyen)', 'Yaourt aux fruits'],
    ['Fromage blanc ou spécialité laitière, aux fruits, sucré, 0% MG', 'Fromage blanc'],
    ['Lait fermenté ou spécialité laitière type yaourt, nature, au bifidus', 'Lait fermenté'],
    ['Beurre ou assimilé allégé (léger ou à teneur reduite en matière grasse), doux (aliment moyen)', 'Beurre allégé'],
  ])('%s → %s', (name, everyday) => rolledBack(async () => {
    const { rows } = await owner.query('select private.cuisiner_nom_d_un_aliment($1) as name', [name])
    expect(rows[0].name).toBe(everyday)
  })())

  it('la liste dit le nom de tous les jours', rolledBack(async () => {
    const egg = await addFood(owner, 'Oeuf, cru')
    await sessionNeeding(egg, 4, null)
    expect(await lineOf(egg)).toMatchObject({ label: 'Œuf' })
  }))
})

describe('les rayons', () => {
  it.each<[string | null, string | null, string]>([
    ['fruits, légumes, légumineuses et oléagineux', 'légumes', 'produce'],
    ['fruits, légumes, légumineuses et oléagineux', 'légumineuses', 'dry_savory'],
    ['viandes, œufs, poissons et assimilés', 'viandes crues', 'butcher_fish'],
    ['viandes, œufs, poissons et assimilés', 'charcuteries et assimilés', 'chilled'],
    ['produits laitiers et assimilés', 'fromages et assimilés', 'chilled'],
    ['glaces et sorbets', 'glaces', 'frozen'],
    ['produits céréaliers', 'pâtes, riz et céréales', 'dry_savory'],
    ['produits sucrés', 'confitures et assimilés', 'dry_sweet'],
    ['eaux et autres boissons', 'eaux', 'drinks'],
    [null, null, 'other'],
  ])('%s, %s : %s', (group, subgroup, aisle) => rolledBack(async () => {
    const food = await addFood(owner, 'Un aliment', subgroup, group)
    await sessionNeeding(food, 300, 'g')
    expect(await lineOf(food)).toMatchObject({ aisle })
  })())

  it.each<[string, string, string, string]>([
    ['Petits pois, surgelés, crus', 'fruits, légumes, légumineuses et oléagineux', 'légumes', 'frozen'],
    ['Thym, séché', 'aides culinaires et ingrédients divers', 'herbes', 'dry_savory'],
    ['Thym, frais', 'aides culinaires et ingrédients divers', 'herbes', 'produce'],
    // Vérification finale du 16/12/2026 : le maïs en boîte était rangé aux fruits et légumes, puis au frigo.
    ['Maïs doux, appertisé, égoutté', 'fruits, légumes, légumineuses et oléagineux', 'légumes', 'dry_savory'],
    ['Thon, au naturel, appertisé, égoutté', 'viandes, œufs, poissons et assimilés',
      'produits à base de poissons et produits de la mer', 'dry_savory'],
    ['Pêche au sirop léger, appertisée, égouttée', 'fruits, légumes, légumineuses et oléagineux', 'fruits',
      'dry_sweet'],
    ['Crème dessert à la vanille, appertisée', 'produits laitiers et assimilés',
      'produits laitiers frais et assimilés', 'dry_sweet'],
    ['Anchois, filets à l\'huile, semi-conserve, égoutté', 'viandes, œufs, poissons et assimilés',
      'produits à base de poissons et produits de la mer', 'chilled'],
    ['Crème dessert, rayon frais ou appertisée (aliment moyen)', 'produits laitiers et assimilés',
      'produits laitiers frais et assimilés', 'chilled'],
    // Vérification finale du 18/12/2026 : CIQUAL range le lait et la crème de coco parmi les boissons ; ils se vendent
    // à l'épicerie, près des conserves. La boisson et l'eau de coco restent aux boissons.
    ['Lait de coco ou Crème de coco', 'eaux et autres boissons', 'boissons sans alcool', 'dry_savory'],
    ['Boisson à la noix de coco, nature, préemballée', 'eaux et autres boissons', 'boissons sans alcool', 'drinks'],
    ['Eau de coco', 'eaux et autres boissons', 'boissons sans alcool', 'drinks'],
    // Vérification finale du 18/12 : les pâtes cuites, voisines des pâtes sèches, étaient rangées à côté d'elles.
    // Le riz cuit (en sachet) et les lentilles cuites (en boîte) restent à l'épicerie.
    ['Pâtes sèches standard, cuites, non salées', 'produits céréaliers', 'pâtes, riz et céréales', 'chilled'],
    ["Pâtes, sans gluten, à base de riz et maïs, cuites à l'eau, non salées", 'produits céréaliers',
      'pâtes, riz et céréales', 'chilled'],
    ['Pâtes sèches standard, crues', 'produits céréaliers', 'pâtes, riz et céréales', 'dry_savory'],
    ['Riz blanc, cuit, non salé', 'produits céréaliers', 'pâtes, riz et céréales', 'dry_savory'],
  ])('%s : %s, %s → %s', (name, group, subgroup, aisle) => rolledBack(async () => {
    const food = await addFood(owner, name, subgroup, group)
    const recipe = await addRecipe(owner, sam.householdId, [{ food, qty: 1, unit: 'bouquet', grams: 30 }])
    await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4 }])
    expect(await lineOf(food)).toMatchObject({ aisle })
  })())

  it('le rayon gardé sur la ligne prime', rolledBack(async () => {
    const peas = await addFood(owner, 'Petits pois', 'légumes', 'fruits, légumes, légumineuses et oléagineux')
    await sessionNeeding(peas, 300, 'g')
    await saveLine({ food: peas, label: 'Petits pois', aisle: 'frozen' })
    expect(await lineOf(peas)).toMatchObject({ aisle: 'frozen', label: 'Petits pois' })
  }))
})

describe('la session couverte (critère 27)', () => {
  it('un menu couvert par le placard : la session devient prête sans courses', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const { session } = await sessionNeeding(rice, 300, 'g')
    await stock(rice, 1, 'kg')
    await owner.query('update public.cook_session set menu_validated_at = now() where id = $1', [session])
    await owner.query('select private.cuisiner_recalcule_l_etat($1)', [session])
    const { rows } = await owner.query('select state from public.cook_session where id = $1', [session])
    expect(rows[0].state).toBe('ready')
  }))

  it("un article qui manque : la session n'est pas couverte", rolledBack(async () => {
    const rice = await addFood(owner, 'Riz')
    const onion = await addFood(owner, 'Oignon')
    const recipe = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' }, { food: onion, qty: 1 }])
    const session = await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4 }])
    await stock(rice, 300, 'g')
    expect(await covers(session)).toBe(false)
  }))

  it('une session qui ne demande rien est couverte', rolledBack(async () => {
    const salt = await addFood(owner, 'Sel', 'sels')
    const { session } = await sessionNeeding(salt, 1, 'pincée')
    expect(await covers(session)).toBe(true)
  }))
})

describe('le temps de calcul', () => {
  it('p95 de la liste sous 100 ms : 3 sessions, 60 lignes, 200 articles au placard', rolledBack(async () => {
    const foods = []
    for (let index = 0; index < 60; index++) foods.push(await addFood(owner, `Aliment ${index}`))
    for (let session = 0; session < 3; session++) {
      const recipe = await addRecipe(owner, sam.householdId,
        foods.slice(session * 20, session * 20 + 20).map(food => ({ food, qty: 250, unit: 'g' })))
      await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4 }], hoursAgo(session + 1))
    }
    for (let item = 0; item < 200; item++) await stock(foods[item % 60], 100, 'g')
    const durations = []
    for (let run = 0; run < 40; run++) {
      const start = performance.now()
      expect(await list()).toHaveLength(60)
      durations.push(performance.now() - start)
    }
    durations.sort((a, b) => a - b)
    expect(durations[Math.ceil(durations.length * 0.95) - 1]).toBeLessThan(100)
  }))
})

describe('les droits', () => {
  it.each([
    'private.cuisiner_liste(uuid)',
    'private.cuisiner_repartit(jsonb, jsonb, jsonb, jsonb, jsonb, jsonb)',
    'private.cuisiner_rayon(text, text, text)',
  ])('aucun rôle client n’exécute %s', signature => rolledBack(async () => {
    for (const role of ['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']) {
      const { rows } = await owner.query(`select has_function_privilege($1, $2, 'execute') as allowed`,
        [role, signature])
      expect(rows[0].allowed, role).toBe(false)
    }
  })())
})
