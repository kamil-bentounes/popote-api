/**
 * Ce que les migrations 0337, 0338 et 0341 doivent tenir : les travaux du plan et les plans (spec § 10, amendements
 * A9, A12, A23, T3, T12). Demander un plan met en file un travail pour l'époque des entrées que la route a lue ; les
 * mêmes entrées partagent un travail, des entrées plus neuves remplacent les anciens. Le foyer lit ses travaux, ses
 * plans et les entrées de ses sessions, celles que lit le travailleur ; aucun client n'y écrit. La lecture des
 * entrées et la pose sont testées comme le travailleur les appelle (`tests/integration/test_plan_pose.py`).
 */
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { PLAN_VERSION, setCurrentPlan } from './helpers/cuisine'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

type Result = { status: string, job?: { id: string, state: string, error_code: string | null }, state?: string,
  epoch?: number, version?: string }

let cook: Actor
let partner: Actor
let neighbour: Actor
let owner: pg.Client

async function ask(actor: Actor, session: string, epoch: number, job: string = crypto.randomUUID()) {
  const { data, error } = await actor.client.rpc('cuisiner_demande_un_plan',
    { p_job: job, p_session: session, p_epoch: epoch })
  expect(error).toBeNull()
  return data as Result
}

/** Une session du foyer, menu validé et tout acheté : prête, sauf `menu` (elle naît au menu). */
async function readySession(actor: Actor = cook, state: 'menu' | 'ready' | 'cooking' = 'ready') {
  const { rows } = await owner.query(
    `insert into public.cook_session (id, household_id, created_by, target_servings, created_on)
     values (gen_random_uuid(), $1, $2, 4, current_date) returning id`, [actor.householdId, actor.userId])
  const session = rows[0].id as string
  for (const next of { menu: [], ready: ['ready'], cooking: ['ready', 'cooking'] }[state])
    await owner.query('update public.cook_session set state = $2 where id = $1', [session, next])
  return session
}

async function epochOf(session: string) {
  const { rows } = await owner.query('select inputs_epoch::int as epoch from public.cook_session where id = $1',
    [session])
  return rows[0].epoch as number
}

async function jobsOf(session: string) {
  const { rows } = await owner.query(
    `select id, kind, state, inputs_epoch::int as epoch, attempts, household_id, locked_until,
            finished_at is not null as finished
       from public.cook_job where session_id = $1 order by created_at, id`, [session])
  return rows
}

/** Le travail tel que le prendrait le travailleur : en cours, un essai, un bail de 90 s. */
async function markRunning(job: string) {
  await owner.query(
    `update public.cook_job set state = 'running', attempts = 1, locked_until = now() + interval '90 seconds'
      where id = $1`, [job])
}

beforeAll(async () => {
  cook = await makeActor('cuisinier-plan-0337')
  partner = await makeActor('conjoint-plan-0337')
  neighbour = await makeActor('voisin-plan-0337')
  const { error } = await admin().from('user_profile')
    .update({ household_id: cook.householdId }).eq('id', partner.userId)
  expect(error, 'le conjoint doit rejoindre le foyer').toBeNull()
  owner = await connexion()
})

afterEach(async () => {
  await owner.query('delete from public.cook_session where household_id = any($1)',
    [[cook.householdId, neighbour.householdId]])
})

afterAll(async () => {
  await owner.end()
})

describe('0337 · demander un plan', () => {
  it("met en file un travail pour l'époque lue, au foyer de la session", async () => {
    const session = await readySession()
    const job = crypto.randomUUID()

    expect(await ask(partner, session, await epochOf(session), job))
      .toEqual({ status: 'ok', job: { id: job, state: 'queued', error_code: null } })
    expect(await jobsOf(session)).toEqual([{
      id: job, kind: 'plan', state: 'queued', epoch: 0, attempts: 0, household_id: cook.householdId,
      locked_until: null, finished: false,
    }])
  })

  it('les mêmes entrées partagent un travail : une seconde demande rend le premier', async () => {
    const session = await readySession()
    const first = (await ask(cook, session, 0)).job!.id
    await markRunning(first)

    expect(await ask(partner, session, 0)).toEqual({ status: 'ok', job: { id: first, state: 'running', error_code: null } })
    expect(await jobsOf(session)).toHaveLength(1)
  })

  it('deux demandes simultanées des deux téléphones ne font qu’un travail', async () => {
    const session = await readySession()

    const [fromCook, fromPartner] = await Promise.all([ask(cook, session, 0), ask(partner, session, 0)])

    expect(fromCook.status).toBe('ok')
    expect(fromPartner.status).toBe('ok')
    expect(fromPartner.job!.id).toBe(fromCook.job!.id)
    expect(await jobsOf(session)).toHaveLength(1)
  })

  it('des entrées plus neuves remplacent le travail en attente et celui qui tourne', async () => {
    const session = await readySession()
    const running = (await ask(cook, session, 0)).job!.id
    await markRunning(running)
    await owner.query('update public.cook_session set inputs_epoch = 1 where id = $1', [session])
    const queued = (await ask(cook, session, 1)).job!.id
    await owner.query('update public.cook_session set inputs_epoch = 2 where id = $1', [session])

    const latest = await ask(cook, session, 2)

    expect(latest.status).toBe('ok')
    expect((await jobsOf(session)).map(({ id, state, epoch, locked_until, finished }) =>
      ({ id, state, epoch, locked_until, finished }))).toEqual([
      { id: running, state: 'superseded', epoch: 0, locked_until: null, finished: true },
      { id: queued, state: 'superseded', epoch: 1, locked_until: null, finished: true },
      { id: latest.job!.id, state: 'queued', epoch: 2, locked_until: null, finished: false },
    ])
  })

  it('rejouée, la demande rend son travail, même remplacé depuis, sans rien écrire', async () => {
    const session = await readySession()
    const job = crypto.randomUUID()
    await ask(cook, session, 0, job)
    await owner.query('update public.cook_session set inputs_epoch = 1 where id = $1', [session])
    await ask(cook, session, 1)

    expect(await ask(partner, session, 0, job))
      .toEqual({ status: 'replay', job: { id: job, state: 'superseded', error_code: null } })
    expect(await jobsOf(session)).toHaveLength(2)
  })

  it("une clé déjà prise par un autre foyer ou une autre session est refusée, sans dire à qui", async () => {
    const theirs = await readySession(neighbour)
    const job = (await ask(neighbour, theirs, 0)).job!.id
    const mine = await readySession()
    const other = await readySession()
    const mineJob = (await ask(cook, other, 0)).job!.id

    expect(await ask(cook, mine, 0, job)).toEqual({ status: 'identifiant_pris' })
    expect(await ask(cook, mine, 0, mineJob)).toEqual({ status: 'identifiant_pris' })
    expect(await jobsOf(mine)).toEqual([])
  })

  it("une session d'un autre foyer répond comme une inconnue", async () => {
    const theirs = await readySession(neighbour)

    expect(await ask(cook, theirs, 0)).toEqual({ status: 'session_introuvable' })
    expect(await ask(cook, crypto.randomUUID(), 0)).toEqual({ status: 'session_introuvable' })
    expect(await jobsOf(theirs)).toEqual([])
  })

  it.each(['menu', 'cooking'] as const)("une session « %s » ne demande pas de plan", async state => {
    const session = await readySession(cook, state)

    expect(await ask(cook, session, 0)).toEqual({ status: 'session_etat_incompatible', state })
  })

  it("des entrées lues avant un changement sont périmées : la route relit et redemande", async () => {
    const session = await readySession()
    await owner.query('update public.cook_session set inputs_epoch = 3 where id = $1', [session])

    expect(await ask(cook, session, 2)).toEqual({ status: 'entrees_perimees', epoch: 3 })
    expect(await jobsOf(session)).toEqual([])
  })

  it('un plan déjà posé pour ces entrées se rend tout de suite, sans travail', async () => {
    const session = await readySession()
    await setCurrentPlan(owner, session)

    expect(await ask(cook, session, 0)).toEqual({ status: 'plan_a_jour', version: PLAN_VERSION })
    expect(await jobsOf(session)).toEqual([])
  })

  it.each([
    ['sans clé', { p_job: null }],
    ['sans session', { p_session: null }],
    ['sans époque', { p_epoch: null }],
  ])('%s : parametre_invalide', async (_, override) => {
    const session = await readySession()
    const { data, error } = await cook.client.rpc('cuisiner_demande_un_plan',
      { p_job: crypto.randomUUID(), p_session: session, p_epoch: 0, ...override })
    expect(error).toBeNull()
    expect(data).toEqual({ status: 'parametre_invalide' })
  })
})

describe('0337 · la table des travaux', () => {
  it('le foyer lit ses travaux, le voisin ne les lit pas', async () => {
    const session = await readySession()
    const job = (await ask(cook, session, 0)).job!.id

    const fromPartner = await partner.client.from('cook_job').select('id').eq('id', job)
    expect(fromPartner.data).toEqual([{ id: job }])
    const fromNeighbour = await neighbour.client.from('cook_job').select('id').eq('id', job)
    expect(fromNeighbour.error).toBeNull()
    expect(fromNeighbour.data).toEqual([])
  })

  it("aucun client n'écrit en direct (42501)", async () => {
    const session = await readySession()
    const job = (await ask(cook, session, 0)).job!.id

    const inserted = await cook.client.from('cook_job').insert({
      session_id: session, household_id: cook.householdId, kind: 'plan', inputs_epoch: 0,
    })
    expect(inserted.error?.code).toBe('42501')
    expect((await cook.client.from('cook_job').update({ state: 'done' }).eq('id', job)).error?.code).toBe('42501')
    expect((await cook.client.from('cook_job').delete().eq('id', job)).error?.code).toBe('42501')
  })

  it("seul `authenticated` a un droit, la lecture", async () => {
    const { rows } = await owner.query(
      `select r.role, p.privilege
         from unnest(array['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']) r (role)
         cross join unnest(array['select', 'insert', 'update', 'delete', 'truncate', 'references', 'trigger']) p (privilege)
        where has_table_privilege(r.role, 'public.cook_job', p.privilege)`)
    expect(rows).toEqual([{ role: 'authenticated', privilege: 'select' }])
  })

  describe('les lignes refusées', () => {
    const row = (session: string, household: string, overrides: Record<string, unknown> = {}) => ({
      id: crypto.randomUUID(), session_id: session, household_id: household, kind: 'plan', inputs_epoch: 0,
      ...overrides,
    })
    const running = { state: 'running', attempts: 1, locked_until: new Date() }
    const ANY_HASH = '0'.repeat(64)

    it.each<[string, Record<string, unknown>, string]>([
      ['un genre inconnu', { kind: 'menu' }, '23514'],
      ['un état inconnu', { state: 'paused' }, '23514'],
      ['un travail en cours sans bail', { state: 'running', attempts: 1 }, '23514'],
      ['un bail sur un travail en attente', { locked_until: new Date() }, '23514'],
      ['un échec sans code', { state: 'failed', finished_at: new Date() }, '23514'],
      ['un code inconnu', { state: 'failed', error_code: 'boom', finished_at: new Date() }, '23514'],
      ["un code sur un travail qui n'a pas échoué", { error_code: 'trop_gros' }, '23514'],
      ['un travail fini sans heure de fin', { state: 'done' }, '23514'],
      ['une heure de fin sur un travail en attente', { finished_at: new Date() }, '23514'],
      ['un quatrième essai', { ...running, attempts: 4 }, '23514'],
      ['une époque négative', { inputs_epoch: -1 }, '23514'],
      ['un aperçu sans son menu', { kind: 'preview' }, '23514'],
      ['un menu sur un plan', { menu_hash: ANY_HASH }, '23514'],
      ["un temps sur un aperçu qui n'est pas fini", { kind: 'preview', menu_hash: ANY_HASH, preview_minutes: 5 }, '23514'],
    ])('%s', async (_, overrides, code) => {
      const session = await readySession()
      await expect(insertJob(row(session, cook.householdId, overrides))).rejects.toMatchObject({ code })
    })

    it('un second travail en attente du même genre pour la session (23505)', async () => {
      const session = await readySession()
      await insertJob(row(session, cook.householdId))
      await expect(insertJob(row(session, cook.householdId))).rejects.toMatchObject({ code: '23505' })
      await insertJob(row(session, cook.householdId, { kind: 'preview', menu_hash: ANY_HASH }))
    })

    it('un second travail en cours pour le foyer, même sur une autre session (23505)', async () => {
      await insertJob(row(await readySession(), cook.householdId, running))
      await expect(insertJob(row(await readySession(), cook.householdId, running)))
        .rejects.toMatchObject({ code: '23505' })
      await insertJob(row(await readySession(neighbour), neighbour.householdId, running))
    })

    async function insertJob(values: Record<string, unknown>) {
      const columns = Object.keys(values)
      await owner.query(
        `insert into public.cook_job (${columns.join(', ')}) values (${columns.map((_, index) => `$${index + 1}`)})`,
        Object.values(values))
    }
  })

  it('les travaux partent avec leur session', async () => {
    const session = await readySession()
    await ask(cook, session, 0)

    await owner.query('delete from public.cook_session where id = $1', [session])

    expect(await jobsOf(session)).toEqual([])
  })

  it("l'export du foyer porte ses travaux, pas ceux du voisin", async () => {
    const job = (await ask(cook, await readySession(), 0)).job!.id
    const theirs = (await ask(neighbour, await readySession(neighbour), 0)).job!.id

    const { data, error } = await partner.client.rpc('export_my_data')

    expect(error).toBeNull()
    const exported = (data.cook_jobs as { id: string }[]).map(row => row.id)
    expect(exported).toContain(job)
    expect(exported).not.toContain(theirs)
  })
})

describe('0338 · les plans', () => {
  it('le foyer lit ses plans, le voisin ne les lit pas', async () => {
    const plan = await setCurrentPlan(owner, await readySession())

    const fromPartner = await partner.client.from('cook_plan').select('id, version').eq('id', plan)
    expect(fromPartner.data).toEqual([{ id: plan, version: PLAN_VERSION }])
    const fromNeighbour = await neighbour.client.from('cook_plan').select('id').eq('id', plan)
    expect(fromNeighbour.error).toBeNull()
    expect(fromNeighbour.data).toEqual([])
  })

  it("aucun client n'écrit en direct (42501)", async () => {
    const session = await readySession()
    const plan = await setCurrentPlan(owner, session)

    const inserted = await cook.client.from('cook_plan').insert({
      session_id: session, household_id: cook.householdId, version: 'f'.repeat(32), inputs_epoch: 0, chain_gap: 2,
      steps: [], phrases: [], no_plan_reason: 'not_found',
    })
    expect(inserted.error?.code).toBe('42501')
    expect((await cook.client.from('cook_plan').update({ chain_gap: 5 }).eq('id', plan)).error?.code).toBe('42501')
    expect((await cook.client.from('cook_plan').delete().eq('id', plan)).error?.code).toBe('42501')
  })

  it("seul `authenticated` a un droit, la lecture", async () => {
    const { rows } = await owner.query(
      `select r.role, p.privilege
         from unnest(array['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']) r (role)
         cross join unnest(array['select', 'insert', 'update', 'delete', 'truncate', 'references', 'trigger']) p (privilege)
        where has_table_privilege(r.role, 'public.cook_plan', p.privilege)`)
    expect(rows).toEqual([{ role: 'authenticated', privilege: 'select' }])
  })

  it.each([
    ['cuisiner_lit_les_entrees', { p_job: crypto.randomUUID(), p_attempt: 1 }],
    ['cuisiner_pose_le_plan', { p_job: crypto.randomUUID(), p_attempt: 1, p_plan: {} }],
  ])("un client n'appelle pas %s, réservée au travailleur (42501)", async (name, parameters) => {
    const { error } = await cook.client.rpc(name, parameters)
    expect(error?.code).toBe('42501')
  })

  it("l'export du foyer porte ses plans, pas ceux du voisin", async () => {
    const plan = await setCurrentPlan(owner, await readySession())
    const theirs = await setCurrentPlan(owner, await readySession(neighbour))

    const { data, error } = await partner.client.rpc('export_my_data')

    expect(error).toBeNull()
    const exported = (data.cook_plans as { id: string }[]).map(row => row.id)
    expect(exported).toContain(plan)
    expect(exported).not.toContain(theirs)
  })
})

describe('0341 · les entrées d’une session', () => {
  /** Une session prête : une recette de deux étapes au menu, un cuisinier invité, le four. */
  async function kitchen(actor: Actor) {
    const session = await readySession(actor)
    const { rows } = await owner.query(
      `insert into public.recipe (title, origin, visibility, owner_household_id, yield_servings)
       values ('Soupe', 'manuelle', 'privee', $1, 2) returning id`, [actor.householdId])
    const recipe = rows[0].id as string
    await owner.query(
      `insert into public.recipe_step (recipe_id, ordinal, text, load_type, duration_min, appliance_type)
       values ($1, 1, 'Couper', 'actif', 5, null), ($1, 2, 'Cuire', 'passif', null, 'four')`, [recipe])
    await owner.query(
      `insert into public.cook_session_recipe (session_id, recipe_id, servings, position) values ($1, $2, 4, 0)`,
      [session, recipe])
    await owner.query(
      `insert into public.cook_session_cook (session_id, display_name, rank, present) values ($1, 'Invité', 1, true)`,
      [session])
    await owner.query(
      `insert into public.cook_session_appliance (session_id, appliance_code, places, available)
       values ($1, 'four', 1, true)`, [session])
    return { session, recipe }
  }

  async function readAsWorker(session: string) {
    const job = crypto.randomUUID()
    await owner.query(
      `insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch, state, attempts, locked_until)
       select $1, s.id, s.household_id, 'plan', s.inputs_epoch, 'running', 1, now() + interval '90 seconds'
         from public.cook_session s where s.id = $2`, [job, session])
    const { rows } = await owner.query('select public.cuisiner_lit_les_entrees($1, 1) as read', [job])
    return rows[0].read
  }

  it('le foyer lit les entrées que lit le travailleur', async () => {
    const { session, recipe } = await kitchen(cook)

    const { data, error } = await partner.client.rpc('cuisiner_entrees_de_la_session', { p_session: session })

    expect(error).toBeNull()
    expect(data).toEqual({
      session_id: session,
      epoch: 0,
      menu: [{
        recipe_id: recipe,
        servings: 4,
        recipe: {
          yield_servings: 2,
          foods: {},
          steps: [
            { rank: 1, load_type: 'actif', minutes: 5, scale_rule: null, appliance: null, temperature: null,
              chained: false, depends_on: [], food: null, gesture: null, cut: null, household_minutes: null,
              hands_minutes: null, text: 'Couper' },
            { rank: 2, load_type: 'passif', minutes: null, scale_rule: null, appliance: 'four', temperature: null,
              chained: false, depends_on: [], food: null, gesture: null, cut: null, household_minutes: null,
              hands_minutes: null, text: 'Cuire' },
          ],
        },
      }],
      cooks: [1],
      appliances: { four: 1 },
    })
    expect(await readAsWorker(session)).toEqual({ status: 'ok', inputs: data })
  })

  it("une session d'un autre foyer se lit nulle, comme une inconnue", async () => {
    const { session } = await kitchen(cook)

    for (const id of [session, crypto.randomUUID()]) {
      const { data, error } = await neighbour.client.rpc('cuisiner_entrees_de_la_session', { p_session: id })
      expect(error).toBeNull()
      expect(data).toBeNull()
    }
  })

  it('seul `authenticated` appelle la lecture des entrées, seul le travailleur celle de son travail', async () => {
    const { rows } = await owner.query(
      `select r.role, f.name
         from unnest(array['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']) r (role)
         cross join unnest(array['public.cuisiner_entrees_de_la_session(uuid)',
                                 'public.cuisiner_lit_les_entrees(uuid, integer)']) f (name)
        where has_function_privilege(r.role, f.name, 'execute')
        order by f.name, r.role`)
    expect(rows).toEqual([
      { role: 'authenticated', name: 'public.cuisiner_entrees_de_la_session(uuid)' },
      { role: 'popote_api', name: 'public.cuisiner_lit_les_entrees(uuid, integer)' },
    ])
  })
})
