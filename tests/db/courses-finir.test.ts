/**
 * Ce que la migration 0380 doit tenir : finir les courses (spec § 9.5 ; critère 11).
 * `public.cuisiner_finit_les_courses(session, choix)` : « J'ai fini », et ses trois choix pour les articles qui restent
 * à la session : `have_them` (« Je les ai déjà »), `keep_them` (« Je repasserai »), `remove` (« Enlève-les »).
 * `public.cuisiner_en_ai(ligne, version)` : « Non, j'en ai », sur une ligne qu'une recette demande.
 * Depuis 1271, une session annulée ôte la marque « à reprendre » des lignes non détachées qu'elle seule demandait.
 * Les cas ordinaires jouent dans une transaction annulée ; ceux de deux connexions, sur un foyer à eux, validés.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession, type Ingredient, type SessionState } from './helpers/courses'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

type Result = { status: string; [field: string]: unknown }

let sam: Actor
let neighbour: Actor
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

const finishAs = (person: string, session: string | null, mode: string | null) =>
  as(person, 'public.cuisiner_finit_les_courses($1, $2)', [session, mode])
const finish = (session: string, mode: string) => finishAs(sam.userId, session, mode)
const haveItAs = (person: string, line: string | null, version: number | null) =>
  as(person, 'public.cuisiner_en_ai($1, $2)', [line, version])
const haveIt = (line: string, version = 0) => haveItAs(sam.userId, line, version)

const keyOf = (food: string) => `food:${food}`

async function lineOf(key: string, household = sam.householdId) {
  const { rows } = await owner.query(
    `select l.state, l.to_buy, l.version, l.sessions from private.cuisiner_liste($1) l where l.line_key = $2`,
    [household, key])
  return rows[0]
}

/** La ligne telle que l'écran la lit, rangée dans son rayon. */
async function shownLine(key: string) {
  const list = await as(sam.userId, 'public.cuisiner_lit_la_liste()', []) as unknown as
    { aisles: { lines: { line_key: string; state: string; version: number }[] }[] }
  return list.aisles.flatMap(aisle => aisle.lines).find(line => line.line_key === key)!
}

async function savedLine(key: string, household = sam.householdId) {
  const { rows } = await owner.query(
    `select detached, detached_amount::float as detached_amount, detached_unit, resume_later, checked_at, version
       from public.shopping_line where household_id = $1 and line_key = $2`, [household, key])
  return rows[0]
}

async function overrides(session: string) {
  const { rows } = await owner.query(
    'select food_id, mode from public.cook_need_override where session_id = $1 order by mode, food_id', [session])
  return rows
}

async function sessionState(session: string) {
  const { rows } = await owner.query('select state from public.cook_session where id = $1', [session])
  return rows[0].state as string
}

async function stockCount(household = sam.householdId) {
  const { rows } = await owner.query('select count(*)::int as count from public.stock_item where household_id = $1',
    [household])
  return rows[0].count as number
}

async function stock(food: string, quantity: number, unit: string, household = sam.householdId) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'Article du banc', $2, $3, $4, 'placard')`, [household, food, quantity, unit])
}

/** La session du foyer jusqu'à son rangement, par les transitions permises. */
async function store(session: string) {
  for (const next of ['cooking', 'to_store', 'stored'])
    await owner.query('update public.cook_session set state = $2 where id = $1', [session, next])
}

/** Des pâtes et des épinards qui comptent dans le plat, de la muscade qui n'y compte pas (2 g sur 1 302). */
async function foods() {
  return {
    pasta: await addFood(owner, 'Pâtes du banc'),
    spinach: await addFood(owner, 'Épinards du banc'),
    nutmeg: await addFood(owner, 'Muscade du banc'),
  }
}

/** Une session de 4 parts d'une recette de 4 parts qui demande ces ingrédients, en courses. */
async function cooking(ingredients: Ingredient[], title = 'Lasagnes', state: SessionState = 'shopping',
  household = sam.householdId) {
  const recipe = await addRecipe(owner, household, ingredients)
  const session = await addSession(owner, household, state, [{ recipe, servings: 4, title }])
  return { recipe, session }
}

/** Les lasagnes : les pâtes sont au placard ; restent les épinards, qui comptent, et la muscade, qui ne compte pas. */
async function lasagna(household = sam.householdId) {
  const food = await foods()
  await stock(food.pasta, 500, 'g', household)
  const { session } = await cooking([
    { food: food.pasta, qty: 500, unit: 'g', grams: 500 },
    { food: food.spinach, qty: 800, unit: 'g', grams: 800 },
    { food: food.nutmeg, qty: 2, unit: 'g', grams: 2 },
  ], 'Lasagnes', 'shopping', household)
  return { ...food, session }
}

/** Une session où ne reste que la muscade. */
async function onlyNutmeg() {
  const food = await foods()
  await stock(food.pasta, 500, 'g')
  const { session } = await cooking([
    { food: food.pasta, qty: 500, unit: 'g', grams: 500 },
    { food: food.nutmeg, qty: 2, unit: 'g', grams: 2 },
  ])
  return { ...food, session }
}

/** Joue `body` dans une transaction annulée à la fin. */
const rolledBack = (body: () => Promise<void>) => async () => {
  await owner.query('begin')
  try {
    await body()
  } finally {
    await owner.query('rollback')
  }
}

beforeAll(async () => {
  sam = await makeActor('sam-finir-0380')
  neighbour = await makeActor('voisin-finir-0380')
  owner = await connexion()
})

afterAll(async () => {
  for (const client of opened) await client.end().catch(() => {})
  const fail = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, neighbour.userId])
    fail(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  fail('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('« J’ai fini » sans reste', () => {
  it('toujours actif : rien n’est écrit, la réponse rend l’état de la session', rolledBack(async () => {
    const { pasta } = await foods()
    await stock(pasta, 500, 'g')
    const { session } = await cooking([{ food: pasta, qty: 500, unit: 'g', grams: 500 }], 'Pâtes', 'ready')

    for (const mode of ['have_them', 'keep_them', 'remove'])
      expect(await finish(session, mode), mode).toEqual({ status: 'ok', state: 'ready', blocking: [] })
    expect(await overrides(session)).toEqual([])
  }))
})

describe('« Je les ai déjà » (have_them)', () => {
  it('les articles restants passent dans « Déjà chez toi », sans rien au placard ; la session est prête',
    rolledBack(async () => {
      const { spinach, nutmeg, session } = await lasagna()
      const before = await stockCount()

      expect(await finish(session, 'have_them')).toEqual({ status: 'ok', state: 'ready', blocking: [] })

      expect(await overrides(session)).toEqual(
        [spinach, nutmeg].sort().map(food => ({ food_id: food, mode: 'have' })))
      expect(await lineOf(keyOf(spinach))).toMatchObject({ state: 'at_home', to_buy: {} })
      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'at_home', to_buy: {} })
      expect(await stockCount()).toBe(before)
    }))

  it('une ligne prise en partie se dit complète', rolledBack(async () => {
    const { spinach, session } = await lasagna()
    await as(sam.userId, 'public.cuisiner_coche($1, $2, 0)', [keyOf(spinach), JSON.stringify([{ amount: 300, unit: 'g' }])])
    expect(await lineOf(keyOf(spinach))).toMatchObject({ state: 'partly' })

    expect(await finish(session, 'have_them')).toMatchObject({ state: 'ready', blocking: [] })
    expect(await lineOf(keyOf(spinach))).toMatchObject({ state: 'checked', to_buy: {} })
  }))
})

describe('« Je repasserai » (keep_them, critère 11)', () => {
  it('un ingrédient mineur devient une ligne détachée « à reprendre », de ce qu’il restait à acheter ; prête',
    rolledBack(async () => {
      const { nutmeg, session } = await onlyNutmeg()
      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_buy', to_buy: { g: 50 } })

      expect(await finish(session, 'keep_them')).toEqual({ status: 'ok', state: 'ready', blocking: [] })

      expect(await overrides(session)).toEqual([{ food_id: nutmeg, mode: 'kept' }])
      expect(await savedLine(keyOf(nutmeg))).toMatchObject(
        { detached: true, detached_amount: 50, detached_unit: 'g', resume_later: true })
      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_resume', to_buy: { g: 50 } })
    }))

  it('la ligne reste sur la liste quand la session est rangée', rolledBack(async () => {
    const { nutmeg, session } = await onlyNutmeg()
    await finish(session, 'keep_them')

    await store(session)

    expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_resume', to_buy: { g: 50 }, sessions: [] })
  }))

  it('un ingrédient qui compte bloque la session : « à reprendre », sans être détaché', rolledBack(async () => {
    const { spinach, nutmeg, session } = await lasagna()

    expect(await finish(session, 'keep_them'))
      .toEqual({ status: 'ok', state: 'shopping', blocking: [keyOf(spinach)] })

    expect(await overrides(session)).toEqual([{ food_id: nutmeg, mode: 'kept' }])
    expect(await savedLine(keyOf(spinach))).toMatchObject({ detached: false, resume_later: true })
    expect(await lineOf(keyOf(spinach))).toMatchObject({ state: 'to_resume', to_buy: { g: 800 } })
    expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_resume', to_buy: { g: 50 } })
  }))

  it('une ligne prise en partie bloque, même mineure : sa coche ne laisserait pas de reste', rolledBack(async () => {
    const { nutmeg, session } = await onlyNutmeg()
    await owner.query('update public.recipe_ingredient set qty = 120, grams_reference = 20 where food_id = $1', [nutmeg])
    await as(sam.userId, 'public.cuisiner_coche($1, $2, 0)', [keyOf(nutmeg), JSON.stringify([{ amount: 50, unit: 'g' }])])

    expect(await finish(session, 'keep_them')).toEqual({ status: 'ok', state: 'shopping', blocking: [keyOf(nutmeg)] })
    expect(await overrides(session)).toEqual([])
    expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'partly', to_buy: { g: 100 } })
  }))

  it('une ligne prise en partie se lit « à reprendre », de son reste, et se complète encore de sa coche',
    rolledBack(async () => {
      const { nutmeg, session } = await onlyNutmeg()
      await owner.query('update public.recipe_ingredient set qty = 120, grams_reference = 20 where food_id = $1', [nutmeg])
      await as(sam.userId, 'public.cuisiner_coche($1, $2, 0)', [keyOf(nutmeg), JSON.stringify([{ amount: 50, unit: 'g' }])])
      await finish(session, 'keep_them')

      const shown = await shownLine(keyOf(nutmeg))
      expect(shown).toMatchObject({ state: 'to_resume', to_buy: [{ amount: 100, unit: 'g' }] })

      expect(await as(sam.userId, 'public.cuisiner_coche($1, $2, $3)',
        [keyOf(nutmeg), JSON.stringify([{ amount: 100, unit: 'g' }]), shown.version])).toMatchObject({ status: 'ok' })
      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'checked', to_buy: {} })
    }))

  it('une ligne cochée il y a longtemps repart détachée, sans sa vieille coche ni le lien au placard',
    rolledBack(async () => {
      const { nutmeg, session } = await onlyNutmeg()
      await owner.query(
        `insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_at)
         values ($1, $2, $3, 'Muscade du banc', '[{"amount": 10, "unit": "g"}]', now() - interval '30 days')`,
        [sam.householdId, keyOf(nutmeg), nutmeg])
      await owner.query(
        `insert into public.stock_item (household_id, label, food_id, quantity, unit, location, shopping_line_id)
         values ($1, 'Muscade', $2, 1, 'g', 'placard', $3)`, [sam.householdId, nutmeg, keyOf(nutmeg)])
      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_buy', to_buy: { g: 50 } })

      expect(await finish(session, 'keep_them')).toMatchObject({ state: 'ready', blocking: [] })

      expect(await savedLine(keyOf(nutmeg))).toMatchObject(
        { detached: true, detached_amount: 50, detached_unit: 'g', checked_at: null })
      const { rows } = await owner.query('select shopping_line_id from public.stock_item where food_id = $1', [nutmeg])
      expect(rows).toEqual([{ shopping_line_id: null }])
      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_resume', to_buy: { g: 50 } })
    }))

  it('une seconde session qui garde le même article l’ajoute à ce qui était déjà à reprendre', rolledBack(async () => {
    const { pasta, nutmeg, session } = await onlyNutmeg()
    await finish(session, 'keep_them')
    await stock(pasta, 500, 'g')
    const second = await cooking([
      { food: pasta, qty: 500, unit: 'g', grams: 500 }, { food: nutmeg, qty: 80, unit: 'g', grams: 2 }], 'Gratin')
    expect(await lineOf(keyOf(nutmeg))).toMatchObject({ to_buy: { g: 150 } })

    expect(await finish(second.session, 'keep_them')).toMatchObject({ state: 'ready', blocking: [] })

    expect(await savedLine(keyOf(nutmeg))).toMatchObject({ detached_amount: 150, detached_unit: 'g' })
    expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_resume', to_buy: { g: 150 } })
  }))

  it('ce qui restait en deux unités : la ligne garde l’article, sans quantité', rolledBack(async () => {
    const { pasta, nutmeg } = await foods()
    await stock(pasta, 500, 'g')
    const { session } = await cooking([{ food: pasta, qty: 500, unit: 'g', grams: 500 },
      { food: nutmeg, qty: 2, unit: 'g', grams: 2 }, { food: nutmeg, qty: 1, unit: 'cl', grams: 1 }])
    expect(await lineOf(keyOf(nutmeg))).toMatchObject({ to_buy: { g: 50, cl: 10 } })

    expect(await finish(session, 'keep_them')).toMatchObject({ state: 'ready', blocking: [] })

    expect(await savedLine(keyOf(nutmeg))).toMatchObject({ detached: true, detached_amount: null, detached_unit: null })
    expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_resume', to_buy: {} })
  }))

  it('rejoué : un seul effet', rolledBack(async () => {
    const { spinach, nutmeg, session } = await lasagna()
    await finish(session, 'keep_them')
    const [spinachLine, nutmegLine] = [await savedLine(keyOf(spinach)), await savedLine(keyOf(nutmeg))]

    expect(await finish(session, 'keep_them'))
      .toEqual({ status: 'ok', state: 'shopping', blocking: [keyOf(spinach)] })

    expect(await savedLine(keyOf(spinach))).toEqual(spinachLine)
    expect(await savedLine(keyOf(nutmeg))).toEqual(nutmegLine)
  }))
})

// Vérification finale du 18/12 (T4-42) : après deux sessions annulées, une nouvelle session s'ouvrait sur « Œuf 2 à
// reprendre », que personne n'avait gardé pour elle.
describe('« Je repasserai », puis la session annulée (§ 9.5)', () => {
  const cancel = (session: string) => as(sam.userId, 'public.cuisiner_annule_la_session($1)', [session])

  it('la ligne détachée reste « à reprendre » ; celle qu’elle seule demandait part sans sa marque',
    rolledBack(async () => {
      const { spinach, nutmeg, session } = await lasagna()
      await finish(session, 'keep_them')

      expect(await cancel(session)).toMatchObject({ status: 'ok' })

      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'to_resume', to_buy: { g: 50 }, sessions: [] })
      expect(await lineOf(keyOf(spinach))).toBeUndefined()
      expect(await savedLine(keyOf(spinach))).toMatchObject({ detached: false, resume_later: false })
      const next = await cooking([{ food: spinach, qty: 800, unit: 'g', grams: 800 }], 'Épinards à la crème')
      expect(await lineOf(keyOf(spinach)))
        .toMatchObject({ state: 'to_buy', to_buy: { g: 800 }, sessions: [next.session] })
    }))

  it('la marque reste tant qu’une autre session demande la ligne', rolledBack(async () => {
    const { spinach, session } = await lasagna()
    const other = await cooking([{ food: spinach, qty: 400, unit: 'g', grams: 400 }], 'Tarte aux épinards')
    await finish(session, 'keep_them')

    await cancel(session)
    expect(await lineOf(keyOf(spinach))).toMatchObject({ state: 'to_resume', sessions: [other.session] })

    await cancel(other.session)
    expect(await savedLine(keyOf(spinach))).toMatchObject({ resume_later: false })
  }))

  it('une ligne prise en partie garde sa coche, sans la marque', rolledBack(async () => {
    const { nutmeg, session } = await onlyNutmeg()
    await owner.query('update public.recipe_ingredient set qty = 120, grams_reference = 20 where food_id = $1', [nutmeg])
    await as(sam.userId, 'public.cuisiner_coche($1, $2, 0)', [keyOf(nutmeg), JSON.stringify([{ amount: 50, unit: 'g' }])])
    await finish(session, 'keep_them')

    await cancel(session)

    expect(await savedLine(keyOf(nutmeg))).toMatchObject({ resume_later: false, checked_at: expect.any(Date) })
    expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'checked', sessions: [] })
  }))
})

describe('« Enlève-les » (remove, critère 11)', () => {
  it('un article mineur quitte la liste, la recette le note, la session est prête', rolledBack(async () => {
    const { nutmeg, session } = await onlyNutmeg()

    expect(await finish(session, 'remove')).toEqual({ status: 'ok', state: 'ready', blocking: [] })

    expect(await overrides(session)).toEqual([{ food_id: nutmeg, mode: 'without' }])
    expect(await lineOf(keyOf(nutmeg))).toBeUndefined()
  }))

  it('un ingrédient qui compte n’est pas retiré : il bloque, et la question est posée avant', rolledBack(async () => {
    const { spinach, nutmeg, session } = await lasagna()

    expect(await finish(session, 'remove')).toEqual({ status: 'ok', state: 'shopping', blocking: [keyOf(spinach)] })

    expect(await overrides(session)).toEqual([{ food_id: nutmeg, mode: 'without' }])
    expect(await lineOf(keyOf(spinach))).toMatchObject({ state: 'to_buy', to_buy: { g: 800 } })
  }))
})

describe('ce que « J’ai fini » ne touche pas', () => {
  it('ni les articles des autres sessions, ni ceux ajoutés à la main, ni ce que le placard couvre',
    rolledBack(async () => {
      const { spinach, nutmeg, session } = await lasagna()
      const other = await cooking([{ food: spinach, qty: 200, unit: 'g', grams: 200 }], 'Quiche')
      await as(sam.userId, 'public.cuisiner_ajoute_un_article($1, $2, null)', [crypto.randomUUID(), 'Piles'])

      for (const mode of ['have_them', 'remove']) {
        await owner.query('savepoint mode')
        await finish(session, mode)
        expect(await overrides(other.session), mode).toEqual([])
        expect(await lineOf('label:piles'), mode).toMatchObject({ state: 'to_buy' })
        await owner.query('rollback to savepoint mode')
      }
      await finish(session, 'have_them')
      expect(await lineOf(keyOf(spinach))).toMatchObject({ state: 'to_buy', to_buy: { g: 200 },
        sessions: [session, other.session].sort() })
      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'at_home' })
    }))
})

describe('« Non, j’en ai » (§ 9.3)', () => {
  it('la ligne passe dans « Déjà chez toi » pour les sessions qui la demandent ; sans rien au placard',
    rolledBack(async () => {
      const { nutmeg, session } = await onlyNutmeg()
      const before = await stockCount()

      expect(await haveIt(keyOf(nutmeg))).toEqual({ status: 'ok', version: 0, ready: [session] })

      expect(await overrides(session)).toEqual([{ food_id: nutmeg, mode: 'have' }])
      expect(await lineOf(keyOf(nutmeg))).toMatchObject({ state: 'at_home' })
      expect(await sessionState(session)).toBe('ready')
      expect(await stockCount()).toBe(before)
    }))

  it('seules les sessions que le placard ne couvre pas', rolledBack(async () => {
    const { spinach, session } = await lasagna()
    const first = await cooking([{ food: spinach, qty: 300, unit: 'g', grams: 300 }], 'Quiche', 'shopping')
    await owner.query('update public.cook_session set created_at = $2 where id = $1',
      [first.session, new Date(Date.now() - 3_600_000)])
    await stock(spinach, 300, 'g')

    expect(await haveIt(keyOf(spinach))).toMatchObject({ status: 'ok' })
    expect(await overrides(first.session)).toEqual([])
    expect((await overrides(session)).filter(o => o.food_id === spinach)).toEqual([{ food_id: spinach, mode: 'have' }])
  }))

  it('redit : c’est déjà fait, quelle que soit la version', rolledBack(async () => {
    const { nutmeg } = await onlyNutmeg()
    await haveIt(keyOf(nutmeg))

    expect(await haveIt(keyOf(nutmeg), 7)).toEqual({ status: 'already_done', version: 0 })
  }))

  it('un article ajouté à la main n’est pas celui d’une recette', rolledBack(async () => {
    await as(sam.userId, 'public.cuisiner_ajoute_un_article($1, $2, null)', [crypto.randomUUID(), 'Piles'])

    expect(await haveIt('label:piles', 1)).toEqual({ status: 'pas_une_recette' })
  }))

  it('une version périmée, une ligne cochée, une ligne d’un autre foyer : la ligne a changé', rolledBack(async () => {
    const { spinach, nutmeg, session } = await lasagna()
    await as(sam.userId, 'public.cuisiner_coche($1, $2, 0)', [keyOf(nutmeg), JSON.stringify([{ amount: 50, unit: 'g' }])])

    expect(await haveIt(keyOf(spinach), 3)).toEqual({ status: 'ligne_changee' })
    expect(await haveIt(keyOf(nutmeg), 1)).toEqual({ status: 'ligne_changee' })
    expect(await haveItAs(neighbour.userId, keyOf(spinach), 0)).toEqual({ status: 'ligne_changee' })
    expect(await haveIt('label:piles', 0)).toEqual({ status: 'ligne_changee' })
    expect(await overrides(session)).toEqual([])
  }))
})

describe('ce qui est refusé', () => {
  it('une session inconnue ou d’un autre foyer : introuvable', rolledBack(async () => {
    const { session } = await lasagna(neighbour.householdId)

    expect(await finish(session, 'have_them')).toEqual({ status: 'session_introuvable' })
    expect(await finish(crypto.randomUUID(), 'have_them')).toEqual({ status: 'session_introuvable' })
    expect(await overrides(session)).toEqual([])
  }))

  it('une session en cuisine ou rangée : son état ne s’y prête pas', rolledBack(async () => {
    const { pasta } = await foods()
    for (const state of ['stored', 'cancelled', 'cooking'] as const) {
      const { session } = await cooking([{ food: pasta, qty: 500, unit: 'g', grams: 500 }], 'Pâtes', state)
      expect(await finish(session, 'have_them'), state).toEqual({ status: 'session_etat_incompatible', state })
    }
  }))

  it('un choix inconnu ou un paramètre nul : paramètre invalide', rolledBack(async () => {
    const { session } = await onlyNutmeg()
    for (const [target, mode] of [[session, 'all'], [null, 'remove'], [session, null]] as const)
      expect(await finishAs(sam.userId, target, mode)).toEqual({ status: 'parametre_invalide' })
    for (const [line, version] of [[null, 0], ['label:piles', null], ['label:piles', -1]] as const)
      expect(await haveItAs(sam.userId, line, version)).toEqual({ status: 'parametre_invalide' })
  }))

  it('sans foyer : aucun foyer', rolledBack(async () => {
    const orphan = (await makeOrphan()).userId
    try {
      expect(await finishAs(orphan, crypto.randomUUID(), 'remove')).toEqual({ status: 'aucun_foyer' })
      expect(await haveItAs(orphan, 'label:piles', 0)).toEqual({ status: 'aucun_foyer' })
    } finally {
      await admin().auth.admin.deleteUser(orphan)
    }
  }))
})

describe('deux connexions', () => {
  async function phone() {
    const client = await connexion()
    opened.push(client)
    return client
  }

  async function gesture(client: pg.Client, person: string, sql: string, params: unknown[], commit = true) {
    await commeLui(client, person)
    const { rows } = await client.query(`select ${sql} as result`, params)
    if (commit) await client.query('commit')
    return rows[0].result as Result
  }

  it('« J’ai fini » sur les deux téléphones : Léa attend Sam, puis n’ajoute rien à ce qui est gardé', async () => {
    const actor = await makeActor('sam-deux-finir-0380')
    const partner = (await makeOrphan()).userId
    await owner.query(`insert into public.user_profile (id, household_id, display_name) values ($1, $2, 'Léa')`,
      [partner, actor.householdId])
    const { nutmeg, session } = await lasagna(actor.householdId)
    try {
      const [samPhone, leaPhone] = [await phone(), await phone()]
      expect(await gesture(samPhone, actor.userId, `public.cuisiner_finit_les_courses($1, 'keep_them')`, [session],
        false)).toMatchObject({ status: 'ok' })
      const second = suivie(gesture(leaPhone, partner, `public.cuisiner_finit_les_courses($1, 'keep_them')`,
        [session]))
      await attends(500)
      expect(second.fini).toBe(false)

      await samPhone.query('commit')

      expect(await second.p).toMatchObject({ status: 'ok', state: 'shopping' })
      expect(await savedLine(keyOf(nutmeg), actor.householdId)).toMatchObject({ detached_amount: 50, version: 1 })
    } finally {
      for (const user of [actor.userId, partner]) await admin().auth.admin.deleteUser(user)
      await admin().from('household').delete().eq('id', actor.householdId)
      await owner.query('delete from public.recipe where owner_household_id = $1', [actor.householdId])
    }
  })
})
