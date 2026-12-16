/**
 * Ce que la migration 0377 doit tenir : retirer une ligne de la liste et « Le remettre à chaque fois » (spec § 9.3).
 *  - `public.cuisiner_retire_une_ligne(p_line, p_version)` : un article ajouté à la main quitte la liste ; celui
 *    d'une recette n'est pas retiré, la décision revient à l'écran (« Je les enlève du menu ? ») ; pris en entier, il
 *    ne manque plus à la recette et se retire (0877) ;
 *  - `public.cuisiner_remet_a_chaque_fois(p_line, p_recurring, p_version)` : un article ajouté à la main revient
 *    sur la liste quand il est coché depuis plus de 7 jours, par `private.cuisiner_remet_les_habituelles(p_now)`.
 * Les cas ordinaires jouent dans une transaction annulée ; ceux de deux connexions, sur un foyer à eux, validés.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession } from './helpers/courses'
import { commeLui, connexion } from './helpers/pg'

type Result = { status: string; version?: number; recipes?: unknown[]; line_key?: string }

const NOW = new Date('2026-11-20T12:00:00Z')
const WEEK = 7 * 24 * 3600 * 1000
const VEGETABLES = 'fruits, légumes, légumineuses et oléagineux'

let sam: Actor
let neighbour: Actor
let stranger: string
let owner: pg.Client
const opened: pg.Client[] = []

/** Appelle `fn` comme le client : rôle `authenticated`, `auth.uid()` = cette personne, dans la transaction en cours. */
async function as(person: string, sql: string, params: unknown[]): Promise<Result> {
  await owner.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: person, role: 'authenticated' })])
  await owner.query('set local role authenticated')
  try {
    const { rows } = await owner.query(`select ${sql} as result`, params)
    return rows[0].result
  } finally {
    await owner.query('reset role')
  }
}

const removeAs = (person: string, line: string | null, version: number | null) =>
  as(person, 'public.cuisiner_retire_une_ligne($1, $2)', [line, version])

const remove = (line: string, version: number) => removeAs(sam.userId, line, version)

const recurringAs = (person: string, line: string | null, recurring: boolean | null, version: number | null) =>
  as(person, 'public.cuisiner_remet_a_chaque_fois($1, $2, $3)', [line, recurring, version])

const add = (label: string, quantity: unknown = null, op: string = crypto.randomUUID()) =>
  as(sam.userId, 'public.cuisiner_ajoute_un_article($1, $2, $3)',
    [op, label, quantity === null ? null : JSON.stringify(quantity)])

const check = (line: string, taken: unknown, version: number) =>
  as(sam.userId, 'public.cuisiner_coche($1, $2, $3)', [line, JSON.stringify(taken), version])

const bringBack = async (at: Date) => {
  const { rows } = await owner.query('select private.cuisiner_remet_les_habituelles($1) as count', [at])
  return rows[0].count as number
}

async function lineOf(key: string, household = sam.householdId) {
  const { rows } = await owner.query(
    `select l.state, l.to_buy, l.taken, l.manual, l.recurring, l.version
       from private.cuisiner_liste($1) l where l.line_key = $2`, [household, key])
  return rows[0]
}

async function storedLines(household = sam.householdId) {
  const { rows } = await owner.query(
    `select line_key, detached, recurring, recurring_since, removed_at, checked_at, version
       from public.shopping_line where household_id = $1 order by line_key`, [household])
  return rows
}

async function pantry(household = sam.householdId) {
  const { rows } = await owner.query(
    `select quantity::float as quantity, shopping_line_id from public.stock_item where household_id = $1
      order by created_at, id`, [household])
  return rows
}

/** Une recette du foyer qui demande deux pièces de cet aliment, au menu d'une session en courses. */
async function needed(food: string, title: string, createdAt = NOW, household = sam.householdId) {
  const recipe = await addRecipe(owner, household, [{ food, qty: 2 }])
  const session = await addSession(owner, household, 'shopping', [{ recipe, servings: 4, title }], createdAt)
  return { recipe, session }
}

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

beforeAll(async () => {
  sam = await makeActor('sam-retirer-0377')
  neighbour = await makeActor('voisin-retirer-0377')
  stranger = (await makeOrphan()).userId
  owner = await connexion()
})

afterAll(async () => {
  for (const client of opened) await client.end().catch(() => {})
  const fail = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, neighbour.userId, stranger])
    fail(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  fail('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('retirer une ligne (§ 9.3)', () => {
  it('un article ajouté à la main quitte la liste ; son geste rejoué ne le remet pas', rolledBack(async () => {
    const op = crypto.randomUUID()
    await add('Piles', null, op)
    expect(await remove('label:piles', 1)).toEqual({ status: 'ok' })
    expect(await lineOf('label:piles')).toBeUndefined()
    expect(await storedLines()).toMatchObject([{ line_key: 'label:piles', removed_at: NOW, version: 2 }])
    expect(await add('Piles', null, op)).toMatchObject({ status: 'replay' })
    expect(await lineOf('label:piles')).toBeUndefined()
  }))

  it('un article coché aussi ; ce qu’il a mis au placard y reste', rolledBack(async () => {
    await add('Bidule du banc', { amount: 1, unit: 'piece' })
    await check('label:bidule-du-banc', [{ amount: 1, unit: 'piece' }], 1)
    expect(await remove('label:bidule-du-banc', 2)).toEqual({ status: 'ok' })
    expect(await lineOf('label:bidule-du-banc')).toBeUndefined()
    expect(await pantry()).toEqual([{ quantity: 1, shopping_line_id: 'label:bidule-du-banc' }])
  }))

  it('l’article d’une recette n’est pas retiré : les recettes qui le demandent reviennent, rien n’est écrit',
    rolledBack(async () => {
      const spinach = await addFood(owner, 'Épinard du banc', 'légumes', VEGETABLES)
      const pie = await needed(spinach, 'Tarte', new Date(NOW.getTime() - 1000))
      const lasagna = await needed(spinach, 'Lasagnes', new Date(NOW.getTime() - 2000))
      await addSession(owner, sam.householdId, 'shopping',
        [{ recipe: await addRecipe(owner, sam.householdId, [{ food: spinach, qty: 1 }]), servings: 2, dropped: true }])
      const key = `food:${spinach}`
      const before = await lineOf(key)
      const result = await remove(key, 0)
      expect(result).toEqual({ status: 'remove_recipe', recipes: [
        { session_id: lasagna.session, recipe_id: lasagna.recipe, title: 'Lasagnes' },
        { session_id: pie.session, recipe_id: pie.recipe, title: 'Tarte' },
      ] })
      expect(await lineOf(key)).toEqual(before)
      expect(await storedLines()).toEqual([])
    }))

  it('l’article d’une recette pris en entier quitte la liste sans question : il passe dans « Déjà chez toi »',
    rolledBack(async () => {
      const onion = await addFood(owner, 'Oignon du banc', 'légumes', VEGETABLES)
      await needed(onion, 'Soupe')
      const key = `food:${onion}`
      await check(key, [{ amount: 2, unit: 'piece' }], 0)
      expect(await lineOf(key)).toMatchObject({ state: 'checked', version: 1 })
      expect(await remove(key, 1)).toEqual({ status: 'ok' })
      expect(await lineOf(key)).toMatchObject({ state: 'at_home', taken: null, version: 0 })
      expect(await storedLines()).toEqual([])
      expect(await pantry()).toEqual([{ quantity: 2, shopping_line_id: null }])
    }))

  it('pris en partie, il demande encore les recettes : le reste manque', rolledBack(async () => {
    const onion = await addFood(owner, 'Oignon du banc', 'légumes', VEGETABLES)
    const soup = await needed(onion, 'Soupe')
    const key = `food:${onion}`
    await check(key, [{ amount: 1, unit: 'piece' }], 0)
    expect(await lineOf(key)).toMatchObject({ state: 'partly', version: 1 })
    expect(await remove(key, 1)).toEqual({ status: 'remove_recipe', recipes: [
      { session_id: soup.session, recipe_id: soup.recipe, title: 'Soupe' },
    ] })
    expect(await storedLines()).toMatchObject([{ line_key: key, version: 1 }])
  }))

  it('une ligne d’aliment gardée quitte la liste sans laisser de ligne : redemandée, elle se coche de nouveau',
    rolledBack(async () => {
      const leek = await addFood(owner, 'Poireau du banc', 'légumes', VEGETABLES)
      const key = `food:${leek}`
      await owner.query(
        `insert into public.shopping_line (household_id, line_key, food_id, label, detached, detached_amount,
                                           detached_unit)
         values ($1, $2, $3, 'Poireau du banc', true, 2, 'piece')`, [sam.householdId, key, leek])
      await check(key, [{ amount: 2, unit: 'piece' }], 1)
      expect(await remove(key, 2)).toEqual({ status: 'ok' })
      expect(await storedLines()).toEqual([])
      expect(await pantry()).toEqual([{ quantity: 2, shopping_line_id: null }])
      await needed(leek, 'Gratin')
      await owner.query('delete from public.stock_item where household_id = $1', [sam.householdId])
      expect(await lineOf(key)).toMatchObject({ state: 'to_buy', version: 0 })
      expect(await check(key, [{ amount: 2, unit: 'piece' }], 0)).toMatchObject({ status: 'ok', version: 1 })
    }))

  it('une ligne qui n’est pas sur la liste : déjà fait, quelle que soit la version', rolledBack(async () => {
    await add('Piles')
    await remove('label:piles', 1)
    expect(await remove('label:piles', 9)).toEqual({ status: 'already_done' })
    expect(await remove('label:jamais-vue', 0)).toEqual({ status: 'already_done' })
    await add('Lait')
    expect(await removeAs(neighbour.userId, 'label:lait', 1)).toEqual({ status: 'already_done' })
    expect(await lineOf('label:lait')).toMatchObject({ state: 'to_buy', version: 1 })
    expect(await storedLines()).toMatchObject([{ line_key: 'label:lait', removed_at: null }, { version: 2 }])
  }))

  it('une version périmée : la ligne a changé, rien n’est écrit', rolledBack(async () => {
    await add('Piles')
    expect(await remove('label:piles', 0)).toEqual({ status: 'ligne_changee' })
    expect(await remove('label:piles', 2)).toEqual({ status: 'ligne_changee' })
    expect(await storedLines()).toMatchObject([{ removed_at: null, version: 1 }])
  }))

  it('retirée, une ligne « Toujours » ne l’est plus : redemandée, elle ne revient qu’une fois', rolledBack(async () => {
    await add('Piles')
    await recurringAs(sam.userId, 'label:piles', true, 1)
    await remove('label:piles', 2)
    expect(await storedLines()).toMatchObject([{ recurring: false, recurring_since: null }])
    await add('Piles')
    expect(await lineOf('label:piles')).toMatchObject({ recurring: false })
  }))

  it('un appel mal formé, ou sans foyer, ne touche à rien', rolledBack(async () => {
    await add('Piles')
    for (const [line, version] of [[null, 1], ['label:piles', null], ['label:piles', -1]] as const)
      expect(await removeAs(sam.userId, line, version)).toEqual({ status: 'parametre_invalide' })
    expect(await removeAs(stranger, 'label:piles', 1)).toEqual({ status: 'aucun_foyer' })
    expect(await storedLines()).toMatchObject([{ removed_at: null, version: 1 }])
  }))
})

describe('« Le remettre à chaque fois » (§ 9.3)', () => {
  it('un article ajouté à la main se marque, puis se démarque ; sa version avance', rolledBack(async () => {
    await add('Piles')
    expect(await recurringAs(sam.userId, 'label:piles', true, 1)).toEqual({ status: 'ok', version: 2 })
    expect(await lineOf('label:piles')).toMatchObject({ recurring: true, version: 2 })
    expect(await storedLines()).toMatchObject([{ recurring_since: NOW }])
    expect(await recurringAs(sam.userId, 'label:piles', false, 2)).toEqual({ status: 'ok', version: 3 })
    expect(await storedLines()).toMatchObject([{ recurring: false, recurring_since: null }])
  }))

  it('le même état : déjà fait, quelle que soit la version', rolledBack(async () => {
    await add('Piles')
    expect(await recurringAs(sam.userId, 'label:piles', false, 7)).toEqual({ status: 'already_done', version: 1 })
    await recurringAs(sam.userId, 'label:piles', true, 1)
    expect(await recurringAs(sam.userId, 'label:piles', true, 0)).toEqual({ status: 'already_done', version: 2 })
    expect(await storedLines()).toMatchObject([{ recurring_since: NOW, version: 2 }])
  }))

  it('l’article d’une recette ne revient pas de lui-même, même relu : rien n’est écrit', rolledBack(async () => {
    const leek = await addFood(owner, 'Poireau du banc', 'légumes', VEGETABLES)
    await needed(leek, 'Gratin')
    expect(await recurringAs(sam.userId, `food:${leek}`, true, 0)).toEqual({ status: 'pas_a_la_main' })
    expect(await recurringAs(sam.userId, `food:${leek}`, true, 3)).toEqual({ status: 'pas_a_la_main' })
    expect(await storedLines()).toEqual([])
  }))

  it('une version périmée, ou une ligne qui n’est pas sur la liste : la ligne a changé', rolledBack(async () => {
    await add('Piles')
    expect(await recurringAs(sam.userId, 'label:piles', true, 2)).toEqual({ status: 'ligne_changee' })
    expect(await recurringAs(sam.userId, 'label:jamais-vue', true, 0)).toEqual({ status: 'ligne_changee' })
    expect(await recurringAs(neighbour.userId, 'label:piles', true, 1)).toEqual({ status: 'ligne_changee' })
    await remove('label:piles', 1)
    expect(await recurringAs(sam.userId, 'label:piles', true, 2)).toEqual({ status: 'ligne_changee' })
    expect(await storedLines()).toMatchObject([{ recurring: false }])
  }))

  it('un appel mal formé, ou sans foyer, ne touche à rien', rolledBack(async () => {
    await add('Piles')
    for (const [line, recurring, version] of [
      [null, true, 1], ['label:piles', null, 1], ['label:piles', true, null], ['label:piles', true, -1],
    ] as const)
      expect(await recurringAs(sam.userId, line, recurring, version)).toEqual({ status: 'parametre_invalide' })
    expect(await recurringAs(stranger, 'label:piles', true, 1)).toEqual({ status: 'aucun_foyer' })
    expect(await storedLines()).toMatchObject([{ recurring: false, version: 1 }])
  }))
})

describe('les habituelles reviennent', () => {
  it('cochée depuis plus de 7 jours, elle revient à acheter ; son placard reste, délié ; une fois',
    rolledBack(async () => {
      await add('Lait', { amount: 2, unit: 'piece' })
      await recurringAs(sam.userId, 'label:lait', true, 1)
      await check('label:lait', [{ amount: 2, unit: 'piece' }], 2)
      await owner.query('update public.shopping_line set resume_later = true where household_id = $1',
        [sam.householdId])
      expect(await bringBack(new Date(NOW.getTime() + WEEK))).toBe(0)
      expect(await storedLines()).toMatchObject([{ checked_at: NOW, version: 4 }])
      expect(await bringBack(new Date(NOW.getTime() + WEEK + 1000))).toBe(1)
      expect(await bringBack(new Date(NOW.getTime() + WEEK + 2000))).toBe(0)
      expect(await lineOf('label:lait')).toMatchObject({ state: 'to_buy', to_buy: { piece: 2 }, taken: null,
        recurring: true, version: 5 })
      expect(await pantry()).toEqual([{ quantity: 2, shopping_line_id: null }])
    }))

  it('ni une ligne qui n’est pas « Toujours », ni une ligne retirée, ni une ligne à acheter', rolledBack(async () => {
    await add('Piles')
    await check('label:piles', [{ amount: 1, unit: 'piece' }], 1)
    await add('Lait')
    await recurringAs(sam.userId, 'label:lait', true, 1)
    await add('Sel')
    await recurringAs(sam.userId, 'label:sel', true, 1)
    await check('label:sel', [{ amount: 1, unit: 'piece' }], 2)
    await owner.query(
      `update public.shopping_line set removed_at = $2 where household_id = $1 and line_key = 'label:sel'`,
      [sam.householdId, NOW])
    const before = await storedLines()
    expect(await bringBack(new Date(NOW.getTime() + 2 * WEEK))).toBe(0)
    expect(await storedLines()).toEqual(before)
  }))

  it('les gestes ne sont ouverts qu’au client, la passe à aucun rôle de l’application', async () => {
    const { rows } = await owner.query(
      `select f.name, array_agg(r.rolname::text order by r.rolname) filter (where r.rolname is not null) as roles
         from unnest(array['public.cuisiner_retire_une_ligne(text, integer)',
                           'public.cuisiner_remet_a_chaque_fois(text, boolean, integer)',
                           'private.cuisiner_remet_les_habituelles(timestamptz)']) f (name)
         left join pg_roles r
           on r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
          and has_function_privilege(r.oid, f.name, 'execute')
        group by f.name order by f.name`)
    expect(rows).toEqual([
      { name: 'private.cuisiner_remet_les_habituelles(timestamptz)', roles: null },
      { name: 'public.cuisiner_remet_a_chaque_fois(text, boolean, integer)', roles: ['authenticated'] },
      { name: 'public.cuisiner_retire_une_ligne(text, integer)', roles: ['authenticated'] },
    ])
  })

  it('passe chaque jour, si pg_cron est là', async () => {
    const { rows: [cron] } = await owner.query(`select exists (select 1 from pg_extension where extname = 'pg_cron')`)
    if (!cron.exists) return
    const { rows } = await owner.query(`select schedule, command from cron.job where jobname = 'cuisiner-habituelles'`)
    expect(rows).toEqual([{ schedule: '13 4 * * *',
      command: 'select private.cuisiner_remet_les_habituelles(pg_catalog.now())' }])
  })
})

describe('la table', () => {
  /** L'écriture doit être refusée par cette contrainte ; la transaction continue. */
  async function refused(sql: string, params: unknown[], constraint: string) {
    await owner.query('savepoint refused')
    await expect(owner.query(sql, params)).rejects.toThrow(constraint)
    await owner.query('rollback to savepoint refused')
  }

  it('seul un article ajouté à la main se retire ou revient « Toujours »', rolledBack(async () => {
    const leek = await addFood(owner, 'Poireau du banc', 'légumes', VEGETABLES)
    await refused(
      `insert into public.shopping_line (household_id, line_key, food_id, label, removed_at)
       values ($1, $2, $3, 'Poireau du banc', now())`,
      [sam.householdId, `food:${leek}`, leek], 'shopping_line_retiree_a_la_main')
    await refused(
      `insert into public.shopping_line (household_id, line_key, label, recurring, recurring_since)
       values ($1, 'label:piles', 'Piles', true, now())`,
      [sam.householdId], 'shopping_line_habituelle_a_la_main')
  }))
})

describe('deux connexions', () => {
  async function phone() {
    const client = await connexion()
    opened.push(client)
    return client
  }

  /** Un foyer à lui, validé pour que deux connexions le voient. */
  async function household(name: string) {
    const actor = await makeActor(name)
    const partner = (await makeOrphan()).userId
    await owner.query(`insert into public.user_profile (id, household_id, display_name) values ($1, $2, 'Léa')`,
      [partner, actor.householdId])
    return { actor, partner }
  }

  async function forget({ actor, partner }: { actor: Actor; partner: string }) {
    for (const user of [actor.userId, partner]) await admin().auth.admin.deleteUser(user)
    await admin().from('household').delete().eq('id', actor.householdId)
  }

  /** Un appel de cette personne sur sa propre connexion, validé. */
  async function call(person: string, sql: string, params: unknown[]) {
    const client = await phone()
    await commeLui(client, person)
    const { rows } = await client.query(`select ${sql} as result`, params)
    await client.query('commit')
    return rows[0].result as Result
  }

  /** Le même geste lancé ensemble par les deux personnes du foyer, chacune dans sa transaction, validée. */
  async function together({ actor, partner }: { actor: Actor; partner: string }, sql: string) {
    const clients = [await phone(), await phone()]
    await commeLui(clients[0], actor.userId)
    await commeLui(clients[1], partner)
    return Promise.all(clients.map(async client => {
      const { rows } = await client.query(`select ${sql} as result`)
      await client.query('commit')
      return rows[0].result as Result
    }))
  }

  it('deux téléphones retirent la même ligne : retirée une fois', async () => {
    const home = await household('sam-deux-retraits-0377')
    try {
      await call(home.actor.userId, 'public.cuisiner_ajoute_un_article($1, $2, null)', [crypto.randomUUID(), 'Piles'])
      const results = await together(home, `public.cuisiner_retire_une_ligne('label:piles', 1)`)
      expect(results.map(result => result.status).sort()).toEqual(['already_done', 'ok'])
      expect(await storedLines(home.actor.householdId)).toMatchObject([{ version: 2 }])
    } finally {
      await forget(home)
    }
  })

  it('deux téléphones la mettent « Toujours » ensemble : une écriture', async () => {
    const home = await household('sam-deux-toujours-0377')
    try {
      await call(home.actor.userId, 'public.cuisiner_ajoute_un_article($1, $2, null)', [crypto.randomUUID(), 'Piles'])
      const results = await together(home, `public.cuisiner_remet_a_chaque_fois('label:piles', true, 1)`)
      expect(results.map(result => result.status).sort()).toEqual(['already_done', 'ok'])
      expect(await storedLines(home.actor.householdId)).toMatchObject([{ recurring: true, version: 2 }])
    } finally {
      await forget(home)
    }
  })

  it('une ligne qu’un autre tient est laissée à la passe suivante, sans l’attendre', async () => {
    const home = await household('sam-habituelle-tenue-0377')
    const person = home.actor.userId
    try {
      await call(person, 'public.cuisiner_ajoute_un_article($1, $2, null)', [crypto.randomUUID(), 'Piles'])
      await call(person, 'public.cuisiner_remet_a_chaque_fois($1, true, 1)', ['label:piles'])
      await call(person, `public.cuisiner_coche($1, '[{"amount": 1, "unit": "piece"}]', 2)`, ['label:piles'])
      const holder = await phone()
      await holder.query('begin')
      await holder.query('select 1 from public.shopping_line where household_id = $1 for update',
        [home.actor.householdId])
      const later = new Date(Date.now() + 2 * WEEK)
      const cron = await phone()
      await cron.query(`set statement_timeout = '2s'`)
      const { rows: [held] } = await cron.query('select private.cuisiner_remet_les_habituelles($1) as count', [later])
      expect(held.count).toBe(0)
      await holder.query('rollback')
      const { rows: [free] } = await cron.query('select private.cuisiner_remet_les_habituelles($1) as count', [later])
      expect(free.count).toBe(1)
    } finally {
      await forget(home)
    }
  })
})
