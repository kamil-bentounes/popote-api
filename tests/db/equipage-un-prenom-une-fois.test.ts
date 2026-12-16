/**
 * Ce que la migration 0895 doit tenir : dans l'équipage d'une session, un invité ne porte pas le prénom d'un autre
 * cuisinier, membre ou invité. Sinon la frise aurait deux lignes « Sam » et le partage des gestes ne dirait plus
 * qui est qui. Les prénoms se comparent comme les noms d'aliments (`public.nom_comparable`) : sans casse, sans
 * accents, blancs réduits.
 */
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

type Result = { status: string, id?: string, version?: number }

let cook: Actor
let partner: Actor
let owner: pg.Client

async function newSession() {
  const { data, error } = await cook.client.rpc('cuisiner_cree_une_session',
    { p_id: crypto.randomUUID(), p_target: 8, p_day: null, p_reuse: false })
  expect(error).toBeNull()
  return (data as Result).id as string
}

async function sessionRow(id: string) {
  const { rows } = await owner.query(
    'select version, inputs_epoch::int from public.cook_session where id = $1', [id])
  return rows[0]
}

async function setCrew(session: string, cooks: unknown) {
  const { data, error } = await cook.client.rpc('cuisiner_pose_l_equipage', {
    p_session: session, p_version: (await sessionRow(session)).version, p_cooks: cooks, p_appliances: [],
  })
  expect(error).toBeNull()
  return data as Result
}

beforeAll(async () => {
  cook = await makeActor('cuisinier-prenom-0895')
  partner = await makeActor('conjoint-prenom-0895')
  const { error } = await admin().from('user_profile')
    .update({ household_id: cook.householdId, display_name: 'Léa' }).eq('id', partner.userId)
  expect(error, 'la conjointe doit rejoindre le foyer').toBeNull()
  owner = await connexion()
})

afterEach(async () => {
  await owner.query('delete from public.cook_session where household_id = $1', [cook.householdId])
})

afterAll(async () => {
  await owner.end()
})

describe('0895 · un prénom une fois dans l\'équipage', () => {
  it.each([
    ['le prénom d\'un membre qui cuisine', () => [{ person_id: partner.userId }, { name: 'Léa' }]],
    ['le prénom d\'un membre cité après lui', () => [{ name: 'Léa' }, { person_id: partner.userId }]],
    ['le prénom d\'un membre, autrement écrit', () => [{ person_id: partner.userId }, { name: ' lea ' }]],
    ['le prénom d\'un autre invité', () => [{ name: 'Max' }, { name: 'MAX' }]],
    ['un prénom aux blancs doublés', () => [{ name: 'Marie Jo' }, { name: 'marie  jo' }]],
  ])('refuse un invité qui porte %s, sans rien écrire', async (_, cooks) => {
    const session = await newSession()
    const before = await sessionRow(session)

    expect(await setCrew(session, cooks())).toEqual({ status: 'prenom_deja_la' })
    expect(await sessionRow(session)).toEqual(before)
  })

  it('accepte un invité qui porte le prénom d\'un membre qui ne cuisine pas', async () => {
    const session = await newSession()

    expect((await setCrew(session, [{ person_id: cook.userId }, { name: 'Léa' }])).status).toBe('ok')
  })

  it('accepte des invités aux prénoms voisins', async () => {
    const session = await newSession()

    expect((await setCrew(session, [{ name: 'Léa' }, { name: 'Léana' }, { name: 'Lé a' }])).status).toBe('ok')
  })
})
