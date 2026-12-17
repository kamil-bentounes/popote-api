/**
 * Ce que la migration 0370 doit tenir : l'état gardé de la liste du foyer, les remplacements et les « Je les ai » d'une
 * session, lus par le foyer, écrits par aucun client, et des gardes qui tiennent aussi contre les fonctions qui les
 * écriront (C3, C4). Plus deux colonnes neuves de l'ancien monde : `stock_item.shopping_line_id`, `portion.cook_session_id`.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const READABLE = ['shopping_line', 'cook_substitution', 'cook_need_override'] as const

let sam: Actor
let lea: Actor
let neighbour: Actor
let owner: pg.Client
let samSession: string
let neighbourSession: string
let rice: string
let leek: string

async function createSession(household: string) {
  const { rows } = await owner.query(
    `insert into public.cook_session (id, household_id, target_servings, created_on)
     values (gen_random_uuid(), $1, 4, current_date) returning id`, [household])
  return rows[0].id as string
}

async function createFood(name: string) {
  const { rows } = await owner.query(
    `insert into public.food (source, source_code, name) values ('ciqual', $1, $2) returning id`,
    [`banc-0370-${crypto.randomUUID()}`, name])
  return rows[0].id as string
}

const addLine = (household: string, food: string, columns: Record<string, unknown> = {}) => {
  const names = ['household_id', 'line_key', 'food_id', 'label', ...Object.keys(columns)]
  const values = [household, `food:${food}`, food, 'Riz', ...Object.values(columns)]
  return owner.query(
    `insert into public.shopping_line (${names.join(', ')})
     values (${names.map((_, index) => `$${index + 1}`).join(', ')}) returning version`, values)
}

/** Le code d'erreur de la requête, ou nul ; la transaction reste utilisable. */
async function attempt(sql: string, parameters: unknown[] = []) {
  await owner.query('savepoint attempt')
  try {
    await owner.query(sql, parameters)
    await owner.query('release savepoint attempt')
    return null
  } catch (error) {
    await owner.query('rollback to savepoint attempt')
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

beforeAll(async () => {
  sam = await makeActor('sam-liste-0370')
  lea = await makeActor('lea-liste-0370')
  neighbour = await makeActor('voisin-liste-0370')
  const { error } = await admin().from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)
  expect(error, 'Léa doit rejoindre le foyer de Sam').toBeNull()
  owner = await connexion()
  rice = await createFood('Riz du banc 0370')
  leek = await createFood('Poireau du banc 0370')
  samSession = await createSession(sam.householdId)
  neighbourSession = await createSession(neighbour.householdId)
  for (const [household, session] of [[sam.householdId, samSession], [neighbour.householdId, neighbourSession]]) {
    await addLine(household, rice)
    await owner.query(
      `insert into public.cook_substitution (session_id, recipe_id, from_food_id, to_food_id, to_amount, to_unit)
       values ($1, gen_random_uuid(), $2, $3, 200, 'g')`, [session, rice, leek])
    await owner.query(`insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, 'have')`,
      [session, rice])
  }
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const actor of [sam, lea, neighbour])
    check(`le compte ${actor.email}`, (await admin().auth.admin.deleteUser(actor.userId)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, lea.householdId, neighbour.householdId])).error)
  await owner.query('delete from public.food where id = any($1)', [[rice, leek]])
  await owner.end()
})

const scopeColumn = (table: (typeof READABLE)[number]) => (table === 'shopping_line' ? 'household_id' : 'session_id')
const samKey = (table: (typeof READABLE)[number]) => (table === 'shopping_line' ? sam.householdId : samSession)
const neighbourKey = (table: (typeof READABLE)[number]) =>
  (table === 'shopping_line' ? neighbour.householdId : neighbourSession)

describe('le foyer lit sa liste, et seulement la sienne', () => {
  it.each(READABLE)('%s : Léa lit la ligne du foyer de Sam, le voisin ne la lit pas', async table => {
    const column = scopeColumn(table)
    const fromLea = await lea.client.from(table).select(column).eq(column, samKey(table))
    expect(fromLea.error).toBeNull()
    expect(fromLea.data!.length).toBeGreaterThan(0)
    const fromNeighbour = await neighbour.client.from(table).select(column).eq(column, samKey(table))
    expect(fromNeighbour.error).toBeNull()
    expect(fromNeighbour.data).toEqual([])
    const own = await neighbour.client.from(table).select(column).eq(column, neighbourKey(table))
    expect(own.data!.length, 'le voisin lit bien ses propres lignes').toBeGreaterThan(0)
  })
})

describe("aucun client n'écrit en direct", () => {
  const rows: Record<(typeof READABLE)[number], () => Record<string, unknown>> = {
    shopping_line: () => ({ household_id: sam.householdId, line_key: 'label:sopalin', label: 'Sopalin' }),
    cook_substitution: () => ({
      session_id: samSession, recipe_id: crypto.randomUUID(), from_food_id: leek, to_food_id: rice,
      to_amount: 1, to_unit: 'g',
    }),
    cook_need_override: () => ({ session_id: samSession, food_id: leek, mode: 'without' }),
  }

  it.each(READABLE)('%s : ni insertion, ni modification, ni suppression (42501)', async table => {
    const column = scopeColumn(table)
    expect((await sam.client.from(table).insert(rows[table]())).error?.code).toBe('42501')
    expect((await sam.client.from(table).update({ [column]: samKey(table) }).eq(column, samKey(table))).error?.code)
      .toBe('42501')
    expect((await sam.client.from(table).delete().eq(column, samKey(table))).error?.code).toBe('42501')
  })
})

describe("l'identité d'une ligne", () => {
  it.each([
    ['food:' + '0'.repeat(36), "un uuid qui n'en est pas un"],
    ['label:crème fraîche', 'un libellé qui garde accents et espaces'],
    ['label:', 'un libellé vide'],
    [`label:${'a'.repeat(81)}`, 'un libellé de 81 caractères'],
    ['riz', 'une clé sans préfixe'],
  ])('la clé %s est refusée : %s (23514)', async key => {
    await rolledBack(async () => {
      expect(await attempt(`insert into public.shopping_line (household_id, line_key, label) values ($1, $2, 'Riz')`,
        [neighbour.householdId, key])).toBe('23514')
    })
  })

  it('une clé de libellé, sans aliment, est acceptée', async () => {
    await rolledBack(async () => {
      expect(await attempt(
        `insert into public.shopping_line (household_id, line_key, label) values ($1, 'label:sopalin-x2', 'Sopalin')`,
        [neighbour.householdId])).toBeNull()
    })
  })

  it("une clé d'aliment porte cet aliment, et un libellé n'en porte aucun (23514)", async () => {
    await rolledBack(async () => {
      const insert = `insert into public.shopping_line (household_id, line_key, food_id, label) values ($1, $2, $3, 'X')`
      expect(await attempt(insert, [neighbour.householdId, `food:${leek}`, null])).toBe('23514')
      expect(await attempt(insert, [neighbour.householdId, `food:${leek}`, rice])).toBe('23514')
      expect(await attempt(insert, [neighbour.householdId, 'label:riz', rice])).toBe('23514')
    })
  })

  it.each([
    ['household_id', () => neighbour.householdId],
    ['line_key', () => `food:${leek}`],
    ['food_id', () => leek],
    ['food_id', () => null],
  ])('%s ne change pas (23514)', async (column, value) => {
    await rolledBack(async () => {
      expect(await attempt(`update public.shopping_line set ${column} = $1 where household_id = $2 and line_key = $3`,
        [value(), sam.householdId, `food:${rice}`])).toBe('23514')
    })
  })

  it("la clé d'un libellé ne change pas, même vers une autre clé valable (23514)", async () => {
    await rolledBack(async () => {
      await owner.query(
        `insert into public.shopping_line (household_id, line_key, label) values ($1, 'label:sopalin', 'Sopalin')`,
        [neighbour.householdId])
      expect(await attempt(
        `update public.shopping_line set line_key = 'label:essuie-tout' where household_id = $1 and line_key = $2`,
        [neighbour.householdId, 'label:sopalin'])).toBe('23514')
    })
  })

  it("supprimer l'aliment garde la ligne, sous sa clé, sans aliment", async () => {
    const food = await createFood('Aliment supprimé du banc 0370')
    await addLine(neighbour.householdId, food)
    await owner.query('delete from public.food where id = $1', [food])
    const { rows } = await owner.query(
      'select food_id, version from public.shopping_line where household_id = $1 and line_key = $2',
      [neighbour.householdId, `food:${food}`])
    expect(rows).toEqual([{ food_id: null, version: 2 }])
  })
})

describe('la version', () => {
  it("une ligne naît en version 1 et chaque modification l'avance de un, quoi qu'elle écrive", async () => {
    await rolledBack(async () => {
      expect((await addLine(neighbour.householdId, leek, { version: 7 })).rows).toEqual([{ version: 1 }])
      const update = (assignment: string) => owner.query(
        `update public.shopping_line set ${assignment} where household_id = $1 and line_key = $2 returning version`,
        [neighbour.householdId, `food:${leek}`])
      expect((await update('resume_later = true')).rows).toEqual([{ version: 2 }])
      expect((await update('version = 99')).rows).toEqual([{ version: 3 }])
      expect((await update('version = 1')).rows).toEqual([{ version: 4 }])
    })
  })
})

describe('la quantité prise', () => {
  async function check(taken: unknown) {
    let code: string | null = null
    await rolledBack(async () => {
      code = await attempt(
        `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at)
         values ($1, $2, $3, 'Poireau', $4::jsonb, $5, now())`,
        [sam.householdId, `food:${leek}`, leek, JSON.stringify(taken), lea.userId])
    })
    return code
  }

  it.each([
    [[{ amount: 300, unit: 'g' }]],
    [[{ amount: 0.5, unit: 'cl' }]],
    [[{ amount: 300, unit: 'g' }, { amount: 2, unit: 'piece' }]],
    // Une ligne cochée sans quantité, et une ligne complétée dans une troisième unité (0381).
    [[]],
    [[{ amount: 1, unit: 'g' }, { amount: 1, unit: 'cl' }, { amount: 1, unit: 'piece' }]],
  ])('%j est acceptée', async taken => {
    expect(await check(taken)).toBeNull()
  })

  it.each([
    [{ amount: 300, unit: 'g' }, 'un objet seul'],
    [[{ amount: 0, unit: 'g' }], 'une quantité nulle'],
    [[{ amount: -50, unit: 'g' }], 'une quantité négative'],
    [[{ amount: '300', unit: 'g' }], 'une quantité en texte'],
    [[{ amount: 300 }], 'sans unité'],
    [[{ amount: 300, unit: 'ml' }], 'une unité hors g, cl, pièce'],
    [[{ amount: 300, unit: 'g', note: 'x' }], 'une clé de plus'],
    [[{ amount: 300, unit: 'g' }, { amount: 50, unit: 'g' }], 'deux fois la même unité'],
    [[null], 'un élément nul'],
    [[300], 'un nombre nu'],
  ])('%j est refusée : %s (23514)', async taken => {
    expect(await check(taken)).toBe('23514')
  })

  it('cocher pose la quantité prise et son heure ensemble (23514)', async () => {
    await rolledBack(async () => {
      const update = (assignment: string) => attempt(
        `update public.shopping_line set ${assignment} where household_id = $1 and line_key = $2`,
        [sam.householdId, `food:${rice}`])
      expect(await update(`checked_at = now()`)).toBe('23514')
      expect(await update(`taken = '[{"amount": 300, "unit": "g"}]'`)).toBe('23514')
      expect(await update(`taken = '[{"amount": 300, "unit": "g"}]', checked_at = now()`)).toBeNull()
      expect(await update(`taken = null, checked_at = null`)).toBeNull()
    })
  })
})

describe('les autres colonnes de la ligne', () => {
  it.each([
    ['detached_amount = 2', 'une quantité détachée sans unité'],
    [`detached_unit = 'piece'`, 'une unité détachée sans quantité'],
    [`detached_amount = 0, detached_unit = 'piece'`, 'une quantité détachée nulle'],
    [`detached_amount = 2, detached_unit = 'kg'`, 'une unité détachée hors de la liste'],
    ['recurring = true', '« Toujours » sans sa date'],
    ['recurring_since = now()', 'une date sans « Toujours »'],
    [`aisle = 'boulangerie'`, 'un rayon inconnu'],
    [`label = ''`, 'un nom vide'],
    [`label = repeat('a', 81)`, 'un nom de 81 caractères'],
  ])('%s est refusé : %s (23514)', async assignment => {
    await rolledBack(async () => {
      expect(await attempt(
        `update public.shopping_line set ${assignment} where household_id = $1 and line_key = $2`,
        [sam.householdId, `food:${rice}`])).toBe('23514')
    })
  })

  it('une ligne détachée, « Toujours », dans un rayon connu, est acceptée', async () => {
    await rolledBack(async () => {
      expect(await attempt(
        `update public.shopping_line set detached = true, detached_amount = 2, detached_unit = 'piece',
           recurring = true, recurring_since = now(), aisle = 'dry_savory'
         where household_id = $1 and line_key = $2`, [sam.householdId, `food:${rice}`])).toBeNull()
    })
  })
})

describe('les remplacements et les « Je les ai » de la session', () => {
  it.each([
    [`to_amount = 0`, 'une quantité nulle'],
    [`to_unit = 'ml'`, 'une unité hors de la liste'],
    ['to_food_id = from_food_id', 'un aliment remplacé par lui-même'],
  ])('un remplacement avec %s est refusé : %s (23514)', async assignment => {
    await rolledBack(async () => {
      expect(await attempt(`update public.cook_substitution set ${assignment} where session_id = $1`, [samSession]))
        .toBe('23514')
    })
  })

  // Les contraintes écrivent les contenants en toutes lettres : elles doivent suivre la liste qui les compte (1171).
  it('chaque contenant que la liste compte est une unité détachée et une unité de remplacement', async () => {
    await rolledBack(async () => {
      const { rows } = await owner.query<{ unit: string }>('select unnest(private.cuisiner_contenants()) as unit')
      expect(rows.map(row => row.unit)).toContain('boîte')
      for (const { unit } of rows) {
        expect(await attempt(
          `update public.shopping_line set detached = true, detached_amount = 1, detached_unit = $3
            where household_id = $1 and line_key = $2`, [sam.householdId, `food:${rice}`, unit])).toBeNull()
        expect(await attempt(`update public.cook_substitution set to_unit = $2 where session_id = $1`,
          [samSession, unit])).toBeNull()
      }
    })
  })

  it('un mode inconnu est refusé (23514)', async () => {
    await rolledBack(async () => {
      expect(await attempt(`update public.cook_need_override set mode = 'maybe' where session_id = $1`, [samSession]))
        .toBe('23514')
    })
  })

  it("une recette et des aliments inconnus n'empêchent rien (A3)", async () => {
    await rolledBack(async () => {
      expect(await attempt(
        `insert into public.cook_substitution (session_id, recipe_id, from_food_id, to_food_id, to_amount, to_unit)
         values ($1, gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 1, 'piece')`, [samSession])).toBeNull()
      expect(await attempt(
        `insert into public.cook_need_override (session_id, food_id, mode) values ($1, gen_random_uuid(), 'without')`,
        [samSession])).toBeNull()
    })
  })

  it('ils partent avec leur session', async () => {
    await rolledBack(async () => {
      await owner.query('delete from public.cook_session where id = $1', [samSession])
      const { rows } = await owner.query(
        `select (select count(*) from public.cook_substitution where session_id = $1)::int as substitutions,
                (select count(*) from public.cook_need_override where session_id = $1)::int as overrides`,
        [samSession])
      expect(rows).toEqual([{ substitutions: 0, overrides: 0 }])
    })
  })
})

describe("les colonnes neuves de l'ancien monde", () => {
  const portion = (session: string | null) => ({
    household_id: sam.householdId, label: 'Gratin du banc 0370', grams: 400, kcal: 500, protein_g: 20, fiber_g: 4,
    carb_g: 40, fat_g: 25, expires_at: new Date(Date.now() + 3 * 86_400_000).toISOString(), cook_session_id: session,
  })

  it("l'ancienne appli, client ou service, range sans les colonnes neuves", async () => {
    const stock = await sam.client.from('stock_item')
      .insert({ household_id: sam.householdId, label: 'Riz', quantity: 1, unit: 'kg' })
      .select('shopping_line_id').single()
    expect(stock.error).toBeNull()
    expect(stock.data).toEqual({ shopping_line_id: null })
    const { cook_session_id: _, ...old } = portion(null)
    for (const client of [sam.client, admin()]) {
      const stored = await client.from('portion').insert(old).select('cook_session_id').single()
      expect(stored.error).toBeNull()
      expect(stored.data).toEqual({ cook_session_id: null })
    }
  })

  it("une barquette rattachée à la session d'un autre foyer est refusée (23514)", async () => {
    const own = await sam.client.from('portion').insert(portion(samSession)).select('id').single()
    expect(own.error).toBeNull()
    expect((await sam.client.from('portion').insert(portion(neighbourSession))).error?.code).toBe('23514')
    expect((await sam.client.from('portion').update({ cook_session_id: neighbourSession }).eq('id', own.data!.id))
      .error?.code).toBe('23514')
  })

  it("même une fonction qui passe outre la RLS ne rattache pas une barquette à un autre foyer (23514)", async () => {
    await rolledBack(async () => {
      expect(await attempt(
        `insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, expires_at,
           cook_session_id)
         values ($1, 'Gratin', 400, 500, 20, 4, 40, 25, now() + interval '3 days', $2)`,
        [sam.householdId, neighbourSession])).toBe('23514')
    })
  })

  it('une session supprimée laisse ses barquettes, sans session', async () => {
    const session = await createSession(sam.householdId)
    const stored = await sam.client.from('portion').insert(portion(session)).select('id').single()
    expect(stored.error).toBeNull()
    await owner.query('delete from public.cook_session where id = $1', [session])
    const { rows } = await owner.query('select cook_session_id from public.portion where id = $1', [stored.data!.id])
    expect(rows).toEqual([{ cook_session_id: null }])
  })
})

describe('la personne qui a coché', () => {
  it("effacer son compte n'est jamais bloqué : la ligne reste cochée, sans elle", async () => {
    const shopper = await makeActor('courses-efface-0370')
    const { error } = await admin().from('user_profile').update({ household_id: sam.householdId })
      .eq('id', shopper.userId)
    expect(error).toBeNull()
    await addLine(sam.householdId, leek, {
      taken: JSON.stringify([{ amount: 2, unit: 'piece' }]), checked_by: shopper.userId, checked_at: new Date(),
    })

    expect((await admin().auth.admin.deleteUser(shopper.userId)).error).toBeNull()
    await admin().from('household').delete().eq('id', shopper.householdId)

    const { rows } = await owner.query(
      'select checked_by, taken from public.shopping_line where household_id = $1 and line_key = $2',
      [sam.householdId, `food:${leek}`])
    expect(rows).toEqual([{ checked_by: null, taken: [{ amount: 2, unit: 'piece' }] }])
  })
})

describe("l'export du foyer", () => {
  it.each([
    ['shopping_lines', 'household_id', () => [sam.householdId, neighbour.householdId]],
    ['cook_substitutions', 'session_id', () => [samSession, neighbourSession]],
    ['cook_need_overrides', 'session_id', () => [samSession, neighbourSession]],
  ])('%s : celles du foyer, pas celles du voisin', async (key, column, ids) => {
    const [own, other] = ids()
    const { data, error } = await sam.client.rpc('export_my_data')
    expect(error).toBeNull()
    const exported = new Set((data[key] as Record<string, string>[]).map(row => row[column]))
    expect(exported.has(own)).toBe(true)
    expect(exported.has(other)).toBe(false)
  })
})
