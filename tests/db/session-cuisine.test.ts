/**
 * Ce que la migration 0330 doit tenir : la session de cuisine et ses lignes, lues par le foyer, écrites par aucun
 * client, et des gardes en déclencheur qui tiennent aussi contre les fonctions qui les écriront.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const STATES = ['menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store', 'stored', 'stopped', 'cancelled'] as const
type State = (typeof STATES)[number]

const ALLOWED = new Set([
  'menu→shopping', 'menu→ready', 'menu→cancelled',
  'shopping→ready', 'shopping→menu', 'shopping→cancelled',
  'ready→shopping', 'ready→cooking', 'ready→cancelled',
  'cooking→paused', 'cooking→to_store', 'cooking→stopped',
  'paused→cooking', 'paused→stopped', 'paused→to_store',
  'to_store→stored',
])

/** Le chemin qui mène une session neuve, au menu, jusqu'à chaque état. */
const PATH: Record<State, State[]> = {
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

const READABLE = ['cook_session', 'cook_session_recipe', 'cook_session_cook', 'cook_session_appliance'] as const

let sam: Actor
let lea: Actor
let neighbour: Actor
let machine: Actor
let owner: pg.Client
let samSession: string
let neighbourSession: string

async function createSession(client: pg.Client, household: string, author: string | null = null) {
  const { rows } = await client.query(
    `insert into public.cook_session (id, household_id, created_by, target_servings, created_on)
     values (gen_random_uuid(), $1, $2, 4, current_date) returning id`,
    [household, author])
  return rows[0].id as string
}

async function bringTo(client: pg.Client, session: string, state: State) {
  for (const next of PATH[state])
    await client.query('update public.cook_session set state = $1 where id = $2', [next, session])
}

/** Le code d'erreur de la requête, ou nul ; la transaction reste utilisable. */
async function attempt(client: pg.Client, sql: string, parameters: unknown[] = []) {
  await client.query('savepoint attempt')
  try {
    await client.query(sql, parameters)
    await client.query('release savepoint attempt')
    return null
  } catch (error) {
    await client.query('rollback to savepoint attempt')
    return (error as { code: string }).code
  }
}

/** Le code d'erreur d'une requête qui attend peut-être un verrou, ou nul. */
const errorCode = (query: Promise<unknown>) =>
  query.then(() => null, (error: { code: string }) => error.code)

/** Joue `body` dans une transaction annulée à la fin : les bancs ne laissent rien. */
async function rolledBack(body: () => Promise<void>) {
  await owner.query('begin')
  try {
    await body()
  } finally {
    await owner.query('rollback')
  }
}

const addRecipe = (client: pg.Client, session: string) => client.query(
  `insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)
   values ($1, gen_random_uuid(), 'Gratin', 4, 1)`, [session])

const addCook = (client: pg.Client, session: string, person: string | null, name: string | null = null) =>
  client.query(
    `insert into public.cook_session_cook (session_id, person_id, display_name, rank)
     values ($1, $2, $3, (select count(*) from public.cook_session_cook where session_id = $1))`,
    [session, person, name])

const addAppliance = (client: pg.Client, session: string) => client.query(
  `insert into public.cook_session_appliance (session_id, appliance_code, places) values ($1, 'oven', 1)`, [session])

async function cookRow(session: string, name: string) {
  const { rows } = await owner.query(
    `select person_id, present, departed_at from public.cook_session_cook where session_id = $1 and display_name = $2`,
    [session, name])
  return rows[0]
}

beforeAll(async () => {
  sam = await makeActor('sam-session-0330')
  lea = await makeActor('lea-session-0330')
  neighbour = await makeActor('voisin-session-0330')
  machine = await makeActor('machine-session-0330')
  const { error } = await admin().from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)
  expect(error, 'Léa doit rejoindre le foyer de Sam').toBeNull()
  owner = await connexion()
  samSession = await createSession(owner, sam.householdId, sam.userId)
  neighbourSession = await createSession(owner, neighbour.householdId, neighbour.userId)
  for (const [session, person] of [[samSession, sam.userId], [neighbourSession, neighbour.userId]]) {
    await addRecipe(owner, session)
    await addCook(owner, session, person)
    await addAppliance(owner, session)
  }
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const actor of [sam, lea, neighbour, machine])
    check(`le compte ${actor.email}`, (await admin().auth.admin.deleteUser(actor.userId)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, lea.householdId, neighbour.householdId, machine.householdId])).error)
  await owner.end()
})

describe('le foyer lit ses sessions, et seulement les siennes', () => {
  const key = (table: string) => (table === 'cook_session' ? 'id' : 'session_id')

  it.each(READABLE)('%s : Léa lit la session de Sam, le voisin ne la lit pas', async table => {
    const fromLea = await lea.client.from(table).select(key(table)).eq(key(table), samSession)
    expect(fromLea.error).toBeNull()
    expect(fromLea.data!.length).toBeGreaterThan(0)

    const fromNeighbour = await neighbour.client.from(table).select(key(table)).eq(key(table), samSession)
    expect(fromNeighbour.error).toBeNull()
    expect(fromNeighbour.data).toEqual([])
    const own = await neighbour.client.from(table).select(key(table)).eq(key(table), neighbourSession)
    expect(own.data!.length, 'le voisin lit bien ses propres lignes').toBeGreaterThan(0)
  })
})

describe("aucun client n'écrit en direct", () => {
  const rows: Record<(typeof READABLE)[number], () => Record<string, unknown>> = {
    cook_session: () => ({
      id: crypto.randomUUID(), household_id: sam.householdId, target_servings: 2, created_on: '2026-12-12',
    }),
    cook_session_recipe: () => ({ session_id: samSession, recipe_id: crypto.randomUUID(), servings: 2, position: 9 }),
    cook_session_cook: () => ({ session_id: samSession, display_name: 'Un ami', rank: 9 }),
    cook_session_appliance: () => ({ session_id: samSession, appliance_code: 'hob', places: 2 }),
  }

  it.each(READABLE)('%s : ni insertion, ni modification, ni suppression (42501)', async table => {
    const column = table === 'cook_session' ? 'id' : 'session_id'
    expect((await sam.client.from(table).insert(rows[table]())).error?.code).toBe('42501')
    expect((await sam.client.from(table).update({ [column]: samSession }).eq(column, samSession)).error?.code)
      .toBe('42501')
    expect((await sam.client.from(table).delete().eq(column, samSession)).error?.code).toBe('42501')
  })

  it("la table des transitions n'est même pas lisible (42501)", async () => {
    expect((await sam.client.from('cook_session_transition').select('from_state')).error?.code).toBe('42501')
  })
})

describe('la machine à états', () => {
  const pairs = STATES.flatMap(from => STATES.filter(to => to !== from).map(to => [from, to] as const))

  it.each(pairs)('%s → %s : permise seulement si elle est dans la liste', async (from, to) => {
    await rolledBack(async () => {
      const session = await createSession(owner, machine.householdId)
      await bringTo(owner, session, from)
      const code = await attempt(owner, 'update public.cook_session set state = $1 where id = $2', [to, session])
      expect(code).toBe(ALLOWED.has(`${from}→${to}`) ? null : '23514')
    })
  })

  it('une session naît au menu, en version 1, quoi que dise l’insertion', async () => {
    await rolledBack(async () => {
      const born = await attempt(owner,
        `insert into public.cook_session (id, household_id, state, target_servings, created_on)
         values (gen_random_uuid(), $1, 'ready', 4, current_date)`, [machine.householdId])
      expect(born).toBe('23514')
      const { rows } = await owner.query(
        `insert into public.cook_session (id, household_id, version, target_servings, created_on)
         values (gen_random_uuid(), $1, 7, 4, current_date) returning version`, [machine.householdId])
      expect(rows).toEqual([{ version: 1 }])
    })
  })

  it('chaque modification avance la version de un, quoi que dise la modification', async () => {
    await rolledBack(async () => {
      const session = await createSession(owner, machine.householdId)
      const update = (sql: string) => owner.query(`${sql} where id = $1 returning version`, [session])
      expect((await update('update public.cook_session set target_servings = 6')).rows).toEqual([{ version: 2 }])
      expect((await update('update public.cook_session set version = 99')).rows).toEqual([{ version: 3 }])
      expect((await update('update public.cook_session set version = 1')).rows).toEqual([{ version: 4 }])
    })
  })

  it.each([
    ['household_id', () => neighbour.householdId],
    ['created_on', () => '2020-01-01'],
  ])('%s ne change pas (23514)', async (column, value) => {
    await rolledBack(async () => {
      const session = await createSession(owner, machine.householdId)
      expect(await attempt(owner, `update public.cook_session set ${column} = $1 where id = $2`, [value(), session]))
        .toBe('23514')
    })
  })
})

describe('une seule session en cours par foyer', () => {
  const busyStates = ['cooking', 'paused', 'to_store'] as const
  it.each(busyStates)('une session %s refuse une autre en cuisine (23505)', async busy => {
    await rolledBack(async () => {
      await bringTo(owner, await createSession(owner, machine.householdId), busy)
      const second = await createSession(owner, machine.householdId)
      await bringTo(owner, second, 'ready')
      expect(await attempt(owner, `update public.cook_session set state = 'cooking' where id = $1`, [second]))
        .toBe('23505')
    })
  })

  it.each(['menu', 'shopping', 'ready', 'stored', 'stopped', 'cancelled'] as const)(
    'une session %s laisse une autre partir en cuisine', async idle => {
      await rolledBack(async () => {
        await bringTo(owner, await createSession(owner, machine.householdId), idle)
        await bringTo(owner, await createSession(owner, machine.householdId), 'cooking')
      })
    })

  it('deux foyers cuisinent en même temps', async () => {
    await rolledBack(async () => {
      await bringTo(owner, await createSession(owner, machine.householdId), 'cooking')
      await bringTo(owner, await createSession(owner, neighbour.householdId), 'cooking')
    })
  })
})

describe('les recettes de la session', () => {
  it.each(STATES)('une session %s prend une recette seulement avant la cuisine', async state => {
    await rolledBack(async () => {
      const session = await createSession(owner, machine.householdId)
      await bringTo(owner, session, state)
      const code = await attempt(owner,
        `insert into public.cook_session_recipe (session_id, recipe_id, servings, position)
         values ($1, gen_random_uuid(), 2, 1)`, [session])
      expect(code).toBe(['menu', 'shopping', 'ready'].includes(state) ? null : '23514')
    })
  })

  it('une recette ne change pas de session, et une session inconnue la refuse (23514)', async () => {
    await rolledBack(async () => {
      const first = await createSession(owner, machine.householdId)
      const other = await createSession(owner, sam.householdId)
      await addRecipe(owner, first)
      expect(await attempt(owner, 'update public.cook_session_recipe set session_id = $1 where session_id = $2',
        [other, first])).toBe('23514')
      expect(await attempt(owner,
        `insert into public.cook_session_recipe (session_id, recipe_id, servings, position)
         values (gen_random_uuid(), gen_random_uuid(), 2, 1)`)).toBe('23514')
    })
  })

  it("l'ancienne appli supprime une recette retenue sans rien casser", async () => {
    const { data: recipe, error } = await sam.client.from('recipe').insert({
      title: 'Banc 0330 recette retenue', origin: 'manuelle', owner_household_id: sam.householdId, yield_servings: 2,
    }).select('id').single()
    expect(error).toBeNull()
    await owner.query(
      `insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)
       values ($1, $2, 'Banc 0330 recette retenue', 2, 5)`, [samSession, recipe!.id])

    expect((await sam.client.from('recipe').delete().eq('id', recipe!.id)).error).toBeNull()
    const { rows } = await owner.query(
      'select title_copy from public.cook_session_recipe where session_id = $1 and recipe_id = $2',
      [samSession, recipe!.id])
    expect(rows).toEqual([{ title_copy: 'Banc 0330 recette retenue' }])
  })

  it('une recette ajoutée pendant le départ en cuisine attend, puis est refusée', async () => {
    const session = await createSession(owner, machine.householdId)
    await bringTo(owner, session, 'ready')
    const leaving = await connexion()
    const adding = await connexion()
    try {
      await leaving.query('begin')
      await leaving.query(`update public.cook_session set state = 'cooking' where id = $1`, [session])
      await adding.query('begin')
      const insertion = suivie(errorCode(addRecipe(adding, session)))
      await attends(300)
      expect(insertion.fini, "l'ajout attend la fin du départ en cuisine").toBe(false)
      await leaving.query('commit')
      expect(await insertion.p).toBe('23514')
    } finally {
      await adding.query('rollback')
      await adding.end()
      await leaving.end()
      await owner.query(`update public.cook_session set state = 'stopped' where id = $1`, [session])
    }
  })
})

describe('les cuisiniers', () => {
  it("une personne du foyer cuisine, une personne d'un autre foyer est refusée (23514)", async () => {
    await rolledBack(async () => {
      const session = await createSession(owner, sam.householdId)
      expect(await attempt(owner,
        `insert into public.cook_session_cook (session_id, person_id, rank) values ($1, $2, 0)`,
        [session, lea.userId])).toBeNull()
      expect(await attempt(owner,
        `insert into public.cook_session_cook (session_id, person_id, rank) values ($1, $2, 1)`,
        [session, neighbour.userId])).toBe('23514')
      expect(await attempt(owner,
        `update public.cook_session_cook set person_id = $1 where session_id = $2`,
        [neighbour.userId, session])).toBe('23514')
    })
  })

  it('un cinquième cuisinier est refusé (23514)', async () => {
    await rolledBack(async () => {
      const session = await createSession(owner, sam.householdId)
      await addCook(owner, session, sam.userId)
      await addCook(owner, session, lea.userId)
      await addCook(owner, session, null, 'Un ami')
      await addCook(owner, session, null, 'Une voisine')
      expect(await attempt(owner,
        `insert into public.cook_session_cook (session_id, display_name, rank) values ($1, 'Un cousin', 4)`,
        [session])).toBe('23514')
    })
  })

  it('un cuisinier ne change pas de session, même en partant, et une session inconnue le refuse (23514)', async () => {
    await rolledBack(async () => {
      const [first, full] = [await createSession(owner, sam.householdId), await createSession(owner, sam.householdId)]
      await addCook(owner, first, lea.userId)
      for (const name of ['Un ami', 'Une voisine', 'Un oncle', 'Une tante']) await addCook(owner, full, null, name)
      expect(await attempt(owner, 'update public.cook_session_cook set session_id = $1 where session_id = $2',
        [full, first])).toBe('23514')
      expect(await attempt(owner,
        'update public.cook_session_cook set session_id = $1, person_id = null where session_id = $2',
        [full, first])).toBe('23514')
      expect(await attempt(owner,
        `insert into public.cook_session_cook (session_id, display_name, rank)
         values (gen_random_uuid(), 'Un ami', 0)`)).toBe('23514')
    })
  })

  it('un cuisinier sans compte, sans nom et sans départ est refusé (23514)', async () => {
    await rolledBack(async () => {
      const session = await createSession(owner, sam.householdId)
      expect(await attempt(owner,
        `insert into public.cook_session_cook (session_id, rank) values ($1, 0)`, [session])).toBe('23514')
    })
  })

  it('deux cuisiniers ajoutés en même temps ne font pas un cinquième', async () => {
    const session = await createSession(owner, sam.householdId)
    for (const name of ['Un ami', 'Une voisine', 'Un oncle']) await addCook(owner, session, null, name)
    const first = await connexion()
    const second = await connexion()
    try {
      await first.query('begin')
      await addCook(first, session, null, 'Une tante')
      await second.query('begin')
      const late = suivie(errorCode(addCook(second, session, null, 'Un cousin')))
      await attends(300)
      expect(late.fini, 'le second ajout attend le premier').toBe(false)
      await first.query('commit')
      expect(await late.p).toBe('23514')
    } finally {
      await second.query('rollback')
      await first.end()
      await second.end()
    }
  })

  it('une personne qui quitte le foyer pendant son ajout est refusée', async () => {
    const leaver = await makeActor('partant-session-0330')
    const { error } = await admin().from('user_profile').update({ household_id: sam.householdId })
      .eq('id', leaver.userId)
    expect(error).toBeNull()
    const session = await createSession(owner, sam.householdId)
    const departure = await connexion()
    const adding = await connexion()
    try {
      await departure.query('begin')
      await departure.query('select public.verrou_du_foyer($1)', [sam.householdId])
      await departure.query('update public.user_profile set household_id = $1 where id = $2',
        [leaver.householdId, leaver.userId])
      await adding.query('begin')
      const insertion = suivie(errorCode(addCook(adding, session, leaver.userId)))
      await attends(300)
      expect(insertion.fini, "l'ajout attend la fin du départ").toBe(false)
      await departure.query('commit')
      expect(await insertion.p).toBe('23514')
    } finally {
      await adding.query('rollback')
      await adding.end()
      await departure.end()
      await admin().auth.admin.deleteUser(leaver.userId)
      await admin().from('household').delete().eq('id', leaver.householdId)
    }
  })

  it("effacer le compte d'un cuisinier n'est jamais bloqué : il part de la session", async () => {
    const cook = await makeActor('cuisinier-efface-0330')
    const { error } = await admin().from('user_profile').update({ household_id: sam.householdId })
      .eq('id', cook.userId)
    expect(error).toBeNull()
    const session = await createSession(owner, sam.householdId, cook.userId)
    await addCook(owner, session, cook.userId)

    expect((await admin().auth.admin.deleteUser(cook.userId)).error).toBeNull()
    await admin().from('household').delete().eq('id', cook.householdId)

    const { rows } = await owner.query(
      `select c.person_id, c.present, c.departed_at is not null as departed, s.created_by
         from public.cook_session_cook c join public.cook_session s on s.id = c.session_id
        where c.session_id = $1`, [session])
    expect(rows).toEqual([{ person_id: null, present: false, departed: true, created_by: null }])
  })

  it("un cuisinier sans compte mis de côté n'est pas compté comme parti", async () => {
    const session = await createSession(owner, sam.householdId)
    await addCook(owner, session, null, 'Un ami')
    await owner.query(`update public.cook_session_cook set present = false where session_id = $1`, [session])
    expect(await cookRow(session, 'Un ami')).toEqual({ person_id: null, present: false, departed_at: null })
  })
})

describe("l'export du foyer", () => {
  it.each([
    ['cook_sessions', 'id'],
    ['cook_session_recipes', 'session_id'],
    ['cook_session_cooks', 'session_id'],
    ['cook_session_appliances', 'session_id'],
  ])('%s : les sessions du foyer, pas celles du voisin', async (key, column) => {
    const { data, error } = await sam.client.rpc('export_my_data')
    expect(error).toBeNull()
    const sessions = new Set((data[key] as Record<string, string>[]).map(row => row[column]))
    expect(sessions.has(samSession)).toBe(true)
    expect(sessions.has(neighbourSession)).toBe(false)
  })
})
