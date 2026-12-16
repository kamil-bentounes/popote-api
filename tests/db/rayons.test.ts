/**
 * Ce que les migrations 0383 et 0882 doivent tenir : ce que le foyer apprend de ses courses (plan Cuisiner, voie
 * courses, C9 ; K16). Le premier article coché d'un rayon dans une sortie apprend le rang de ce rayon dans la sortie,
 * lissé comme dans l'ancien déclencheur (`tg_shopping_check`), dans le magasin par défaut du foyer ; la liste se
 * range dans cet ordre et dit l'âge du dernier prix de chaque article. Chaque cas joue dans une transaction annulée :
 * le banc ne laisse rien sur la pile partagée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession } from './helpers/courses'
import { connexion } from './helpers/pg'

const NOW = new Date('2026-11-20T12:00:00Z')
const hoursAgo = (hours: number) => new Date(NOW.getTime() - hours * 3_600_000)
const daysAgo = (days: number) => hoursAgo(days * 24)
const minutesAgo = (minutes: number) => new Date(NOW.getTime() - minutes * 60_000)
const CEREALS = 'produits céréaliers'

let sam: Actor
let lea: string
let neighbour: Actor
let owner: pg.Client

/** Joue `body` dans une transaction annulée à la fin, à l'heure `NOW`. */
const rolledBack = (body: () => Promise<void>) => async () => {
  await owner.query('begin')
  try {
    await owner.query(`select set_config('popote.maintenant', $1, true)`, [NOW.toISOString()])
    await body()
  } finally {
    await owner.query('rollback')
  }
}

/** Une ligne ajoutée à la main, d'une pièce, dans ce rayon ; cochée à cette heure si `checkedAt` est dit. */
async function line(name: string, aisle: string | null, checkedAt?: Date): Promise<string> {
  const { rows } = await owner.query(
    `insert into public.shopping_line (household_id, line_key, label, aisle, detached, detached_amount, detached_unit,
                                       taken, checked_by, checked_at)
     values ($1, private.cuisiner_cle_d_un_libelle($2), $2, $3, true, 1, 'piece', $4, $5, $6)
     returning line_key`,
    [sam.householdId, name, aisle, checkedAt ? JSON.stringify([{ amount: 1, unit: 'piece' }]) : null,
      checkedAt ? sam.userId : null, checkedAt ?? null])
  return rows[0].line_key
}

/** Coche de nouveau à cette heure (une pièce prise), ou décoche (nulle). */
async function setCheckedAt(key: string, at: Date | null) {
  await owner.query(
    `update public.shopping_line
        set checked_at = $3::timestamptz,
            taken = case when $3::timestamptz is not null then '[{"amount": 1, "unit": "piece"}]'::jsonb end
      where household_id = $1 and line_key = $2`, [sam.householdId, key, at])
}

async function store(household: string, name: string, isDefault: boolean): Promise<string> {
  const { rows } = await owner.query(
    'insert into public.store (household_id, name, is_default) values ($1, $2, $3) returning id',
    [household, name, isDefault])
  return rows[0].id
}

async function storesOf(household: string) {
  const { rows } = await owner.query(
    'select id, name, is_default from public.store where household_id = $1 order by name', [household])
  return rows
}

/** L'ordre appris, rayon par rayon, d'un foyer (tous magasins) ou d'un magasin. */
async function learned(where: { household?: string; store?: string }): Promise<Record<string, number>> {
  const { rows } = await owner.query(
    `select aisle, position::float as position from public.aisle_order
      where household_id = coalesce($1, household_id) and store_id = coalesce($2, store_id)`,
    [where.household ?? null, where.store ?? null])
  return Object.fromEntries(rows.map(row => [row.aisle, row.position]))
}

/** Lit ou coche comme le client : rôle `authenticated`, `auth.uid()` = cette personne. */
async function asClient<T>(person: string, sql: string, parameters: unknown[] = []): Promise<T> {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: person, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query(sql, parameters)
    return rows[0].result
  } finally {
    await owner.query('reset role')
  }
}

const readList = (person = sam.userId) =>
  asClient<{ aisles: { aisle: string; lines: { name: string; last_price_age_days: number | null }[] }[] }>(
    person, 'select public.cuisiner_lit_la_liste() as result')

const checkAs = (person: string, key: string) =>
  asClient<{ status: string }>(person, 'select public.cuisiner_coche($1, $2, 1) as result',
    [key, JSON.stringify([{ amount: 1, unit: 'piece' }])])

const aisleOrder = async () => (await readList()).aisles.map(aisle => aisle.aisle)

beforeAll(async () => {
  sam = await makeActor('sam-rayons-0383')
  neighbour = await makeActor('voisin-rayons-0383')
  lea = (await makeOrphan()).userId
  owner = await connexion()
  await owner.query(`insert into public.user_profile (id, household_id, display_name) values ($1, $2, 'Léa')`,
    [lea, sam.householdId])
})

afterAll(async () => {
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, lea, neighbour.userId])
    check(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('l’ordre des rayons (§ 9.2, K16)', () => {
  it('apprend le rang du rayon dans la sortie, pas celui de l’article ; un rayon déjà vu dans la sortie n’apprend plus',
    rolledBack(async () => {
      const outings = [['produce', 'produce', 'produce', 'butcher_fish', 'produce'], ['chilled', 'produce', 'produce', 'butcher_fish']]
      for (const [outing, day] of [[0, 7], [1, 0]] as const)
        for (const [rank, aisle] of outings[outing].entries())
          await line(`article ${outing}-${rank}`, aisle, new Date(daysAgo(day).getTime() - 3_600_000 + rank * 60_000))
      expect(await learned({ household: sam.householdId })).toEqual({ produce: 1.4, butcher_fish: 2.4, chilled: 1 })
    }))

  it('trois articles cochés aux fruits et légumes : le rayon reste en tête, un rayon jamais appris ne passe pas devant',
    rolledBack(async () => {
      const fruits = [await line('Pomme', 'produce'), await line('Poire', 'produce'), await line('Banane', 'produce')]
      await line('Steak', 'butcher_fish')
      for (const key of fruits) expect(await checkAs(sam.userId, key)).toMatchObject({ status: 'ok' })
      expect(await learned({ household: sam.householdId })).toEqual({ produce: 1 })
      expect(await aisleOrder()).toEqual(['produce', 'butcher_fish'])
    }))

  it('un article sans rayon ni aliment, rangé aux autres, apprend le rayon « autres »', rolledBack(async () => {
    await line('Pomme', 'produce', minutesAgo(2))
    await line('Truc', null, minutesAgo(1))
    await line('Machin', 'other', NOW)
    expect(await learned({ household: sam.householdId })).toEqual({ produce: 1, other: 2 })
  }))

  it('trois cochages dans l’ordre boucherie, frais, fruits : la liste suit cet ordre', rolledBack(async () => {
    const steak = await line('Steak', 'butcher_fish')
    const yoghurt = await line('Yaourt', 'chilled')
    const apple = await line('Pomme', 'produce')
    await line('Pâtes', 'dry_savory')
    expect(await aisleOrder()).toEqual(['produce', 'butcher_fish', 'chilled', 'dry_savory'])
    for (const [person, key] of [[sam.userId, steak], [lea, yoghurt], [sam.userId, apple]] as const)
      expect(await checkAs(person, key)).toMatchObject({ status: 'ok' })
    expect(await learned({ household: sam.householdId })).toEqual({ butcher_fish: 1, chilled: 2, produce: 3 })
    expect(await aisleOrder()).toEqual(['butcher_fish', 'chilled', 'produce', 'dry_savory'])
  }))

  it('à position égale, un rayon appris et un rayon jamais vu suivent l’ordre de la spec', rolledBack(async () => {
    await line('Steak', 'butcher_fish', hoursAgo(1))
    await line('Pomme', 'produce')
    await line('Eau', 'drinks')
    expect(await learned({ household: sam.householdId })).toEqual({ butcher_fish: 1 })
    expect(await aisleOrder()).toEqual(['produce', 'butcher_fish', 'drinks'])
  }))

  it('apprend dans le magasin par défaut, créé au premier cochage s’il manque', rolledBack(async () => {
    expect(await storesOf(sam.householdId)).toEqual([])
    await line('Steak', 'butcher_fish', hoursAgo(1))
    await line('Yaourt', 'chilled', hoursAgo(0.5))
    const stores = await storesOf(sam.householdId)
    expect(stores).toEqual([{ id: expect.any(String), name: 'Mon magasin', is_default: true }])
    expect(await learned({ store: stores[0].id })).toEqual({ butcher_fish: 1, chilled: 2 })
  }))

  it('reprend le magasin par défaut de l’ancienne appli, sans toucher à ce qu’elle a appris', rolledBack(async () => {
    const lidl = await store(sam.householdId, 'Lidl', true)
    await store(sam.householdId, 'Marché', false)
    await owner.query(`insert into public.aisle_order (household_id, store_id, aisle, position)
                       values ($1, $2, 'Boucherie, poissonnerie', 3)`, [sam.householdId, lidl])
    await line('Steak', 'butcher_fish', hoursAgo(1))
    expect((await storesOf(sam.householdId)).map(row => row.name)).toEqual(['Lidl', 'Marché'])
    expect(await learned({ store: lidl })).toEqual({ 'Boucherie, poissonnerie': 3, butcher_fish: 1 })
  }))

  it('un magasin « Mon magasin » qui n’est pas celui par défaut le devient', rolledBack(async () => {
    const mine = await store(sam.householdId, 'Mon magasin', false)
    await line('Steak', 'butcher_fish', hoursAgo(1))
    expect(await storesOf(sam.householdId)).toEqual([{ id: mine, name: 'Mon magasin', is_default: true }])
    expect(await learned({ store: mine })).toEqual({ butcher_fish: 1 })
  }))

  it('n’apprend jamais chez un autre foyer', rolledBack(async () => {
    const theirs = await store(neighbour.householdId, 'Mon magasin', true)
    await line('Steak', 'butcher_fish', hoursAgo(1))
    expect(await learned({ store: theirs })).toEqual({})
    expect(await learned({ household: neighbour.householdId })).toEqual({})
    expect((await storesOf(sam.householdId)).map(row => row.name)).toEqual(['Mon magasin'])
  }))

  it('décocher ne désapprend pas', rolledBack(async () => {
    const steak = await line('Steak', 'butcher_fish', hoursAgo(1))
    await setCheckedAt(steak, null)
    expect(await learned({ household: sam.householdId })).toEqual({ butcher_fish: 1 })
  }))

  it('une ligne complétée dans la même sortie n’apprend pas deux fois ; recochée un autre jour, elle apprend',
    rolledBack(async () => {
      const yesterday = (hour: number) => new Date(`2026-11-19T${hour}:00:00+01:00`)
      const steak = await line('Steak', 'butcher_fish', yesterday(10))
      await line('Yaourt', 'chilled', yesterday(11))
      await setCheckedAt(steak, yesterday(12))
      expect(await learned({ household: sam.householdId })).toEqual({ butcher_fish: 1, chilled: 2 })
      await line('Pomme', 'produce', hoursAgo(2))
      await setCheckedAt(steak, hoursAgo(1))
      expect(await learned({ household: sam.householdId })).toEqual({ butcher_fish: 1.4, chilled: 2, produce: 1 })
    }))

  it('une sortie compte les cochages du foyer depuis minuit, à Paris', rolledBack(async () => {
    await line('Steak', 'butcher_fish', new Date('2026-11-19T22:30:00Z'))
    await line('Yaourt', 'chilled', new Date('2026-11-19T23:30:00Z'))
    await line('Pomme', 'produce', new Date('2026-11-20T00:30:00Z'))
    expect(await learned({ household: sam.householdId })).toEqual({ butcher_fish: 1, chilled: 1, produce: 2 })
  }))

  it('un aliment sans rayon écrit apprend le rayon que la liste lui donne', rolledBack(async () => {
    const zucchini = await addFood(owner, 'Courgette', 'légumes')
    await owner.query(
      `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at)
       values ($1, $2, $3, 'Courgette', '[{"amount": 2, "unit": "piece"}]', $4, $5)`,
      [sam.householdId, `food:${zucchini}`, zucchini, sam.userId, hoursAgo(1)])
    expect(await learned({ household: sam.householdId })).toEqual({ produce: 1 })
  }))
})

describe('l’âge des derniers prix (§ 13)', () => {
  async function price(food: string, seenAt: Date, household = sam.householdId) {
    await owner.query(
      `insert into public.household_price (household_id, label, food_id, unit, avg_price_eur, last_price_eur,
                                           last_seen_at)
       values ($1, $2, $3, 'kg', 2, 2, $4)`, [household, `prix ${crypto.randomUUID()}`, food, seenAt])
  }

  it('dit, par ligne, l’âge en jours du dernier prix du foyer de moins de 12 mois', rolledBack(async () => {
    const rice = await addFood(owner, 'Riz', null, CEREALS)
    const milk = await addFood(owner, 'Lait', 'laits')
    const butter = await addFood(owner, 'Beurre', 'beurres')
    const flour = await addFood(owner, 'Farine', null, CEREALS)
    const recipe = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' },
      { food: milk, qty: 50, unit: 'cl' }, { food: butter, qty: 50, unit: 'g' }, { food: flour, qty: 100, unit: 'g' }])
    await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4, title: 'Gratin' }], hoursAgo(1))
    await price(rice, daysAgo(10))
    await price(rice, daysAgo(3))
    await price(milk, daysAgo(395))
    await price(flour, daysAgo(2), neighbour.householdId)
    await line('Essuie-tout', 'cleaning')
    const ages = Object.fromEntries((await readList()).aisles.flatMap(aisle => aisle.lines)
      .map(line => [line.name, line.last_price_age_days]))
    expect(ages).toEqual({ Riz: 3, Lait: null, Beurre: null, Farine: null, 'Essuie-tout': null })
  }))

  it('compte les jours à Paris : un prix d’après minuit a zéro jour, un prix d’avant minuit en a un',
    rolledBack(async () => {
      const rice = await addFood(owner, 'Riz', null, CEREALS)
      const flour = await addFood(owner, 'Farine', null, CEREALS)
      const recipe = await addRecipe(owner, sam.householdId, [{ food: rice, qty: 300, unit: 'g' },
        { food: flour, qty: 100, unit: 'g' }])
      await addSession(owner, sam.householdId, 'menu', [{ recipe, servings: 4, title: 'Pain' }], hoursAgo(1))
      await price(rice, new Date('2026-11-19T23:30:00Z'))
      await price(flour, new Date('2026-11-19T22:30:00Z'))
      const ages = Object.fromEntries((await readList()).aisles.flatMap(aisle => aisle.lines)
        .map(line => [line.name, line.last_price_age_days]))
      expect(ages).toEqual({ Riz: 0, Farine: 1 })
    }))
})
