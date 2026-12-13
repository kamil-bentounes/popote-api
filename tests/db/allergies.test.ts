/**
 * Ce que la migration 0265 doit tenir : `food_allergen` est un référentiel, une ligne par aliment lu par les règles,
 * que tout authentifié lit et que seul le rôle de service écrit ; les deux fonctions que le filtre lit gardent leur
 * signature et ne rendent rien tant que personne du foyer n'a répondu (leur corps est celui de 0350, prouvé par
 * `test_ce_que_je_mange.py` ; qu'aucun rôle ne les appelle en direct, `test_surface.py` le tient).
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

let sam: Actor
let owner: pg.Client
let foodId: string

beforeAll(async () => {
  sam = await makeActor('sam-allergies')
  owner = await connexion()
  const { data, error } = await admin().from('food')
    .insert({ source: 'off', source_code: `test-allergies-${crypto.randomUUID()}`, name: 'Banc 0265' })
    .select('id').single()
  expect(error).toBeNull()
  foodId = data!.id
})

afterAll(async () => {
  await admin().from('food').delete().eq('id', foodId)
  await owner.end()
})

describe('food_allergen', () => {
  it('se lit par tout authentifié, pas par un anonyme', async () => {
    expect((await admin().from('food_allergen')
      .insert({ food_id: foodId, contains: ['peanut'], unverifiable: ['milk', 'egg'] })).error).toBeNull()

    const { data, error } = await sam.client.from('food_allergen').select('contains, unverifiable').eq('food_id', foodId)
    expect(error).toBeNull()
    expect(data).toEqual([{ contains: ['peanut'], unverifiable: ['milk', 'egg'] }])

    const { rows } = await owner.query(
      `select has_table_privilege('anon', 'public.food_allergen', 'select') as anon_reads`)
    expect(rows[0].anon_reads).toBe(false)
  })

  it('dit chaque aliment en une ligne', async () => {
    const { error } = await admin().from('food_allergen').insert({ food_id: foodId, contains: [], unverifiable: [] })
    expect(error?.code).toBe('23505')
  })

  it("n'accepte que les quatorze allergènes, chacun d'un seul côté, et toujours les deux listes", async () => {
    const { data: other } = await admin().from('food')
      .insert({ source: 'off', source_code: `test-allergies-${crypto.randomUUID()}`, name: 'Banc 0265 ter' })
      .select('id').single()
    for (const [row, code] of [
      [{ contains: ['arachide'], unverifiable: [] }, '23514'],
      [{ contains: [], unverifiable: ['traces'] }, '23514'],
      [{ contains: ['milk'], unverifiable: ['milk'] }, '23514'],
      [{ contains: [null], unverifiable: [] }, '23514'],
      [{ contains: [], unverifiable: [null] }, '23514'],
      [{ contains: null, unverifiable: [] }, '23502'],
      [{ contains: [] }, '23502'],
      [{ unverifiable: [] }, '23502'],
    ] as const) {
      const { error } = await admin().from('food_allergen').insert({ food_id: other!.id, ...row })
      expect(error?.code, JSON.stringify(row)).toBe(code)
    }
    await admin().from('food').delete().eq('id', other!.id)
  })

  it("part avec l'aliment", async () => {
    const { data: other } = await admin().from('food')
      .insert({ source: 'off', source_code: `test-allergies-${crypto.randomUUID()}`, name: 'Banc 0265 bis' })
      .select('id').single()
    expect((await admin().from('food_allergen')
      .insert({ food_id: other!.id, contains: ['egg'], unverifiable: [] })).error).toBeNull()

    await admin().from('food').delete().eq('id', other!.id)

    const { count } = await admin().from('food_allergen').select('*', { count: 'exact', head: true })
      .eq('food_id', other!.id)
    expect(count).toBe(0)
  })
})

describe('les allergies du foyer', () => {
  it('gardent la signature que le filtre lit', async () => {
    const { rows } = await owner.query(
      `select p.proname as name, pg_get_function_identity_arguments(p.oid) as arguments,
              pg_get_function_result(p.oid) as result
         from pg_proc p where p.pronamespace = 'private'::regnamespace
          and p.proname in ('allergies_du_foyer', 'allergies_connues')
        order by p.proname`)
    expect(rows).toEqual([
      { name: 'allergies_connues', arguments: 'p_household uuid', result: 'boolean' },
      { name: 'allergies_du_foyer', arguments: 'p_household uuid', result: 'TABLE(allergen text)' },
    ])
  })

  it("ne connaissent aucune allergie tant que personne n'a répondu", async () => {
    const allergies = await owner.query('select * from private.allergies_du_foyer($1)', [sam.householdId])
    expect(allergies.rows).toEqual([])
    const known = await owner.query('select private.allergies_connues($1) as known', [sam.householdId])
    expect(known.rows[0].known).toBe(false)
  })
})
