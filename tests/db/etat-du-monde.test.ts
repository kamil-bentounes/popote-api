/**
 * Ce que la migration 0344 doit tenir : l'entrée du monde Cuisiner en une lecture (spec § 5, K1). Les sessions
 * ouvertes du foyer, la situation de la bulle (huit, dans l'ordre de priorité, codes seuls) et les minuteurs qui
 * sonnent. Le calcul se lit à l'heure donnée par `private.cuisiner_etat` ; le client n'a que `public.cuisiner_etat()`,
 * son foyer à l'heure de la base. Rien d'un autre foyer ; la lecture n'écrit rien.
 */
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { commeLui, connexion } from './helpers/pg'

const NOW = '2026-12-13T18:00:00.000Z'
const at = (minutes: number) => new Date(Date.parse(NOW) + minutes * 60_000).toISOString()

type Path = 'menu' | 'shopping' | 'ready' | 'cooking' | 'paused' | 'to_store' | 'stored' | 'stopped' | 'cancelled'
// Les états permis par la garde de 0330, de la naissance au menu jusqu'à `state`.
const PATHS: Record<Path, string[]> = {
  menu: [],
  shopping: ['shopping'],
  ready: ['ready'],
  cooking: ['ready', 'cooking'],
  paused: ['ready', 'cooking', 'paused'],
  to_store: ['ready', 'cooking', 'to_store'],
  stored: ['ready', 'cooking', 'to_store', 'stored'],
  stopped: ['ready', 'cooking', 'stopped'],
  cancelled: ['cancelled'],
}

type Options = { id?: string, target?: number, day?: string | null, createdAt?: string, activity?: string,
  recipes?: { id?: string, servings: number, pictured?: boolean, dropped?: boolean, foods?: (string | null)[] }[] }

let cook: Actor
let partner: Actor
let neighbour: Actor
let owner: pg.Client
const recipes: string[] = []
const foods: string[] = []

/** L'état du foyer de `actor` à l'heure `now`, ses heures ramenées au format de `at` pour les comparer. */
async function read(actor: Actor = cook, now = NOW) {
  const { rows: [{ state }] } = await owner.query('select private.cuisiner_etat($1, $2) as state',
    [actor.householdId, now])
  const iso = (value: string) => new Date(value).toISOString()
  return {
    ...state,
    sessions: state.sessions.map((card: { created_at: string }) => ({ ...card, created_at: iso(card.created_at) })),
    bubble: state.bubble.since ? { ...state.bubble, since: iso(state.bubble.since) } : state.bubble,
    ringing: state.ringing.map((timer: { ends_at: string }) => ({ ...timer, ends_at: iso(timer.ends_at) })),
  }
}

async function food() {
  const { rows } = await owner.query(
    `insert into public.food (source, source_code, name) values ('ciqual', $1, 'aliment du banc 0344') returning id`,
    [`banc-0344-${crypto.randomUUID()}`])
  foods.push(rows[0].id)
  return rows[0].id as string
}

async function recipe(household: string, pictured: boolean, foodIds: (string | null)[], id = crypto.randomUUID()) {
  await owner.query(
    `insert into public.recipe (id, title, origin, owner_household_id, visibility, yield_servings)
     values ($1, 'banc 0344', 'manuelle', $2, 'privee', 4)`, [id, household])
  recipes.push(id)
  if (pictured) {
    // `tg_recipe_photo` réserve la photo à la connexion du service : la fixture contourne le déclencheur.
    await owner.query('begin')
    await owner.query('set local session_replication_role = replica')
    await owner.query(`update public.recipe set image_url = 'https://exemple.test/plat.jpg' where id = $1`, [id])
    await owner.query('commit')
  }
  for (const [ordinal, foodId] of foodIds.entries()) {
    await owner.query(
      `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit)
       values ($1, $2, 'un ingrédient', $3, 200, 'g')`,
      [id, ordinal + 1, foodId])
  }
  return id
}

/** Le placard du foyer de `actor` : de quoi couvrir ce que demande la liste de `foodId`. */
async function pantry(foodId: string, actor: Actor = cook) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location, source)
     values ($1, 'au placard', $2, 1000, 'g', 'placard', 'manuel')`, [actor.householdId, foodId])
}

/** Le dressage posé à la fin de la cuisine, ses barquettes changées par la personne qui range. */
async function dressing(session: string, lines: { recipe: string, cooked: boolean, containers: number }[]) {
  for (const line of lines) {
    await owner.query(
      `insert into public.cook_dressing_recipe (session_id, recipe_id, cooked, containers, snapshot)
       values ($1, $2, $3, $4, '{}')`, [session, line.recipe, line.cooked, line.containers])
  }
}

/** Une session posée en direct, ses recettes retenues au menu, puis menée par des états permis jusqu'à `state`. */
async function session(state: Path, options: Options = {}, actor: Actor = cook) {
  const id = options.id ?? crypto.randomUUID()
  await owner.query(
    `insert into public.cook_session (id, household_id, target_servings, day, created_on, created_at)
     values ($1, $2, $3, $4, '2026-12-01', coalesce($5::timestamptz, now()))`,
    [id, actor.householdId, options.target ?? 10, options.day ?? null, options.createdAt ?? null])
  const retained: string[] = []
  for (const [position, line] of (options.recipes ?? []).entries()) {
    const recipeId = await recipe(actor.householdId, line.pictured ?? false, line.foods ?? [], line.id)
    await owner.query(
      `insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position, dropped_at)
       values ($1, $2, 'banc 0344', $3, $4, case when $5 then now() end)`,
      [id, recipeId, line.servings, position, line.dropped ?? false])
    retained.push(recipeId)
  }
  for (const next of PATHS[state]) {
    await owner.query('update public.cook_session set state = $2 where id = $1', [id, next])
  }
  await owner.query('update public.cook_session set last_activity_at = $2 where id = $1', [id, options.activity ?? NOW])
  return { id, recipes: retained }
}

async function step(session: string, stepId: string, state: 'todo' | 'done' | 'skipped' | 'dropped') {
  await owner.query(
    `insert into public.cook_step_state (session_id, step_id, recipe_ids, origin_step_ids, rank, label_code, nature,
                                         duration_min, state, done_at)
     values ($1, $2, array[gen_random_uuid()], array[$2], 1, 'cut', 'hands', 5, $3, case when $3 = 'done' then now() end)`,
    [session, stepId, state])
}

async function timer(session: string, endsAt: string, state: 'running' | 'done' | 'cancelled' = 'running',
  columns: { stepId?: string, labelCode?: string, appliance?: string, recipeIds?: string[] } = {}) {
  const { rows } = await owner.query(
    `insert into public.cook_timer (session_id, step_id, kind, label_code, minutes, started_at, ends_at, state, done_at,
                                    appliance, recipe_ids)
     values ($1, $2, case when $2::text is null then 'custom' else 'step' end, $3, 10, $4::timestamptz - interval '10 minutes',
             $4, $5, case when $5 = 'done' then $4::timestamptz end, $6, $7) returning id`,
    [session, columns.stepId ?? null, columns.labelCode ?? null, endsAt, state, columns.appliance ?? null,
      columns.recipeIds ?? []])
  return rows[0].id as string
}

beforeAll(async () => {
  cook = await makeActor('cuisinier-etat-0344')
  partner = await makeActor('conjoint-etat-0344')
  neighbour = await makeActor('voisin-etat-0344')
  const { error } = await admin().from('user_profile')
    .update({ household_id: cook.householdId }).eq('id', partner.userId)
  expect(error, 'le conjoint doit rejoindre le foyer').toBeNull()
  owner = await connexion()
})

afterEach(async () => {
  await owner.query('delete from public.cook_session where household_id = any($1)',
    [[cook.householdId, neighbour.householdId]])
  await owner.query('delete from public.stock_item where household_id = $1', [cook.householdId])
})

afterAll(async () => {
  await owner.query('delete from public.recipe where id = any($1)', [recipes])
  await owner.query('delete from public.food where id = any($1)', [foods])
  await owner.end()
})

describe('0344 · la lecture du client', () => {
  it('rend le foyer de l\'appelant, à chacun de ses membres, et rien d\'un autre foyer', async () => {
    const menu = await session('menu')
    await session('ready', {}, neighbour)

    for (const member of [cook, partner]) {
      const { data, error } = await member.client.rpc('cuisiner_etat')
      expect(error).toBeNull()
      expect(data.sessions.map((card: { id: string }) => card.id)).toEqual([menu.id])
    }
  })

  it('fait sonner un minuteur à l\'heure de la base', async () => {
    const kitchen = await session('cooking')
    const { rows: [{ now }] } = await owner.query('select public.maintenant() as now')
    const ringing = await timer(kitchen.id, new Date(now.getTime() - 1000).toISOString())
    await timer(kitchen.id, new Date(now.getTime() + 60 * 60_000).toISOString())

    const { data, error } = await cook.client.rpc('cuisiner_etat')

    expect(error).toBeNull()
    expect(data.ringing.map((timer: { id: string }) => timer.id)).toEqual([ringing])
  })

  it('ne laisse pas le client choisir le foyer ni l\'heure', async () => {
    const { error } = await cook.client.rpc('cuisiner_etat', { p_household: neighbour.householdId, p_now: NOW })

    expect(error?.code).toBe('PGRST202')
  })
})

describe('0344 · les sessions ouvertes', () => {
  it('sans session, rien à montrer et la bulle propose d\'en ouvrir une', async () => {
    expect(await read()).toEqual({ sessions: [], bubble: { situation: 'nothing' }, ringing: [] })
  })

  it('rend chaque session ouverte en carte : ses parts, sa naissance, ses recettes en vignettes, dans l\'ordre du menu',
    async () => {
      // Les identifiants à rebours des places : l'ordre du menu ne peut pas venir d'eux.
      const menu = await session('menu', { target: 12, day: '2026-12-20', createdAt: at(-30), recipes: [
        { id: 'ffffffff-0344-4000-8000-000000000000', servings: 4, pictured: true }, { servings: 3, dropped: true },
        { id: '00000000-0344-4000-8000-000000000000', servings: 2 }] })

      const { sessions } = await read()

      expect(sessions).toEqual([{
        id: menu.id, state: 'menu', target_servings: 12, retained_servings: 6, day: '2026-12-20',
        created_on: '2026-12-01', created_at: at(-30), current_step: null, ask_still_current: false,
        recipes: [{ recipe_id: menu.recipes[0], title: 'banc 0344', image_id: menu.recipes[0] },
          { recipe_id: menu.recipes[2], title: 'banc 0344', image_id: null }],
      }])
    })

  it('titre une vignette du nom que la session a gardé, sinon de celui de la recette', async () => {
    const menu = await session('menu', { recipes: [{ servings: 4 }, { servings: 2 }] })
    const [renamed, kept] = menu.recipes
    await owner.query(`update public.recipe set title = 'Gratin de courgettes' where id = $1`, [renamed])
    await owner.query(`update public.cook_session_recipe set title_copy = case recipe_id when $2 then null
                         else 'Soupe du dimanche' end where session_id = $1`, [menu.id, renamed])

    const { sessions: [card] } = await read()

    expect(card.recipes).toEqual([expect.objectContaining({ recipe_id: renamed, title: 'Gratin de courgettes' }),
      expect.objectContaining({ recipe_id: kept, title: 'Soupe du dimanche' })])
  })

  it('ne rend ni une session close ni celle d\'un autre foyer', async () => {
    await session('stored')
    await session('stopped')
    await session('cancelled')
    const elsewhere = await session('cooking', {}, neighbour)
    await timer(elsewhere.id, at(-1))

    expect(await read()).toEqual({ sessions: [], bubble: { situation: 'nothing' }, ringing: [] })
  })

  it('range les cartes comme la bulle : par situation, puis la plus proche du jour prévu, puis la plus ancienne',
    async () => {
      const later = await session('ready', { day: '2026-12-24', createdAt: at(-120) })
      const menu = await session('menu', { day: '2026-12-02' })
      // Les identifiants à rebours des créations : à jour égal, l'ordre ne peut pas venir d'eux.
      const sooner = await session('ready',
        { id: 'ffffffff-0344-4000-8000-000000000000', day: '2026-12-21', createdAt: at(-60) })
      const sameDayYounger = await session('ready',
        { id: '00000000-0344-4000-8000-000000000000', day: '2026-12-21', createdAt: at(-30) })
      const undated = await session('ready', { createdAt: at(0) })
      const cooking = await session('cooking', { day: '2026-12-25' })
      const shopping = await session('shopping')

      const { sessions } = await read()

      // Sans jour prévu, une session est pour le jour où elle est née (le 1er décembre ici).
      expect(sessions.map((card: { id: string }) => card.id)).toEqual([cooking.id, undated.id, sooner.id,
        sameDayYounger.id, later.id, shopping.id, menu.id])
    })

  it('compte les étapes faites ou passées en cuisine et en pause, sans les étapes retirées', async () => {
    for (const state of ['cooking', 'paused'] as const) {
      const kitchen = await session(state)
      await step(kitchen.id, 'a', 'done')
      await step(kitchen.id, 'b', 'skipped')
      await step(kitchen.id, 'c', 'todo')
      await step(kitchen.id, 'd', 'dropped')
      await step(kitchen.id, 'e', 'done')
      if (state === 'paused') {
        await owner.query('insert into public.cook_pause (session_id, from_at) values ($1, $2)', [kitchen.id, at(-5)])
      }

      expect((await read()).sessions[0].current_step).toEqual({ done: 3, total: 4 })
      await owner.query('delete from public.cook_session where id = $1', [kitchen.id])
    }
  })

  it('ne dit pas d\'étape en cours hors de la cuisine', async () => {
    const storing = await session('to_store')
    await step(storing.id, 'a', 'done')

    expect((await read()).sessions[0].current_step).toBeNull()
  })

  it('demande « Toujours d\'actualité ? » à un menu, des courses ou une session prête sans activité depuis 14 jours',
    async () => {
      const fourteenDays = at(-14 * 24 * 60)
      const asked = await Promise.all((['menu', 'shopping', 'ready'] as const)
        .map(state => session(state, { activity: fourteenDays })))
      const recent = await session('ready', { activity: new Date(Date.parse(fourteenDays) + 1000).toISOString() })
      const cooking = await session('cooking', { activity: at(-30 * 24 * 60) })

      const answer = Object.fromEntries((await read()).sessions
        .map((card: { id: string, ask_still_current: boolean }) => [card.id, card.ask_still_current]))

      expect(answer).toEqual({
        ...Object.fromEntries(asked.map(card => [card.id, true])), [recent.id]: false, [cooking.id]: false,
      })
    })

  it('se lit sans rien écrire', async () => {
    const menu = await session('menu', { activity: at(-60) })
    const before = await owner.query('select version, last_activity_at from public.cook_session where id = $1', [menu.id])

    await read()

    const after = await owner.query('select version, last_activity_at from public.cook_session where id = $1', [menu.id])
    expect(after.rows).toEqual(before.rows)
  })
})

describe('0344 · la bulle', () => {
  it('dit le menu à finir : les parts retenues et la cible', async () => {
    const menu = await session('menu', { target: 10, recipes: [{ servings: 4 }] })

    expect((await read()).bubble).toEqual({ situation: 'menu', session_id: menu.id, servings: 4, target: 10 })
  })

  it('préfère les courses au menu, et compte les lignes de la liste qui restent à prendre', async () => {
    const [flour, egg, milk, butter, salt] = await Promise.all([food(), food(), food(), food(), food()])
    await session('menu', { recipes: [{ servings: 2, foods: [milk] }] })
    const shopping = await session('shopping', { day: '2026-12-20', recipes: [
      { servings: 2, foods: [flour, egg, null] }, { servings: 2, foods: [egg] }, { servings: 2, dropped: true, foods: [salt] }] })
    await session('shopping', { day: '2026-12-22', recipes: [{ servings: 2, foods: [flour, butter] }] })
    await pantry(egg)
    await pantry(butter)

    // La liste du foyer : la farine des deux sessions en une ligne, le lait du menu, et « un ingrédient » sans aliment reconnu, que
    // la liste achète aussi (§ 9.1) ; l'œuf et le beurre sont au placard.
    expect((await read()).bubble).toEqual({ situation: 'shopping', session_id: shopping.id, to_buy: 3 })
  })

  it('préfère une session prête aux courses', async () => {
    await session('menu')
    await session('shopping')
    const ready = await session('ready')

    expect((await read()).bubble).toEqual({ situation: 'ready', session_id: ready.id })
  })

  it('préfère une session en pause à une session prête, et dit depuis quand', async () => {
    await session('ready')
    const paused = await session('paused')
    await owner.query('insert into public.cook_pause (session_id, from_at, to_at) values ($1, $2, $3), ($1, $4, null)',
      [paused.id, at(-90), at(-80), at(-20)])

    expect((await read()).bubble).toEqual({ situation: 'paused', session_id: paused.id, since: at(-20) })
  })

  it('préfère une session à ranger à une session prête, et dit les barquettes de son dressage', async () => {
    await session('ready')
    const storing = await session('to_store', { recipes: [{ servings: 6 }, { servings: 4 }, { servings: 3 }] })
    const [chili, curry, soup] = storing.recipes
    await dressing(storing.id, [
      { recipe: chili, cooked: true, containers: 5 }, { recipe: curry, cooked: true, containers: 3 },
      { recipe: soup, cooked: false, containers: 3 }])

    expect((await read()).bubble).toEqual({ situation: 'to_store', session_id: storing.id, portions: 8 })
  })

  it('préfère la cuisine à une session prête, et dit où elle en est', async () => {
    await session('ready')
    const kitchen = await session('cooking')
    await step(kitchen.id, 'a', 'done')
    await step(kitchen.id, 'b', 'todo')

    expect((await read()).bubble).toEqual({ situation: 'cooking', session_id: kitchen.id, done: 1, total: 2 })
  })

  it('préfère un minuteur qui sonne à tout, même en pause', async () => {
    await session('ready')
    const paused = await session('paused')
    await owner.query('insert into public.cook_pause (session_id, from_at) values ($1, $2)', [paused.id, at(-20)])
    await timer(paused.id, at(0))

    expect((await read()).bubble).toEqual({ situation: 'ringing', session_id: paused.id })
  })
})

describe('0344 · les minuteurs qui sonnent', () => {
  it('rend ceux qui tournent et dont l\'heure est passée, le premier échu d\'abord', async () => {
    const kitchen = await session('cooking')
    await step(kitchen.id, 'oven', 'todo')
    const recipe = crypto.randomUUID()
    const late = await timer(kitchen.id, at(-3), 'running',
      { stepId: 'oven', labelCode: 'out_of_oven', appliance: 'four', recipeIds: [recipe] })
    const now = await timer(kitchen.id, at(0))
    await timer(kitchen.id, at(1))
    await timer(kitchen.id, at(-10), 'done')
    await timer(kitchen.id, at(-10), 'cancelled')

    const { ringing, bubble } = await read()

    expect(ringing).toEqual([
      { id: late, session_id: kitchen.id, step_id: 'oven', label_code: 'out_of_oven', appliance: 'four',
        recipe_ids: [recipe], ends_at: at(-3) },
      { id: now, session_id: kitchen.id, step_id: null, label_code: null, appliance: null, recipe_ids: [],
        ends_at: at(0) },
    ])
    expect(bubble).toEqual({ situation: 'ringing', session_id: kitchen.id })
  })

  it('ne sonne pas avant l\'heure donnée', async () => {
    const kitchen = await session('cooking')
    await timer(kitchen.id, at(5))

    expect((await read(cook, at(4))).ringing).toEqual([])
    expect((await read(cook, at(5))).ringing).toHaveLength(1)
  })
})

describe('0344 · la mesure', () => {
  it('se lit en 100 ms au plus (p95) pour un foyer qui a cinquante sessions d\'histoire', async () => {
    const history = { recipes: [{ servings: 4 }, { servings: 4 }, { servings: 2 }] }
    for (let index = 0; index < 50; index += 1) {
      const past = await session('stored', history)
      await owner.query(
        `insert into public.cook_step_state (session_id, step_id, recipe_ids, origin_step_ids, rank, label_code, nature,
                                             duration_min, state, done_at)
         select $1, 'step-' || n, array[gen_random_uuid()], array['step-' || n], n, 'cut', 'hands', 5, 'done', now()
           from generate_series(1, 30) n`, [past.id])
    }
    await session('menu', history)
    await session('shopping', history)
    const kitchen = await session('cooking', history)
    await step(kitchen.id, 'oven', 'todo')
    await timer(kitchen.id, at(-1), 'running', { stepId: 'oven' })

    const member = await connexion()
    const durations: number[] = []
    try {
      await commeLui(member, cook.userId)
      for (let attempt = 0; attempt < 40; attempt += 1) {
        const started = performance.now()
        await member.query('select public.cuisiner_etat()')
        durations.push(performance.now() - started)
      }
      await member.query('rollback')
    } finally {
      await member.end()
    }

    durations.sort((left, right) => left - right)
    expect(durations[Math.ceil(durations.length * 0.95) - 1]).toBeLessThanOrEqual(100)
  }, 60_000)
})
