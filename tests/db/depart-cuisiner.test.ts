/**
 * Ce que la migration 0385 doit tenir, et ce que le départ d'une personne laisse du monde Cuisiner (plan Cuisiner,
 * voie courses, C10 ; conservation : plan principal, « Données personnelles »). La nuit, `pg_cron` retire les gestes
 * et les minuteurs de plus de 90 jours, et les sessions finies depuis plus de 2 ans avec ce qui les suit ; jamais
 * une barquette ni une recette. Au départ, ses brouillons partent avec son profil ; ce qu'elle a fait dans le foyer
 * y reste, sans son nom. Chaque cas joue dans une transaction annulée : le banc ne laisse rien sur la pile partagée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession, type SessionState } from './helpers/courses'
import { connexion } from './helpers/pg'

let sam: Actor
let lea: string
let owner: pg.Client
let rice: string
let riceRecipe: string

const rolledBack = (body: () => Promise<void>) => async () => {
  await owner.query('begin')
  try {
    await body()
  } finally {
    await owner.query('rollback')
  }
}

const purge = async () =>
  (await owner.query('select private.cuisiner_purge_la_cuisine() as counts')).rows[0].counts as
    { gestures: number; timers: number; sessions: number }

/** Une session de Sam menée jusqu'à `state`, dont la dernière activité (et la fin, si dite) date de `ago`. */
async function session(state: SessionState, ago: string, endedAgo: string | null = null) {
  const id = await addSession(owner, sam.householdId, state, [{ recipe: riceRecipe, servings: 4 }])
  await owner.query(
    `update public.cook_session set last_activity_at = now() - $2::interval,
            ended_at = now() - $3::interval where id = $1`, [id, ago, endedAgo])
  return id
}

async function gesture(session: string, ago: string, person: string | null = null) {
  const key = crypto.randomUUID()
  await owner.query(
    `insert into public.cook_gesture (session_id, key, person_id, kind, at, result, created_at)
     values ($1, $2, $3, 'pause', now() - $4::interval, '{}', now() - $4::interval)`, [session, key, person, ago])
  return key
}

async function timer(session: string, ago: string) {
  const { rows } = await owner.query(
    `insert into public.cook_timer (session_id, kind, minutes, started_at, ends_at, state, done_at)
     values ($1, 'custom', 10, now() - $2::interval - interval '10 minutes', now() - $2::interval, 'done',
             now() - $2::interval) returning id`, [session, ago])
  return rows[0].id as string
}

async function portion(session: string) {
  const { rows } = await owner.query(
    `insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, expires_at,
                                 cook_session_id)
     values ($1, 'Riz du banc du départ', 400, 500, 20, 4, 40, 25, now() + interval '3 days', $2) returning id`,
    [sam.householdId, session])
  return rows[0].id as string
}

const exists = async (table: string, column: string, id: string) =>
  (await owner.query(`select 1 from public.${table} where ${column} = $1`, [id])).rowCount === 1

beforeAll(async () => {
  sam = await makeActor('sam-depart-0385')
  const { data, error } = await admin().auth.admin.createUser({
    email: `lea-depart-0385-${crypto.randomUUID()}@test.local`, email_confirm: true,
  })
  if (error) throw error
  lea = data.user.id
  const joined = await admin().from('user_profile')
    .insert({ id: lea, household_id: sam.householdId, display_name: 'Léa' })
  if (joined.error) throw joined.error
  owner = await connexion()
  rice = await addFood(owner, 'Riz du banc du départ')
  riceRecipe = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 200, unit: 'g' }])
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, lea])
    check(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  check('le foyer', (await admin().from('household').delete().eq('id', sam.householdId)).error)
  await owner.query('delete from public.recipe where id = $1', [riceRecipe])
  await owner.query('delete from public.food where id = $1', [rice])
  await owner.end()
})

describe('la purge de la nuit', () => {
  it('retire les gestes et les minuteurs de plus de 90 jours, garde les autres', rolledBack(async () => {
    const cooking = await session('cooking', '1 hour')
    const oldGesture = await gesture(cooking, '91 days')
    const recentGesture = await gesture(cooking, '89 days')
    const oldTimer = await timer(cooking, '91 days')
    const recentTimer = await timer(cooking, '89 days')

    const counts = await purge()

    expect(await exists('cook_gesture', 'key', oldGesture)).toBe(false)
    expect(await exists('cook_gesture', 'key', recentGesture)).toBe(true)
    expect(await exists('cook_timer', 'id', oldTimer)).toBe(false)
    expect(await exists('cook_timer', 'id', recentTimer)).toBe(true)
    expect(await exists('cook_session', 'id', cooking)).toBe(true)
    expect(counts.gestures).toBeGreaterThanOrEqual(1)
    expect(counts.timers).toBeGreaterThanOrEqual(1)
  }))

  it('retire les sessions rangées, arrêtées ou annulées depuis plus de 2 ans, avec leur suite', rolledBack(async () => {
    const stored = await session('stored', '2 years 1 day')
    const stopped = await session('stopped', '2 years 1 day')
    const cancelled = await session('cancelled', '3 years', '2 years 1 day')
    await owner.query(
      `insert into public.cook_cost_link (operation_id, session_id, amount_cents, approximate)
       values (gen_random_uuid(), $1, 6180, false)`, [stored])
    const kept = [
      await session('stored', '1 year 11 months'),
      await session('paused', '3 years'),
      await session('cancelled', '3 years', '1 year'),
    ]

    const counts = await purge()

    for (const gone of [stored, stopped, cancelled])
      expect(await exists('cook_session', 'id', gone)).toBe(false)
    for (const stays of kept)
      expect(await exists('cook_session', 'id', stays)).toBe(true)
    expect(await exists('cook_cost_link', 'session_id', stored)).toBe(false)
    expect(await exists('cook_session_recipe', 'session_id', stored)).toBe(false)
    expect(counts.sessions).toBeGreaterThanOrEqual(3)
  }))

  it('n’efface jamais une barquette ni une recette', rolledBack(async () => {
    const stored = await session('stored', '2 years 1 day')
    const box = await portion(stored)

    await purge()

    expect(await exists('cook_session', 'id', stored)).toBe(false)
    const { rows } = await owner.query('select cook_session_id from public.portion where id = $1', [box])
    expect(rows).toEqual([{ cook_session_id: null }])
    expect(await exists('recipe', 'id', riceRecipe)).toBe(true)
  }))

  it('se rejoue sans rien retirer de plus', rolledBack(async () => {
    const stored = await session('stored', '2 years 1 day')
    await gesture(await session('cooking', '1 hour'), '91 days')
    await timer(stored, '91 days')
    await purge()

    expect(await purge()).toEqual({ gestures: 0, timers: 0, sessions: 0 })
  }))

  it('tourne chaque nuit', async () => {
    const { rows } = await owner.query(`select schedule, command from cron.job where jobname = 'cuisiner-purge'`)

    expect(rows).toEqual([{ schedule: '23 4 * * *', command: 'select private.cuisiner_purge_la_cuisine()' }])
  })
})

describe('le départ de Léa', () => {
  it('ses brouillons partent ; ce qu’elle a fait reste au foyer, sans son nom', rolledBack(async () => {
    const cooking = await addSession(owner, sam.householdId, 'cooking', [{ recipe: riceRecipe, servings: 4 }])
    await owner.query('update public.cook_session set created_by = $2 where id = $1', [cooking, lea])
    await owner.query(
      `insert into public.cook_session_cook (session_id, person_id, added_by, rank) values ($1, $2, $2, 1)`, [cooking, lea])
    const done = await gesture(cooking, '1 hour', lea)
    const box = await portion(cooking)
    await owner.query(
      `insert into public.cook_cost_link (operation_id, session_id, linked_by, amount_cents, approximate)
       values (gen_random_uuid(), $1, $2, 6180, false)`, [cooking, lea])
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_at, checked_by, added_by)
       values ($1, $2, $3, 'Riz', '[{"amount": 200, "unit": "g"}]', now(), $4, $4)`,
      [sam.householdId, `food:${rice}`, rice, lea])
    await owner.query(
      `insert into public.recipe_draft (id, household_id, person_id, state, source_kind)
       values (gen_random_uuid(), $1, $2, 'ready', 'text')`, [sam.householdId, lea])

    await owner.query(`select set_config('request.jwt.claims', $1, true)`,
      [JSON.stringify({ sub: lea, role: 'authenticated' })])
    await owner.query('set local role authenticated')
    const { rows: [left] } = await owner.query('select issue from public.quitte_le_foyer()')
    await owner.query('reset role')

    expect(left.issue).toBe('ok')
    expect((await owner.query('select 1 from public.recipe_draft where person_id = $1', [lea])).rowCount).toBe(0)
    const traces = await owner.query(
      `select (select created_by from public.cook_session where id = $1) as session_by,
              (select row(person_id, present, departed_at is not null)::text from public.cook_session_cook
                where session_id = $1) as cook,
              (select person_id from public.cook_gesture where session_id = $1 and key = $2) as gesture_by,
              (select linked_by from public.cook_cost_link where session_id = $1) as linked_by,
              (select row(checked_by, added_by)::text from public.shopping_line
                where household_id = $3 and line_key = $4) as line_by,
              (select cook_session_id from public.portion where id = $5) as box_session`,
      [cooking, done, sam.householdId, `food:${rice}`, box])
    expect(traces.rows).toEqual([{
      session_by: null, cook: '(,f,t)', gesture_by: null, linked_by: null, line_by: '(,)', box_session: cooking,
    }])
  }))
})
