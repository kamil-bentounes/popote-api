/**
 * Ce que la migration 0336 doit tenir : les quatre tables de la cuisine en cours (étapes copiées, pauses, minuteurs,
 * gestes), lues par le foyer, écrites par aucun client, et des contraintes qui tiennent contre les fonctions qui les
 * écriront.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const TABLES = ['cook_step_state', 'cook_pause', 'cook_timer', 'cook_gesture'] as const
type Table = (typeof TABLES)[number]
type Row = Record<string, unknown>

const START = new Date('2026-12-12T18:00:00Z')
const minutesAfterStart = (minutes: number) => new Date(START.getTime() + minutes * 60_000)

let sam: Actor
let lea: Actor
let neighbour: Actor
let owner: pg.Client
let samSession: string
let neighbourSession: string
const recipe = crypto.randomUUID()

const step = (session: string, overrides: Row = {}): Row => ({
  session_id: session, step_id: `${recipe}:1`, recipe_ids: [recipe], origin_step_ids: [`${recipe}:1`], rank: 1,
  text: 'Coupe les oignons.', nature: 'hands', duration_min: 5, cook_index: 0, ...overrides,
})
const baking = (session: string) => step(session, {
  step_id: `${recipe}:2`, origin_step_ids: [`${recipe}:2`], rank: 2, text: 'Enfourne.', nature: 'alone',
  duration_min: 35, appliance: 'four', temperature: 200, depends_on: [`${recipe}:1`], cook_index: null,
})
const timer = (session: string, overrides: Row = {}): Row => ({
  session_id: session, step_id: `${recipe}:2`, kind: 'step', minutes: 35, started_at: START,
  ends_at: minutesAfterStart(35), appliance: 'four', recipe_ids: [recipe], ...overrides,
})
const pause = (session: string, overrides: Row = {}): Row => ({ session_id: session, from_at: START, ...overrides })
const gesture = (session: string, person: string, overrides: Row = {}): Row => ({
  session_id: session, key: crypto.randomUUID(), person_id: person, kind: 'done', target_id: `${recipe}:1`, at: START,
  result: { outcome: 'done' }, ...overrides,
})

async function insert(client: pg.Client, table: Table, row: Row) {
  const columns = Object.keys(row)
  await client.query(
    `insert into public.${table} (${columns.join(', ')}) values (${columns.map((_, index) => `$${index + 1}`)})`,
    Object.values(row))
}

/** Le code d'erreur de la requête, ou nul ; la transaction reste utilisable. */
async function attempt(client: pg.Client, run: () => Promise<unknown>) {
  await client.query('savepoint attempt')
  try {
    await run()
    await client.query('release savepoint attempt')
    return null
  } catch (error) {
    await client.query('rollback to savepoint attempt')
    return (error as { code: string }).code
  }
}

/** Joue `body` dans une transaction annulée à la fin : les bancs ne laissent rien. */
async function rolledBack(body: () => Promise<void>) {
  await owner.query('begin')
  try {
    await body()
  } finally {
    await owner.query('rollback')
  }
}

/** Une session en pause du foyer, avec une étape faite, une cuisson qui tourne, une pause ouverte et un geste. */
async function cookingSession(actor: Actor) {
  const { rows } = await owner.query(
    `insert into public.cook_session (id, household_id, created_by, target_servings, created_on)
     values (gen_random_uuid(), $1, $2, 4, current_date) returning id`, [actor.householdId, actor.userId])
  const session = rows[0].id as string
  for (const state of ['ready', 'cooking', 'paused'])
    await owner.query('update public.cook_session set state = $1 where id = $2', [state, session])
  await insert(owner, 'cook_step_state', step(session, {
    state: 'done', done_at: minutesAfterStart(5), done_by: actor.userId,
  }))
  await insert(owner, 'cook_step_state', baking(session))
  await insert(owner, 'cook_timer', timer(session, { created_by: actor.userId }))
  await insert(owner, 'cook_pause', pause(session, { from_at: minutesAfterStart(10) }))
  await insert(owner, 'cook_gesture', gesture(session, actor.userId))
  return session
}

beforeAll(async () => {
  sam = await makeActor('sam-cuisine-0336')
  lea = await makeActor('lea-cuisine-0336')
  neighbour = await makeActor('voisin-cuisine-0336')
  const { error } = await admin().from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)
  expect(error, 'Léa doit rejoindre le foyer de Sam').toBeNull()
  owner = await connexion()
  samSession = await cookingSession(sam)
  neighbourSession = await cookingSession(neighbour)
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const actor of [sam, lea, neighbour])
    check(`le compte ${actor.email}`, (await admin().auth.admin.deleteUser(actor.userId)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, lea.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('le foyer lit sa cuisine, et seulement la sienne', () => {
  it.each(TABLES)('%s : Léa lit la cuisine de Sam, le voisin ne la lit pas', async table => {
    const fromLea = await lea.client.from(table).select('session_id').eq('session_id', samSession)
    expect(fromLea.error).toBeNull()
    expect(fromLea.data!.length).toBeGreaterThan(0)

    const fromNeighbour = await neighbour.client.from(table).select('session_id').eq('session_id', samSession)
    expect(fromNeighbour.error).toBeNull()
    expect(fromNeighbour.data).toEqual([])
    const own = await neighbour.client.from(table).select('session_id').eq('session_id', neighbourSession)
    expect(own.data!.length, 'le voisin lit bien ses propres lignes').toBeGreaterThan(0)
  })
})

describe("aucun client n'écrit en direct", () => {
  const rows: Record<Table, () => Row> = {
    cook_step_state: () => step(samSession, { step_id: 'autre:1' }),
    cook_pause: () => pause(samSession, { from_at: minutesAfterStart(60).toISOString(), to_at: null }),
    cook_timer: () => timer(samSession, { kind: 'custom', step_id: null }),
    cook_gesture: () => gesture(samSession, sam.userId),
  }

  it.each(TABLES)('%s : ni insertion, ni modification, ni suppression (42501)', async table => {
    expect((await sam.client.from(table).insert(rows[table]())).error?.code).toBe('42501')
    expect((await sam.client.from(table).update({ session_id: samSession }).eq('session_id', samSession)).error?.code)
      .toBe('42501')
    expect((await sam.client.from(table).delete().eq('session_id', samSession)).error?.code).toBe('42501')
  })

  it("seul `authenticated` a un droit, la lecture : ni l'API ni le service n'y touchent en direct", async () => {
    const { rows: granted } = await owner.query(
      `select t.name as table, r.role, p.privilege
         from unnest($1::text[]) t (name)
         cross join unnest(array['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']) r (role)
         cross join unnest(array['select', 'insert', 'update', 'delete', 'truncate', 'references', 'trigger']) p (privilege)
        where has_table_privilege(r.role, 'public.' || t.name, p.privilege)
        order by 1, 2, 3`, [TABLES])
    expect(granted).toEqual([...TABLES].sort().map(table => ({ table, role: 'authenticated', privilege: 'select' })))
  })
})

describe('les lignes refusées', () => {
  const live = () => samSession
  it.each<[string, Table, () => Row, string]>([
    ['une étape dans un état inconnu', 'cook_step_state', () => step(live(), { step_id: 'x:1', state: 'started' }), '23514'],
    ['une étape de nature inconnue', 'cook_step_state', () => step(live(), { step_id: 'x:1', nature: 'boil' }), '23514'],
    ['une étape faite sans heure', 'cook_step_state', () => step(live(), { step_id: 'x:1', state: 'done' }), '23514'],
    ['une heure de fin sur une étape à faire', 'cook_step_state',
      () => step(live(), { step_id: 'x:1', done_at: START }), '23514'],
    ['une étape sans recette', 'cook_step_state', () => step(live(), { step_id: 'x:1', recipe_ids: [] }), '23514'],
    ["une étape sans étape d'origine", 'cook_step_state',
      () => step(live(), { step_id: 'x:1', origin_step_ids: [] }), '23514'],
    ['une étape sans durée', 'cook_step_state', () => step(live(), { step_id: 'x:1', duration_min: 0 }), '23514'],
    ['une étape sans texte ni libellé', 'cook_step_state', () => step(live(), { step_id: 'x:1', text: null }), '23514'],
    ['une étape copiée deux fois', 'cook_step_state', () => step(live()), '23505'],
    ['un minuteur de genre inconnu', 'cook_timer', () => timer(live(), { kind: 'alarm', step_id: null }), '23514'],
    ["un minuteur d'étape sans étape", 'cook_timer', () => timer(live(), { step_id: null }), '23514'],
    ['un minuteur à la demande sur une étape', 'cook_timer',
      () => timer(live(), { kind: 'custom', state: 'cancelled' }), '23514'],
    ['un minuteur sur une étape inconnue', 'cook_timer', () => timer(live(), { step_id: 'inconnue:1' }), '23503'],
    ['un minuteur sans minutes', 'cook_timer', () => timer(live(), { state: 'cancelled', minutes: 0 }), '23514'],
    ['un minuteur qui finit avant de commencer', 'cook_timer',
      () => timer(live(), { state: 'cancelled', ends_at: minutesAfterStart(-1) }), '23514'],
    ['un minuteur fini sans heure', 'cook_timer', () => timer(live(), { state: 'done' }), '23514'],
    ['une heure de fin sur un minuteur qui tourne', 'cook_timer',
      () => timer(live(), { kind: 'custom', step_id: null, done_at: START }), '23514'],
    ['un minuteur de génération zéro', 'cook_timer', () => timer(live(), { state: 'cancelled', generation: 0 }), '23514'],
    ['un second minuteur vivant pour la même étape', 'cook_timer', () => timer(live()), '23505'],
    ['un geste de genre inconnu', 'cook_gesture', () => gesture(live(), sam.userId, { kind: 'claim' }), '23514'],
    ['un « Fait » sans cible', 'cook_gesture', () => gesture(live(), sam.userId, { target_id: null }), '23514'],
    ['une pause qui finit avant de commencer', 'cook_pause',
      () => pause(live(), { to_at: minutesAfterStart(-1) }), '23514'],
    ['une seconde pause ouverte', 'cook_pause', () => pause(live(), { from_at: minutesAfterStart(20) }), '23505'],
  ])('%s', async (_, table, row, code) => {
    await rolledBack(async () => {
      expect(await attempt(owner, () => insert(owner, table, row()))).toBe(code)
    })
  })

  it('une même clé de geste ne sert qu’une fois par session, et rejoue dans une autre', async () => {
    await rolledBack(async () => {
      const key = crypto.randomUUID()
      await insert(owner, 'cook_gesture', gesture(samSession, sam.userId, { key }))
      expect(await attempt(owner, () => insert(owner, 'cook_gesture', gesture(samSession, lea.userId, { key }))))
        .toBe('23505')
      expect(await attempt(owner, () => insert(owner, 'cook_gesture',
        gesture(neighbourSession, neighbour.userId, { key }))))
        .toBeNull()
    })
  })
})

describe('les lignes acceptées', () => {
  it('une étape fusionnée, une étape « sans toi », une pause sans cible et un minuteur à la demande', async () => {
    await rolledBack(async () => {
      const other = crypto.randomUUID()
      await insert(owner, 'cook_step_state', step(samSession, {
        step_id: `fusion:${recipe}:3+${other}:1`, recipe_ids: [recipe, other],
        origin_step_ids: [`${recipe}:3`, `${other}:1`], rank: 3,
      }))
      await insert(owner, 'cook_step_state', step(samSession, {
        step_id: 'oven:200:heat', label_code: 'preheat', text: null, nature: 'alone', cook_index: null,
        appliance: 'four', temperature: 200, rank: 4,
      }))
      await insert(owner, 'cook_gesture', gesture(samSession, sam.userId, { kind: 'pause', target_id: null }))
      await insert(owner, 'cook_timer', timer(samSession, {
        kind: 'custom', step_id: null, label_code: 'rest', minutes: 600, appliance: null, recipe_ids: [],
      }))
    })
  })

  it("un minuteur annulé laisse l'étape en lancer un autre, une pause fermée laisse en ouvrir une autre", async () => {
    await rolledBack(async () => {
      await owner.query(`update public.cook_timer set state = 'cancelled' where session_id = $1`, [samSession])
      await insert(owner, 'cook_timer', timer(samSession, { generation: 2 }))
      await owner.query(`update public.cook_pause set to_at = from_at where session_id = $1`, [samSession])
      await insert(owner, 'cook_pause', pause(samSession, { from_at: minutesAfterStart(30) }))
    })
  })
})

describe('la cuisine part avec sa session', () => {
  it('supprimer la session emporte ses étapes, pauses, minuteurs et gestes', async () => {
    await rolledBack(async () => {
      await owner.query('delete from public.cook_session where id = $1', [samSession])
      for (const table of TABLES) {
        const { rows } = await owner.query(`select count(*)::int as n from public.${table} where session_id = $1`,
          [samSession])
        expect(rows[0].n, table).toBe(0)
      }
    })
  })

  it("effacer un compte n'est jamais bloqué : ses gestes, ses minuteurs et ses « Fait » restent au foyer", async () => {
    const cook = await makeActor('cuisinier-efface-0336')
    const session = await cookingSession(cook)

    expect((await admin().auth.admin.deleteUser(cook.userId)).error).toBeNull()

    const { rows } = await owner.query(
      `select (select done_by from public.cook_step_state where session_id = $1 and state = 'done') as done_by,
              (select created_by from public.cook_timer where session_id = $1) as created_by,
              (select person_id from public.cook_gesture where session_id = $1) as person_id`, [session])
    expect(rows).toEqual([{ done_by: null, created_by: null, person_id: null }])
    await admin().from('household').delete().eq('id', cook.householdId)
  })
})

describe("l'export du foyer", () => {
  it.each([['cook_step_states'], ['cook_pauses'], ['cook_timers'], ['cook_gestures']])(
    '%s : la cuisine du foyer, pas celle du voisin', async key => {
      const { data, error } = await sam.client.rpc('export_my_data')
      expect(error).toBeNull()
      const sessions = new Set((data[key] as Row[]).map(row => row.session_id))
      expect(sessions.has(samSession)).toBe(true)
      expect(sessions.has(neighbourSession)).toBe(false)
    })
})
