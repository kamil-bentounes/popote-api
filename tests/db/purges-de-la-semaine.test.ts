/**
 * Ce que la semaine ne garde pas (plan Semaine et Frigo, « Données personnelles » : conservation). Les opérations de la
 * semaine 30 jours (leur rejeu n'a plus de sens), « je ne note pas ce jour » 40 jours après le jour (le rattrapage ne
 * remonte que 7 jours), « Sam a mangé ta part » 30 jours après sa lecture. `private.purge_de_la_semaine(p_now, p_lot)`
 * efface au plus `p_lot` lignes par table et par passage : le job horaire vide un arriéré en plusieurs fois, sans
 * longue transaction.
 *
 * Chaque cas tourne dans une transaction annulée, en propriétaire ; « maintenant » est le dimanche 15 novembre 2026 à
 * 18 h (Paris = UTC+1).
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const MAINTENANT = '2026-11-15T18:00:00+01:00'
const LOT = 10_000

let c: pg.Client
let sam: Actor

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('purges-sam')
})
afterAll(async () => {
  await c.end()
})

async function annule(f: () => Promise<void>) {
  await c.query('begin')
  try { await f() } finally { await c.query('rollback') }
}

const purge = async (lot = LOT) => (await c.query(
  'select private.purge_de_la_semaine($1, $2) as n', [MAINTENANT, lot])).rows[0].n as number

async function uneOperation(creeeLe: string) {
  const id = randomUUID()
  await c.query(`insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
    values ($1, $2, $3, 'meal_change', decode(repeat('00', 32), 'hex'), $4)`, [id, sam.householdId, sam.userId, creeeLe])
  return id
}

const unJourNonNote = (day: string) => c.query(
  `insert into public.day_not_noted (person_id, day, created_at) values ($1, $2, '2026-09-01T12:00Z')`, [sam.userId, day])

async function uneNotice(luLe: string | null) {
  const id = randomUUID()
  await c.query(`insert into public.portion_taken_notice (id, household_id, owner_id, taken_by, dish_id, day, meal,
      created_at, read_at)
    values ($1, $2, $3, $3, $4, '2026-09-01', 'diner', '2026-09-01T19:00Z', $5)`,
  [id, sam.householdId, sam.userId, randomUUID(), luLe])
  return id
}

const restantes = async (table: string, colonne: string) => (await c.query(
  `select ${colonne} as v from public.${table} where ${table === 'day_not_noted' ? 'person_id' : 'household_id'} = $1
    order by 1`, [table === 'day_not_noted' ? sam.userId : sam.householdId])).rows.map(r => r.v)

describe('la purge de la semaine', () => {
  it('efface les opérations de plus de 30 jours, garde celle d’il y a 30 jours juste', () => annule(async () => {
    await uneOperation('2026-10-16T17:59:59+01:00')
    const juste = await uneOperation('2026-10-16T18:00:00+01:00')
    const recente = await uneOperation('2026-11-15T17:00:00+01:00')

    expect(await purge()).toBe(1)
    expect(await restantes('week_operation', 'id')).toEqual([juste, recente].sort())
  }))

  it('efface « je ne note pas ce jour » 40 jours après le jour, au jour de Paris', () => annule(async () => {
    // Le 15 novembre à Paris : le 5 octobre a 41 jours, le 6 octobre 40 jours tout juste.
    await unJourNonNote('2026-10-05')
    await unJourNonNote('2026-10-06')
    await unJourNonNote('2026-11-14')

    expect(await purge()).toBe(1)
    expect((await restantes('day_not_noted', 'day::text'))).toEqual(['2026-10-06', '2026-11-14'])
  }))

  it('le jour de Paris, pas celui d’UTC : à 0 h 30 à Paris, le jour a déjà changé', () => annule(async () => {
    await unJourNonNote('2026-10-06')

    const n = (await c.query('select private.purge_de_la_semaine($1, $2) as n',
      ['2026-11-16T00:30:00+01:00', LOT])).rows[0].n
    expect(n).toBe(1)
  }))

  it('efface une notice lue depuis plus de 30 jours, jamais une notice pas encore lue', () => annule(async () => {
    await uneNotice('2026-10-16T17:59:59+01:00')
    const juste = await uneNotice('2026-10-16T18:00:00+01:00')
    const jamaisLue = await uneNotice(null)

    expect(await purge()).toBe(1)
    expect(await restantes('portion_taken_notice', 'id')).toEqual([juste, jamaisLue].sort())
  }))

  it('par lots : un passage efface au plus le lot de chaque table, le suivant reprend le reste', () => annule(async () => {
    for (let i = 0; i < 3; i++) await uneOperation('2026-09-01T12:00:00+01:00')
    await unJourNonNote('2026-09-01')
    await unJourNonNote('2026-09-02')
    await unJourNonNote('2026-09-03')

    expect(await purge(2)).toBe(4)
    expect(await restantes('week_operation', 'id')).toHaveLength(1)
    expect(await restantes('day_not_noted', 'day')).toHaveLength(1)
    expect(await purge(2)).toBe(2)
    expect(await purge(2)).toBe(0)
  }))

  it('un lot nul ou négatif est refusé', () => annule(async () => {
    await expect(purge(0)).rejects.toMatchObject({ code: '22023' })
  }))

  it('est planifiée toutes les heures, et seul le propriétaire l’exécute', async () => {
    const { rows } = await c.query(`select schedule, command from cron.job where jobname = 'semaine-purge'`)
    expect(rows).toEqual([{ schedule: '47 * * * *', command: 'select private.purge_de_la_semaine(now(), 10000)' }])
    const { rows: droits } = await c.query(`select r.rolname from pg_roles r
      where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
        and has_function_privilege(r.oid, 'private.purge_de_la_semaine(timestamptz, integer)', 'execute')`)
    expect(droits).toEqual([])
  })
})
