/**
 * Ce que la migration 0371 doit tenir : `private.cuisiner_besoins`, ce que chaque session active du foyer demande,
 * par aliment et par unité de la liste (`g`, `cl`, `piece`), avant le placard. Chaque cas joue dans une transaction
 * annulée : le banc ne laisse rien sur la pile partagée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

type State = 'menu' | 'shopping' | 'ready' | 'cooking' | 'paused' | 'to_store' | 'stored' | 'stopped' | 'cancelled'
type Ingredient = { food?: string | null; qty?: number | null; unit?: string | null; grams?: number | null;
  state?: string | null }
type Need = { session_id: string; rank: number; food_id: string; amount: number; unit: string; recipe_ids: string[] }

const PATH_FROM_MENU: Record<State, State[]> = {
  menu: [], shopping: ['shopping'], ready: ['ready'], cooking: ['ready', 'cooking'],
  paused: ['ready', 'cooking', 'paused'], to_store: ['ready', 'cooking', 'to_store'],
  stored: ['ready', 'cooking', 'to_store', 'stored'], stopped: ['ready', 'cooking', 'stopped'],
  cancelled: ['cancelled'],
}

let sam: Actor
let neighbour: Actor
let owner: pg.Client

async function addFood(name: string, subgroup: string | null = null) {
  const { rows } = await owner.query(
    `insert into public.food (source, source_code, name, ciqual_subgroup) values ('ciqual', $1, $2, $3) returning id`,
    [`banc-0371-${crypto.randomUUID()}`, name, subgroup])
  return rows[0].id as string
}

async function addRecipe(household: string | null, ingredients: Ingredient[], yieldServings: number | null = 4) {
  const { rows } = await owner.query(
    `insert into public.recipe (title, origin, owner_household_id, yield_servings, source_url)
     values ('Recette du banc 0371', $1, $2, $3, $4) returning id`,
    [household ? 'manuelle' : 'importee', household, yieldServings,
      household ? null : `https://exemple.test/banc-0371-${crypto.randomUUID()}`])
  const recipe = rows[0].id as string
  for (const [ordinal, line] of ingredients.entries())
    await owner.query(
      `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference, state)
       values ($1, $2, 'un ingrédient', $3, $4, $5, $6, $7)`,
      [recipe, ordinal, line.food ?? null, line.qty ?? null, line.unit ?? null, line.grams ?? null, line.state ?? null])
  return recipe
}

async function addSession(household: string, state: State, menu: { recipe: string; servings: number;
  dropped?: boolean }[], createdAt = new Date()) {
  const { rows } = await owner.query(
    `insert into public.cook_session (id, household_id, target_servings, created_on, created_at)
     values (gen_random_uuid(), $1, 4, current_date, $2) returning id`, [household, createdAt])
  const session = rows[0].id as string
  for (const [position, { recipe, servings, dropped }] of menu.entries())
    await owner.query(
      `insert into public.cook_session_recipe (session_id, recipe_id, servings, position, dropped_at)
       values ($1, $2, $3, $4, $5)`, [session, recipe, servings, position + 1, dropped ? new Date() : null])
  for (const next of PATH_FROM_MENU[state])
    await owner.query('update public.cook_session set state = $2 where id = $1', [session, next])
  return session
}

async function needs(household: string, hypothesis: unknown = null): Promise<Need[]> {
  const { rows } = await owner.query(
    `select session_id, rank, food_id, amount::float8 as amount, unit, recipe_ids
       from private.cuisiner_besoins($1, $2::jsonb) order by rank, food_id, unit`,
    [household, hypothesis === null ? null : JSON.stringify(hypothesis)])
  return rows.map(row => ({ ...row, recipe_ids: [...row.recipe_ids].sort() }))
}

/** Les besoins d'une session, réduits à (aliment, quantité, unité). */
async function needsOf(session: string, household = sam.householdId) {
  return (await needs(household)).filter(need => need.session_id === session)
    .map(({ food_id, amount, unit }) => ({ food_id, amount, unit }))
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
  sam = await makeActor('sam-besoins-0371')
  neighbour = await makeActor('voisin-besoins-0371')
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

describe("la quantité d'un ingrédient, à l'échelle des parts retenues", () => {
  it('les grammes suivent les parts retenues sur les parts de la recette', rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g', grams: 200 }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 6 }])
    expect(await needsOf(session)).toEqual([{ food_id: rice, amount: 300, unit: 'g' }])
  }))

  it("une recette sans parts connues compte telle qu'elle est écrite", rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }], null)
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 6 }])
    expect(await needsOf(session)).toEqual([{ food_id: rice, amount: 200, unit: 'g' }])
  }))

  it('un tiers de part reste exact au gramme', rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 100, unit: 'g' }], 3)
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 2 }])
    const [need] = await needsOf(session)
    expect(need.amount).toBeCloseTo(200 / 3, 10)
  }))

  it.each([
    ['mg', 5000, 5, 'g'],
    ['g', 300, 300, 'g'],
    ['kg', 1.5, 1500, 'g'],
    ['ml', 250, 25, 'cl'],
    ['cl', 20, 20, 'cl'],
    ['dl', 3, 30, 'cl'],
    ['l', 1.5, 150, 'cl'],
    [null, 3, 3, 'piece'],
    ['u', 2, 2, 'piece'],
  ])("%s : %d s'écrit %d %s", (unit, qty, amount, listUnit) => rolledBack(async () => {
    const food = await addFood('Un aliment')
    const recipe = await addRecipe(sam.householdId, [{ food, qty, unit, grams: 999 }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
    expect(await needsOf(session)).toEqual([{ food_id: food, amount, unit: listUnit }])
  })())

  it('une mesure de cuisine ou un contenant pesés comptent leurs grammes', rolledBack(async () => {
    const cream = await addFood('Crème')
    const oil = await addFood('Huile')
    const recipe = await addRecipe(sam.householdId, [
      { food: cream, qty: 1, unit: 'pot', grams: 200 },
      { food: oil, qty: 2, unit: 'c. à soupe', grams: 27 },
    ])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 8 }])
    expect(await needsOf(session)).toEqual(expect.arrayContaining([
      { food_id: cream, amount: 400, unit: 'g' },
      { food_id: oil, amount: 54, unit: 'g' },
    ]))
    expect(await needsOf(session)).toHaveLength(2)
  }))

  it("un contenant sans poids connu compte ce qu'en dit la recette, en pièces", rolledBack(async () => {
    const cream = await addFood('Crème')
    const recipe = await addRecipe(sam.householdId, [{ food: cream, qty: 2, unit: 'pot' }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
    expect(await needsOf(session)).toEqual([{ food_id: cream, amount: 2, unit: 'piece' }])
  }))

  it('une quantité seule, sans unité ni nombre, compte ses grammes', rolledBack(async () => {
    const leek = await addFood('Poireau')
    const recipe = await addRecipe(sam.householdId, [{ food: leek, grams: 150 }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
    expect(await needsOf(session)).toEqual([{ food_id: leek, amount: 150, unit: 'g' }])
  }))
})

describe('ce qui ne demande rien', () => {
  it.each<[string, (foods: { salt: string; leek: string }) => Ingredient]>([
    ['un assaisonnement noté', ({ leek }) => ({ food: leek, qty: 1, unit: 'g', grams: 1, state: 'seasoning' })],
    ['une pincée', ({ leek }) => ({ food: leek, qty: 1, unit: 'pincée' })],
    ['une épice sans poids', ({ salt }) => ({ food: salt, qty: 1, unit: 'c. à café' })],
    ['une épice sans quantité', ({ salt }) => ({ food: salt })],
    ['un aliment sans quantité', ({ leek }) => ({ food: leek })],
    ['un aliment noté sans quantité', ({ leek }) => ({ food: leek, qty: 2, state: 'no_quantity' })],
    ['un ingrédient pas reconnu', () => ({ food: null, qty: 200, unit: 'g', grams: 200 })],
  ])('%s', (_, line) => rolledBack(async () => {
    const foods = { salt: await addFood('Sel', 'sels'), leek: await addFood('Poireau') }
    const recipe = await addRecipe(sam.householdId, [line(foods)])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
    expect(await needsOf(session)).toEqual([])
  })())

  it('une épice pesée est un besoin comme un autre', rolledBack(async () => {
    const cumin = await addFood('Cumin', 'épices')
    const recipe = await addRecipe(sam.householdId, [{ food: cumin, qty: 1, unit: 'c. à café', grams: 2 }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
    expect(await needsOf(session)).toEqual([{ food_id: cumin, amount: 2, unit: 'g' }])
  }))

  it('une recette retirée du menu', rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4, dropped: true }])
    expect(await needsOf(session)).toEqual([])
  }))

  it('une recette disparue, ou celle d’un autre foyer', rolledBack(async () => {
    const rice = await addFood('Riz')
    const foreign = await addRecipe(neighbour.householdId, [{ food: rice, qty: 200, unit: 'g' }])
    const session = await addSession(sam.householdId, 'menu', [
      { recipe: crypto.randomUUID(), servings: 4 },
      { recipe: foreign, servings: 4 },
    ])
    expect(await needsOf(session)).toEqual([])
  }))
})

describe('les sessions qui demandent, et leur rang', () => {
  it.each<State>(['stored', 'stopped', 'cancelled'])('une session %s ne demande plus rien', state => rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
    const session = await addSession(sam.householdId, state, [{ recipe, servings: 4 }])
    expect(await needsOf(session)).toEqual([])
  })())

  it.each<[State, number]>([['menu', 1], ['shopping', 1], ['ready', 1], ['cooking', 0], ['paused', 0], ['to_store', 0]])(
    'une session %s demande, au rang %d', (state, rank) => rolledBack(async () => {
      const rice = await addFood('Riz')
      const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
      const session = await addSession(sam.householdId, state, [{ recipe, servings: 4 }])
      expect((await needs(sam.householdId)).filter(need => need.session_id === session).map(need => need.rank))
        .toEqual([rank])
    })())

  it('la session en cuisine passe d’abord, puis les autres par ordre de création', rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
    const day = (n: number) => new Date(Date.UTC(2026, 10, n))
    await addSession(sam.householdId, 'stored', [{ recipe, servings: 4 }], day(0))
    const latest = await addSession(sam.householdId, 'shopping', [{ recipe, servings: 4 }], day(3))
    const oldest = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }], day(1))
    const cooking = await addSession(sam.householdId, 'cooking', [{ recipe, servings: 4 }], day(2))
    expect((await needs(sam.householdId)).map(need => [need.session_id, need.rank]))
      .toEqual([[cooking, 0], [oldest, 1], [latest, 2]])
  }))
})

describe("une ligne par session, aliment et unité", () => {
  it('deux recettes du même aliment s’additionnent, des unités différentes restent séparées', rolledBack(async () => {
    const zucchini = await addFood('Courgette')
    const gratin = await addRecipe(sam.householdId, [{ food: zucchini, qty: 200, unit: 'g' }])
    const curry = await addRecipe(sam.householdId, [{ food: zucchini, qty: 100, unit: 'g' }])
    const soup = await addRecipe(sam.householdId, [{ food: zucchini, qty: 2 }])
    const session = await addSession(sam.householdId, 'menu', [
      { recipe: gratin, servings: 4 }, { recipe: curry, servings: 8 }, { recipe: soup, servings: 4 }])
    expect(await needs(sam.householdId)).toEqual([
      { session_id: session, rank: 1, food_id: zucchini, amount: 400, unit: 'g', recipe_ids: [curry, gratin].sort() },
      { session_id: session, rank: 1, food_id: zucchini, amount: 2, unit: 'piece', recipe_ids: [soup] },
    ])
  }))

  it('une recette du catalogue compte comme celle du foyer', rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(null, [{ food: rice, qty: 200, unit: 'g' }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
    expect(await needsOf(session)).toEqual([{ food_id: rice, amount: 200, unit: 'g' }])
  }))

  it("le foyer ne lit que ses sessions", rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(null, [{ food: rice, qty: 200, unit: 'g' }])
    const ours = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
    const theirs = await addSession(neighbour.householdId, 'menu', [{ recipe, servings: 2 }])
    expect((await needs(sam.householdId)).map(need => need.session_id)).toEqual([ours])
    expect((await needs(neighbour.householdId)).map(need => need.session_id)).toEqual([theirs])
  }))
})

describe('les remplacements et « On fait sans »', () => {
  async function substitute(session: string, recipe: string, from: string, to: string, amount: number, unit: string) {
    await owner.query(
      `insert into public.cook_substitution (session_id, recipe_id, from_food_id, to_food_id, to_amount, to_unit)
       values ($1, $2, $3, $4, $5, $6)`, [session, recipe, from, to, amount, unit])
  }
  const override = (session: string, food: string, mode: string) => owner.query(
    'insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, $3)', [session, food, mode])

  it('le remplaçant prend la place dans sa recette seulement, à la quantité proposée', rolledBack(async () => {
    const spinach = await addFood('Épinards')
    const frozen = await addFood('Épinards surgelés')
    const gratin = await addRecipe(sam.householdId, [
      { food: spinach, qty: 500, unit: 'g' }, { food: spinach, qty: 100, unit: 'g' }])
    const quiche = await addRecipe(sam.householdId, [{ food: spinach, qty: 200, unit: 'g' }])
    const session = await addSession(sam.householdId, 'shopping', [
      { recipe: gratin, servings: 8 }, { recipe: quiche, servings: 8 }])
    await substitute(session, gratin, spinach, frozen, 800, 'g')
    expect(await needs(sam.householdId)).toEqual(expect.arrayContaining([
      { session_id: session, rank: 1, food_id: spinach, amount: 400, unit: 'g', recipe_ids: [quiche] },
      { session_id: session, rank: 1, food_id: frozen, amount: 800, unit: 'g', recipe_ids: [gratin] },
    ]))
    expect(await needs(sam.householdId)).toHaveLength(2)
  }))

  it("un remplacement sans l'ingrédient dans la recette n'ajoute rien", rolledBack(async () => {
    const spinach = await addFood('Épinards')
    const frozen = await addFood('Épinards surgelés')
    const recipe = await addRecipe(sam.householdId, [{ food: spinach, qty: 500, unit: 'g' }])
    const session = await addSession(sam.householdId, 'shopping', [{ recipe, servings: 4 }])
    await substitute(session, crypto.randomUUID(), spinach, frozen, 800, 'g')
    await substitute(session, recipe, frozen, spinach, 1, 'piece')
    expect(await needsOf(session)).toEqual([{ food_id: spinach, amount: 500, unit: 'g' }])
  }))

  it('un remplaçant disparu rend l’ingrédient de la recette', rolledBack(async () => {
    const spinach = await addFood('Épinards')
    const recipe = await addRecipe(sam.householdId, [{ food: spinach, qty: 500, unit: 'g' }])
    const session = await addSession(sam.householdId, 'shopping', [{ recipe, servings: 4 }])
    await substitute(session, recipe, spinach, crypto.randomUUID(), 800, 'g')
    expect(await needsOf(session)).toEqual([{ food_id: spinach, amount: 500, unit: 'g' }])
  }))

  it('« On fait sans » retire l’aliment de la session, remplaçant compris ; pas « Je les ai » ni « Garde-les »',
    rolledBack(async () => {
      const spinach = await addFood('Épinards')
      const frozen = await addFood('Épinards surgelés')
      const rice = await addFood('Riz')
      const leek = await addFood('Poireau')
      const recipe = await addRecipe(sam.householdId, [
        { food: spinach, qty: 500, unit: 'g' }, { food: rice, qty: 200, unit: 'g' }, { food: leek, qty: 2 }])
      const session = await addSession(sam.householdId, 'shopping', [{ recipe, servings: 4 }])
      const other = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
      await substitute(session, recipe, spinach, frozen, 800, 'g')
      await override(session, frozen, 'without')
      await override(session, rice, 'have')
      await override(session, leek, 'kept')
      expect(await needsOf(session)).toEqual(expect.arrayContaining([
        { food_id: rice, amount: 200, unit: 'g' }, { food_id: leek, amount: 2, unit: 'piece' }]))
      expect(await needsOf(session)).toHaveLength(2)
      expect(await needsOf(other)).toHaveLength(3)
    }))
})

describe("l'hypothèse d'un menu proposé", () => {
  it('remplace les recettes de la session nommée, sans rien écrire', rolledBack(async () => {
    const rice = await addFood('Riz')
    const leek = await addFood('Poireau')
    const current = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
    const proposed = await addRecipe(null, [{ food: leek, qty: 2 }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe: current, servings: 4 }],
      new Date('2026-11-01T12:00:00Z'))
    const other = await addSession(sam.householdId, 'shopping', [{ recipe: current, servings: 2 }],
      new Date('2026-11-02T12:00:00Z'))
    const hypothesis = { session_id: session, recipes: [{ recipe_id: proposed, servings: 8 }] }
    expect(await needs(sam.householdId, hypothesis)).toEqual([
      { session_id: session, rank: 1, food_id: leek, amount: 4, unit: 'piece', recipe_ids: [proposed] },
      { session_id: other, rank: 2, food_id: rice, amount: 100, unit: 'g', recipe_ids: [current] },
    ])
    const { rows } = await owner.query(
      'select recipe_id, servings from public.cook_session_recipe where session_id = $1', [session])
    expect(rows).toEqual([{ recipe_id: current, servings: 4 }])
    expect(await needsOf(session)).toEqual([{ food_id: rice, amount: 200, unit: 'g' }])
  }))

  it('une hypothèse vide vide la session', rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe, servings: 4 }])
    expect(await needs(sam.householdId, { session_id: session, recipes: [] })).toEqual([])
  }))

  it.each([0, -2, 21])('%d parts proposées ne demandent rien, comme une recette retenue', servings => rolledBack(async () => {
    const rice = await addFood('Riz')
    const recipe = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
    const session = await addSession(sam.householdId, 'menu', [])
    expect(await needs(sam.householdId, { session_id: session, recipes: [{ recipe_id: recipe, servings }] }))
      .toEqual([])
  })())

  it("n'atteint ni la session ni les recettes privées d'un autre foyer", rolledBack(async () => {
    const rice = await addFood('Riz')
    const leek = await addFood('Poireau')
    const ours = await addRecipe(sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
    const theirs = await addRecipe(neighbour.householdId, [{ food: leek, qty: 2 }])
    const session = await addSession(sam.householdId, 'menu', [{ recipe: ours, servings: 4 }])
    const foreign = await addSession(neighbour.householdId, 'menu', [{ recipe: theirs, servings: 4 }])
    expect(await needs(sam.householdId, { session_id: foreign, recipes: [{ recipe_id: ours, servings: 4 }] }))
      .toEqual([{ session_id: session, rank: 1, food_id: rice, amount: 200, unit: 'g', recipe_ids: [ours] }])
    expect(await needs(sam.householdId, { session_id: session, recipes: [{ recipe_id: theirs, servings: 4 }] }))
      .toEqual([])
  }))
})

describe('les droits', () => {
  it('aucun rôle client ne lit les besoins', rolledBack(async () => {
    for (const role of ['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']) {
      const { rows } = await owner.query(
        `select has_function_privilege($1, 'private.cuisiner_besoins(uuid, jsonb)', 'execute') as allowed`, [role])
      expect(rows[0].allowed, role).toBe(false)
    }
  }))
})
