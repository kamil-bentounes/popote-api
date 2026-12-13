/**
 * Ce que la migration 0340 doit tenir : l'équipage d'une session (spec § 10.1, K9). Qui cuisine (un à quatre :
 * un membre du foyer, ou un prénom de 1 à 40 caractères) et avec quoi (un appareil du catalogue, 1 à 8 places,
 * allumé ou non), posés d'un bloc à la version lue, avant la cuisine. Poser l'équipage oublie le plan et avance
 * l'époque des entrées ; reposer le même équipage ne change rien, quelle que soit la version.
 */
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { setCurrentPlan } from './helpers/cuisine'
import { admin, makeActor, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

type Cook = { person_id: string } | { name: string }
type Appliance = { code: string, places: number, available: boolean }
type Result = { status: string, id?: string, version?: number, state?: string }

let cook: Actor
let partner: Actor
let neighbour: Actor
let owner: pg.Client

const OVEN: Appliance = { code: 'four', places: 2, available: true }
const HOBS: Appliance = { code: 'plaques', places: 4, available: false }

async function newSession() {
  const { data, error } = await cook.client.rpc('cuisiner_cree_une_session',
    { p_id: crypto.randomUUID(), p_target: 8, p_day: null, p_reuse: false })
  expect(error).toBeNull()
  return (data as Result).id as string
}

async function sessionRow(id: string) {
  const { rows } = await owner.query(
    'select state, version, plan_version, current_plan_id, inputs_epoch::int from public.cook_session where id = $1',
    [id])
  return rows[0]
}

async function setCrew(actor: Actor, session: string, cooks: unknown, appliances: unknown, version?: number) {
  const { data, error } = await actor.client.rpc('cuisiner_pose_l_equipage', {
    p_session: session, p_version: version ?? (await sessionRow(session)).version, p_cooks: cooks,
    p_appliances: appliances,
  })
  expect(error).toBeNull()
  return data as Result
}

async function crew(session: string) {
  const cooks = await owner.query(
    `select person_id, display_name, added_by, rank, present from public.cook_session_cook
      where session_id = $1 order by rank`, [session])
  const appliances = await owner.query(
    `select appliance_code, places, available from public.cook_session_appliance
      where session_id = $1 order by appliance_code`, [session])
  return { cooks: cooks.rows, appliances: appliances.rows }
}

const me = (): Cook => ({ person_id: cook.userId })

beforeAll(async () => {
  cook = await makeActor('cuisinier-equipage-0340')
  partner = await makeActor('conjoint-equipage-0340')
  neighbour = await makeActor('voisin-equipage-0340')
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

describe('0340 · poser l\'équipage', () => {
  it('pose les cuisiniers dans l\'ordre et les appareils, oublie le plan et avance l\'époque', async () => {
    const session = await newSession()
    await setCurrentPlan(owner, session)
    const before = await sessionRow(session)

    expect(await setCrew(partner, session, [me(), { name: '  Max ' }, { person_id: partner.userId }], [OVEN, HOBS]))
      .toEqual({ status: 'ok', id: session, version: before.version + 1, state: 'menu' })

    expect(await crew(session)).toEqual({
      cooks: [
        { person_id: cook.userId, display_name: null, added_by: partner.userId, rank: 1, present: true },
        { person_id: null, display_name: 'Max', added_by: partner.userId, rank: 2, present: true },
        { person_id: partner.userId, display_name: null, added_by: partner.userId, rank: 3, present: true },
      ],
      appliances: [
        { appliance_code: 'four', places: 2, available: true },
        { appliance_code: 'plaques', places: 4, available: false },
      ],
    })
    expect(await sessionRow(session)).toMatchObject({
      state: 'menu', plan_version: null, current_plan_id: null, inputs_epoch: before.inputs_epoch + 1,
    })
  })

  it('remplace l\'équipage d\'avant : ce qui n\'est plus dit n\'est plus là', async () => {
    const session = await newSession()
    await setCrew(cook, session, [{ name: 'Max' }, me()], [OVEN, HOBS])

    await setCrew(cook, session, [me()], [{ code: 'autocuiseur', places: 1, available: true }])

    expect(await crew(session)).toEqual({
      cooks: [{ person_id: cook.userId, display_name: null, added_by: cook.userId, rank: 1, present: true }],
      appliances: [{ appliance_code: 'autocuiseur', places: 1, available: true }],
    })
  })

  it('ne change rien pour le même équipage, même à une version périmée : la réponse perdue se rejoue', async () => {
    const session = await newSession()
    const posed = await setCrew(cook, session, [me(), { name: 'Max' }], [OVEN])
    await setCurrentPlan(owner, session)
    const before = await sessionRow(session)

    expect(await setCrew(partner, session, [{ person_id: cook.userId.toUpperCase() }, { name: 'Max ' }], [OVEN],
      (posed.version as number) - 1))
      .toEqual({ status: 'ok', id: session, version: before.version, state: 'menu' })
    expect(await sessionRow(session)).toEqual(before)
    expect((await crew(session)).cooks.map(c => c.added_by)).toEqual([cook.userId, cook.userId])
  })

  it('refuse une version périmée et la rend', async () => {
    const session = await newSession()
    const { version } = await sessionRow(session)
    await setCrew(cook, session, [me()], [OVEN])

    expect(await setCrew(partner, session, [{ person_id: partner.userId }], [OVEN], version))
      .toEqual({ status: 'version_perimee', version: version + 1 })
  })

  it('pose l\'équipage d\'une session aux courses ou prête, sans changer son état', async () => {
    const session = await newSession()
    for (const state of ['shopping', 'ready']) {
      await owner.query('update public.cook_session set state = $2 where id = $1', [session, state])
      expect(await setCrew(cook, session, [{ name: state }], [])).toMatchObject({ status: 'ok', state })
    }
  })

  it('ne touche plus à l\'équipage une fois la cuisine lancée', async () => {
    const session = await newSession()
    await setCrew(cook, session, [me()], [OVEN])
    await owner.query(`update public.cook_session set state = 'ready' where id = $1`, [session])
    await owner.query(`update public.cook_session set state = 'cooking' where id = $1`, [session])

    expect(await setCrew(cook, session, [me(), { name: 'Max' }], [OVEN]))
      .toEqual({ status: 'session_etat_incompatible', state: 'cooking' })
    expect((await crew(session)).cooks).toHaveLength(1)
  })

  it('ne trouve pas la session d\'un autre foyer', async () => {
    const session = await newSession()

    expect(await setCrew(neighbour, session, [{ person_id: neighbour.userId }], []))
      .toEqual({ status: 'session_introuvable' })
  })

  it('refuse une personne qui n\'est pas du foyer', async () => {
    const session = await newSession()

    expect(await setCrew(cook, session, [me(), { person_id: neighbour.userId }], [OVEN]))
      .toEqual({ status: 'cuisinier_hors_du_foyer' })
    expect(await setCrew(cook, session, [{ person_id: crypto.randomUUID() }], [OVEN]))
      .toEqual({ status: 'cuisinier_hors_du_foyer' })
    expect((await crew(session)).cooks).toEqual([])
  })

  it.each([
    ['aucun cuisinier', [], [OVEN]],
    ['cinq cuisiniers', ['A', 'B', 'C', 'D', 'E'].map(name => ({ name })), [OVEN]],
    ['des cuisiniers qui ne sont pas une liste', { name: 'Max' }, [OVEN]],
    ['un cuisinier qui n\'est pas un objet', ['Max'], [OVEN]],
    ['un prénom vide', [{ name: ' \t ' }], [OVEN]],
    ['un prénom de 41 caractères', [{ name: 'x'.repeat(41) }], [OVEN]],
    ['un prénom qui n\'est pas un texte', [{ name: 12 }], [OVEN]],
    ['un compte et un prénom à la fois', [{ person_id: crypto.randomUUID(), name: 'Max' }], [OVEN]],
    ['un champ inconnu', [{ name: 'Max', role: 'chef' }], [OVEN]],
    ['un identifiant mal formé', [{ person_id: 'moi' }], [OVEN]],
    ['la même personne deux fois', 'twice', [OVEN]],
    ['des appareils qui ne sont pas une liste', [{ name: 'Max' }], OVEN],
    ['un appareil hors du catalogue', [{ name: 'Max' }], [{ code: 'barbecue', places: 1, available: true }]],
    ['zéro place', [{ name: 'Max' }], [{ ...OVEN, places: 0 }]],
    ['neuf places', [{ name: 'Max' }], [{ ...OVEN, places: 9 }]],
    ['des places qui ne sont pas un entier', [{ name: 'Max' }], [{ ...OVEN, places: 1.5 }]],
    ['des places écrites en texte', [{ name: 'Max' }], [{ ...OVEN, places: '2' }]],
    ['un appareil allumé à moitié', [{ name: 'Max' }], [{ ...OVEN, available: 'oui' }]],
    ['un appareil sans ses places', [{ name: 'Max' }], [{ code: 'four', available: true }]],
    ['le même appareil deux fois', [{ name: 'Max' }], [OVEN, { ...OVEN, places: 1 }]],
  ])('refuse %s', async (_, cooks, appliances) => {
    const session = await newSession()
    const before = await sessionRow(session)
    const given = cooks === 'twice' ? [me(), me()] : cooks

    expect(await setCrew(cook, session, given, appliances)).toEqual({ status: 'parametre_invalide' })
    expect(await sessionRow(session)).toEqual(before)
  })

  it('refuse une session ou une version absente', async () => {
    const session = await newSession()
    const call = (args: Record<string, unknown>) => cook.client.rpc('cuisiner_pose_l_equipage',
      { p_session: session, p_version: 1, p_cooks: [me()], p_appliances: [], ...args })

    expect((await call({ p_session: null })).data).toEqual({ status: 'parametre_invalide' })
    expect((await call({ p_version: null })).data).toEqual({ status: 'parametre_invalide' })
    expect((await call({ p_appliances: null })).data).toEqual({ status: 'parametre_invalide' })
  })

  it('accepte quatre cuisiniers et le catalogue entier', async () => {
    const session = await newSession()
    const { rows } = await owner.query('select code from public.appliance_catalog')
    const catalogue = rows.map(({ code }) => ({ code, places: 8, available: true }))

    expect((await setCrew(cook, session, [me(), { name: 'A' }, { name: 'B' }, { name: 'x'.repeat(40) }], catalogue))
      .status).toBe('ok')
    expect((await crew(session)).appliances).toHaveLength(catalogue.length)
  })

  it('fait attendre un second téléphone sur le foyer : il voit la version périmée', async () => {
    const session = await newSession()
    const { version } = await sessionRow(session)
    const first = await connexion()
    const second = await connexion()
    try {
      await commeLui(first, cook.userId)
      await commeLui(second, partner.userId)
      const call = 'select public.cuisiner_pose_l_equipage($1, $2, $3, $4) as r'
      const { rows } = await first.query(call, [session, version, JSON.stringify([me()]), JSON.stringify([OVEN])])
      expect(rows[0].r.status).toBe('ok')

      const late = suivie(second.query(call,
        [session, version, JSON.stringify([{ person_id: partner.userId }]), JSON.stringify([HOBS])]))
      await attends(300)
      expect(late.fini, 'le second attend le premier').toBe(false)
      await first.query('commit')

      expect((await late.p).rows[0].r).toEqual({ status: 'version_perimee', version: version + 1 })
      await second.query('commit')
    } finally {
      await first.end()
      await second.end()
    }
  })

  it('prend le foyer avant la session : qui tient le foyer puis écrit la session ne s\'interbloque pas', async () => {
    const session = await newSession()
    const { version } = await sessionRow(session)
    const holder = await connexion()
    const setter = await connexion()
    try {
      await holder.query('begin')
      await holder.query('select public.verrou_du_foyer($1)', [cook.householdId])
      await commeLui(setter, cook.userId)
      const late = suivie(setter.query('select public.cuisiner_pose_l_equipage($1, $2, $3, $4) as r',
        [session, version, JSON.stringify([me()]), JSON.stringify([OVEN])]))
      await attends(300)
      expect(late.fini, 'la pose attend le foyer').toBe(false)

      await holder.query('update public.cook_session set target_servings = 5 where id = $1', [session])
      await holder.query('commit')

      expect((await late.p).rows[0].r).toEqual({ status: 'version_perimee', version: version + 1 })
      await setter.query('commit')
    } finally {
      await holder.end()
      await setter.end()
    }
  })
})
