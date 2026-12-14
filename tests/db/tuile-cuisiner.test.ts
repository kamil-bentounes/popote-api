/**
 * Ce que la migration 0580 doit tenir : la tuile Cuisiner de l'accueil et ses deux choses à faire (plan Cuisiner,
 * voie session, S5b ; spec § 14). La tuile suit la bulle du monde Cuisiner (0344) : huit états dans le même ordre de
 * priorité, des codes et des nombres seuls ; seule « Nouvelle session » porte la mise en avant d'« Aujourd'hui ».
 * Les choses à faire de ce monde (une session à ranger depuis plus d'une heure, en pause depuis plus de 24 heures)
 * passent après celles du frigo. Rien d'un autre foyer.
 *
 * Les fonctions vivent dans `private` : une connexion en propriétaire les appelle à l'heure donnée. Le moment de
 * référence est le mercredi 10 mars 2027 à 19 h 30 (Paris = UTC+1), au dîner.
 */
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const NOW = '2027-03-10T18:30:00.000Z'
const DAY = '2027-03-10'
const at = (minutes: number) => new Date(Date.parse(NOW) + minutes * 60_000).toISOString()
const HOUR = 60
const DAY_IN_MINUTES = 24 * HOUR

type Path = 'menu' | 'shopping' | 'ready' | 'cooking' | 'paused' | 'to_store' | 'stored'
// Les états permis par la garde de 0330, de la naissance au menu jusqu'à `state`.
const PATHS: Record<Path, string[]> = {
  menu: [],
  shopping: ['shopping'],
  ready: ['ready'],
  cooking: ['ready', 'cooking'],
  paused: ['ready', 'cooking', 'paused'],
  to_store: ['ready', 'cooking', 'to_store'],
  stored: ['ready', 'cooking', 'to_store', 'stored'],
}

// `containers` : les barquettes du dressage de chaque recette retenue, cuite, comme les pose la fin de la cuisine.
type Options = { target?: number, servings?: number[], containers?: number[], foods?: string[], startedAt?: string,
  endedAt?: string }

let cook: Actor
let partner: Actor
let neighbour: Actor
let owner: pg.Client
const recipes: string[] = []
const foods: string[] = []

async function food() {
  const { rows } = await owner.query(
    `insert into public.food (source, source_code, name) values ('ciqual', $1, 'aliment du banc 0580') returning id`,
    [`banc-0580-${crypto.randomUUID()}`])
  foods.push(rows[0].id)
  return rows[0].id as string
}

/** Une session posée en direct, ses recettes retenues au menu, puis menée par des états permis jusqu'à `state`. */
async function session(state: Path, options: Options = {}, actor: Actor = cook) {
  const id = crypto.randomUUID()
  await owner.query(
    `insert into public.cook_session (id, household_id, target_servings, created_on) values ($1, $2, $3, '2027-03-01')`,
    [id, actor.householdId, options.target ?? 10])
  for (const [position, servings] of (options.servings ?? []).entries()) {
    const recipe = crypto.randomUUID()
    await owner.query(
      `insert into public.recipe (id, title, origin, owner_household_id, visibility, yield_servings)
       values ($1, 'banc 0580', 'manuelle', $2, 'privee', 4)`, [recipe, actor.householdId])
    recipes.push(recipe)
    for (const [ordinal, foodId] of (options.foods ?? []).entries()) {
      await owner.query(
        `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit)
         values ($1, $2, 'un ingrédient', $3, 200, 'g')`,
        [recipe, ordinal + 1, foodId])
    }
    await owner.query(
      `insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)
       values ($1, $2, 'banc 0580', $3, $4)`, [id, recipe, servings, position])
    const containers = options.containers?.[position]
    if (containers !== undefined) {
      await owner.query(
        `insert into public.cook_dressing_recipe (session_id, recipe_id, cooked, containers, snapshot)
         values ($1, $2, true, $3, '{}')`, [id, recipe, containers])
    }
  }
  for (const next of PATHS[state]) {
    await owner.query('update public.cook_session set state = $2 where id = $1', [id, next])
  }
  await owner.query('update public.cook_session set started_at = $2, ended_at = $3 where id = $1',
    [id, options.startedAt ?? null, options.endedAt ?? null])
  return id
}

async function step(session: string, stepId: string, state: 'todo' | 'done') {
  await owner.query(
    `insert into public.cook_step_state (session_id, step_id, recipe_ids, origin_step_ids, rank, label_code, nature,
                                         duration_min, state, done_at)
     values ($1, $2, array[gen_random_uuid()], array[$2], 1, 'cut', 'hands', 5, $3, case when $3 = 'done' then now() end)`,
    [session, stepId, state])
}

async function pause(session: string, from: string) {
  await owner.query('insert into public.cook_pause (session_id, from_at) values ($1, $2)', [session, from])
}

async function ringingTimer(session: string, endsAt: string) {
  await owner.query(
    `insert into public.cook_timer (session_id, kind, minutes, started_at, ends_at, state)
     values ($1, 'custom', 10, $2::timestamptz - interval '10 minutes', $2, 'running')`, [session, endsAt])
}

/** La tuile du foyer de `actor`, ses instants ramenés au format de `at` pour les comparer. */
async function tile(actor: Actor = cook, now = NOW) {
  const { rows: [{ tile }] } = await owner.query(
    `select private.etat_monde_cuisine($1, $2, $3, $4, 'diner') as tile`,
    [actor.userId, actor.householdId, now, DAY])
  return tile.since ? { ...tile, since: new Date(tile.since).toISOString() } : tile
}

/** La chose à faire de l'accueil pour `actor`, ses instants ramenés au format de `at`. */
async function chore(actor: Actor = cook, now = NOW) {
  const { rows: [{ chore }] } = await owner.query(
    `select private.chose_a_faire($1, $2, $3, $4, 'diner') as chore`, [actor.userId, actor.householdId, now, DAY])
  return chore?.since ? { ...chore, since: new Date(chore.since).toISOString() } : chore
}

beforeAll(async () => {
  cook = await makeActor('cuisinier-tuile-0580')
  partner = await makeActor('conjoint-tuile-0580')
  neighbour = await makeActor('voisin-tuile-0580')
  const { error } = await admin().from('user_profile')
    .update({ household_id: cook.householdId }).eq('id', partner.userId)
  expect(error, 'le conjoint doit rejoindre le foyer').toBeNull()
  partner = { ...partner, householdId: cook.householdId }
  owner = await connexion()
})

afterEach(async () => {
  await owner.query('delete from public.cook_session where household_id = any($1)',
    [[cook.householdId, neighbour.householdId]])
  await owner.query('delete from public.portion where household_id = $1', [cook.householdId])
  await owner.query('delete from public.stock_item where household_id = $1', [cook.householdId])
  await owner.query('delete from public.cycle where household_id = $1', [cook.householdId])
})

afterAll(async () => {
  await owner.query('delete from public.recipe where id = any($1)', [recipes])
  await owner.query('delete from public.food where id = any($1)', [foods])
  await owner.end()
})

describe('0580 · la tuile Cuisiner : les huit états de la bulle', () => {
  it('un minuteur qui sonne : « Dring ! », rien d\'autre', async () => {
    const kitchen = await session('cooking')
    await step(kitchen, 'a', 'todo')
    await ringingTimer(kitchen, at(-1))

    expect(await tile()).toEqual({ state: 'ringing' })
  })

  it('en cuisine : les étapes faites sur le total', async () => {
    const kitchen = await session('cooking')
    await step(kitchen, 'a', 'done')
    await step(kitchen, 'b', 'todo')

    expect(await tile()).toEqual({ state: 'cooking', done: 1, total: 2 })
  })

  it('à ranger : les barquettes du dressage et les minutes passées depuis la fin de la cuisine', async () => {
    await session('to_store', { servings: [6, 4], containers: [5, 3], endedAt: at(-75) })

    expect(await tile()).toEqual({ state: 'to_store', portions: 8, since_minutes: 75 })
  })

  it('à ranger sans fin notée : aucune durée inventée', async () => {
    await session('to_store', { servings: [6], containers: [4] })

    expect(await tile()).toEqual({ state: 'to_store', portions: 4, since_minutes: null })
  })

  it('en pause : depuis quand', async () => {
    const paused = await session('paused')
    await pause(paused, at(-20))

    expect(await tile()).toEqual({ state: 'paused', since: at(-20) })
  })

  it('prête : tout est là', async () => {
    await session('ready')

    expect(await tile()).toEqual({ state: 'ready' })
  })

  it('aux courses : les lignes de la liste qui restent à prendre, pas ce que couvre le placard', async () => {
    const [flour, egg] = await Promise.all([food(), food()])
    await session('shopping', { servings: [2], foods: [flour, egg] })
    await owner.query(
      `insert into public.stock_item (household_id, label, food_id, quantity, unit, location, source)
       values ($1, 'au placard', $2, 1000, 'g', 'placard', 'manuel')`, [cook.householdId, egg])

    expect(await tile()).toEqual({ state: 'shopping', to_buy: 1 })
  })

  it('un menu à finir : les parts retenues et la cible', async () => {
    await session('menu', { target: 10, servings: [4] })

    expect(await tile()).toEqual({ state: 'menu', servings: 4, target: 10 })
  })

  it('rien d\'ouvert : « Nouvelle session », seule à porter la mise en avant et le jour proposé', async () => {
    await session('stored')

    expect(await tile()).toEqual({ state: 'new_session', highlight: true, suggested_day: '2027-03-14' })
  })
})

describe('0580 · la tuile Cuisiner : l\'ordre et le foyer', () => {
  it('suit la priorité de la bulle : la cuisine avant un menu, un minuteur avant la cuisine', async () => {
    await session('menu', { servings: [4] })
    const kitchen = await session('cooking')
    await step(kitchen, 'a', 'todo')

    expect(await tile()).toMatchObject({ state: 'cooking' })
    await ringingTimer(kitchen, at(0))
    expect(await tile()).toEqual({ state: 'ringing' })
    expect(await tile(cook, at(-1))).toMatchObject({ state: 'cooking' })
  })

  it('ne met rien en avant tant qu\'une session est ouverte, même sans aucun repas prévu', async () => {
    await session('menu', { servings: [4] })

    expect(await tile()).not.toHaveProperty('highlight')
  })

  it('se lit pareil pour chaque membre du foyer, et rien d\'un autre foyer', async () => {
    await session('ready')
    const elsewhere = await session('cooking', {}, neighbour)
    await ringingTimer(elsewhere, at(-1))

    expect(await tile(partner)).toEqual({ state: 'ready' })
    expect(await tile(neighbour)).toEqual({ state: 'ringing' })
    await owner.query('delete from public.cook_session where household_id = $1', [cook.householdId])
    expect(await tile()).toMatchObject({ state: 'new_session' })
  })

  it('propose le jour de semaine, à Paris, de la dernière cuisine lancée, dans ce monde ou dans l\'ancien', async () => {
    // Jeudi 4 mars à 0 h 30 à Paris, mercredi 3 en UTC.
    await session('stored', { startedAt: '2027-03-03T23:30:00Z' })
    await session('stored', { startedAt: '2027-02-27T10:00:00Z' })
    await owner.query(
      `insert into public.cycle (household_id, week_of, state, cook_at) values ($1, '2027-03-01', 'cloture', $2)`,
      [cook.householdId, '2027-03-01T18:00:00+01:00'])

    expect(await tile()).toMatchObject({ state: 'new_session', suggested_day: '2027-03-11' })
  })
})

describe('0580 · les choses à faire de Cuisiner, après celles du frigo', () => {
  it('une session à ranger depuis plus d\'une heure : ses barquettes, depuis quand', async () => {
    const storing = await session('to_store', { servings: [6, 4], containers: [5, 3], endedAt: at(-HOUR - 1) })

    expect(await chore()).toEqual({ kind: 'to_store', session_id: storing, portions: 8, since: at(-HOUR - 1) })
    expect(await chore(partner)).toMatchObject({ kind: 'to_store', session_id: storing })
  })

  it('pas avant l\'heure, ni sans fin notée', async () => {
    await session('to_store', { servings: [6], endedAt: at(-HOUR) })
    expect(await chore()).toBeNull()

    await owner.query('update public.cook_session set ended_at = null where household_id = $1', [cook.householdId])
    expect(await chore()).toBeNull()
  })

  it('une session en pause depuis plus de 24 heures, depuis quand ; pas avant', async () => {
    const paused = await session('paused')
    await pause(paused, at(-DAY_IN_MINUTES))
    expect(await chore()).toBeNull()

    expect(await chore(cook, at(1))).toEqual({ kind: 'paused', session_id: paused, since: at(-DAY_IN_MINUTES) })
  })

  it('une pause finie ne compte pas, seule la pause en cours', async () => {
    const paused = await session('paused')
    await owner.query('insert into public.cook_pause (session_id, from_at, to_at) values ($1, $2, $3)',
      [paused, at(-3 * DAY_IN_MINUTES), at(-2 * DAY_IN_MINUTES)])
    await pause(paused, at(-HOUR))

    expect(await chore()).toBeNull()
  })

  it('passe après une chose du frigo', async () => {
    await session('to_store', { servings: [6], endedAt: at(-2 * HOUR) })
    await owner.query(
      `insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state,
                                   expires_at)
       values ($1, 'Chili con carne', 340, 480, 31, 5, 40, 15, 'frigo', 'au_frais', $2)`,
      [cook.householdId, at(-3 * DAY_IN_MINUTES)])

    expect(await chore()).toMatchObject({ kind: 'discard' })
  })

  it('ne dit rien d\'un autre foyer', async () => {
    await session('to_store', { servings: [6], endedAt: at(-2 * HOUR) }, neighbour)

    expect(await chore()).toBeNull()
  })
})
