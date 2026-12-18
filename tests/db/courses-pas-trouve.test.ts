/**
 * Ce que les migrations 0379 et 0622 doivent tenir : « Pas trouvé » sur une ligne de la liste (spec § 9.4 ; critère 10).
 * `public.cuisiner_pas_trouve(ligne, choix, version)` : `replace` propose un voisin sûr sans rien écrire, `later`
 * marque la ligne « à reprendre », `without` retire un ingrédient mineur ou demande de retirer la recette.
 * `public.cuisiner_remplace(ligne, aliment, version)` : « D'accord », la recette de la session note le remplacement.
 * Les cas ordinaires jouent dans une transaction annulée ; ceux de deux connexions, sur un foyer à eux, validés.
 */
import { readFileSync } from 'node:fs'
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

const notFoundAs = (person: string, line: string | null, choice: string | null, version: number | null) =>
  as(person, 'public.cuisiner_pas_trouve($1, $2, $3)', [line, choice, version])
const notFound = (line: string, choice: string, version = 0) => notFoundAs(sam.userId, line, choice, version)
const replaceAs = (person: string, line: string | null, food: string | null, version: number | null) =>
  as(person, 'public.cuisiner_remplace($1, $2, $3)', [line, food, version])
const replace = (line: string, food: string, version = 0) => replaceAs(sam.userId, line, food, version)

const keyOf = (food: string) => `food:${food}`

async function ciqual(code: string) {
  const { rows } = await owner.query(`select id from public.food where source = 'ciqual' and source_code = $1`, [code])
  return rows[0].id as string
}

async function lineOf(key: string, household = sam.householdId) {
  const { rows } = await owner.query(
    `select l.label, l.aisle, l.state, l.to_buy, l.version, l.sessions from private.cuisiner_liste($1) l
      where l.line_key = $2`, [household, key])
  return rows[0]
}

async function substitutions(session: string) {
  const { rows } = await owner.query(
    `select recipe_id, from_food_id, to_food_id, to_amount::float as to_amount, to_unit from public.cook_substitution
      where session_id = $1 order by recipe_id`, [session])
  return rows
}

async function overrides(session: string) {
  const { rows } = await owner.query(
    'select food_id, mode from public.cook_need_override where session_id = $1 order by food_id', [session])
  return rows
}

async function savedLines(household = sam.householdId) {
  const { rows } = await owner.query(
    'select line_key, resume_later, removed_at is not null as removed from public.shopping_line where household_id = $1',
    [household])
  return rows
}

async function sessionState(session: string) {
  const { rows } = await owner.query('select state from public.cook_session where id = $1', [session])
  return rows[0].state as string
}

async function stock(food: string, quantity: number, unit: string, household = sam.householdId) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'Article du banc', $2, $3, $4, 'placard')`, [household, food, quantity, unit])
}

/** Une session de 4 parts d'une recette de 4 parts qui demande ces ingrédients, en courses. */
async function cooking(ingredients: Ingredient[], title = 'Lasagnes', state: SessionState = 'shopping',
  household = sam.householdId) {
  const recipe = await addRecipe(owner, household, ingredients)
  const session = await addSession(owner, household, state, [{ recipe, servings: 4, title }])
  return { recipe, session }
}

/** Les allergies du foyer, comme le double de test de R10 : le corps des deux fonctions change dans la transaction. */
async function allergies(...allergens: string[]) {
  await owner.query(`create or replace function private.allergies_du_foyer(p_household uuid)
    returns table (allergen text) language sql stable set search_path = '' as $$
      select a from unnest(array[${allergens.map(a => `'${a}'`).join(', ')}]::text[]) a $$`)
  await owner.query(`create or replace function private.allergies_connues(p_household uuid)
    returns boolean language sql stable set search_path = '' as $$ select true $$`)
}

/** Les goûts de Sam (0350), dans la transaction en cours. */
async function tastes(vegetarian: boolean, moreProtein = false) {
  await owner.query(
    `insert into public.person_food_preference (person_id, vegetarian, more_protein) values ($1, $2, $3)
     on conflict (person_id) do update set vegetarian = excluded.vegetarian, more_protein = excluded.more_protein`,
    [sam.userId, vegetarian, moreProtein])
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
  sam = await makeActor('sam-pas-trouve-0379')
  neighbour = await makeActor('voisin-pas-trouve-0379')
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

describe('la table des voisins', () => {
  it('chaque aliment nommé existe une fois ; une famille partage son sous-groupe, et son état à poids égal',
    async () => {
      const { rows } = await owner.query(
        `select v.family, v.source_code, v.weight::float as weight, f.state, f.ciqual_subgroup
           from private.cuisiner_voisins() v
           left join public.food f on f.source = 'ciqual' and f.source_code = v.source_code
          order by v.family, v.preference`)
      expect(rows.length).toBeGreaterThan(0)
      expect(rows.filter(row => row.state === null).map(row => row.source_code)).toEqual([])
      expect(new Set(rows.map(row => row.source_code)).size).toBe(rows.length)
      const families = Map.groupBy(rows, row => row.family as string)
      for (const [family, members] of families) {
        expect(members.length, family).toBeGreaterThan(1)
        expect(new Set(members.map(row => row.ciqual_subgroup)).size, family).toBe(1)
        for (const sameWeight of Map.groupBy(members, row => row.weight as number).values())
          expect(new Set(sameWeight.map(row => row.state)).size, family).toBe(1)
      }
    })

  // Vérification du 18/12 : « Pas de lentille verte ? Lentille verte, 800 g » proposait les lentilles cuites.
  it('chaque voisin a son nom sur la liste, du sec au cuit aussi : la ligne remplacée change de nom (§ 9.4)',
    async () => {
      const { rows } = await owner.query(
        `select v.family, private.cuisiner_nom_d_un_aliment(f.name) as name
           from private.cuisiner_voisins() v
           join public.food f on f.source = 'ciqual' and f.source_code = v.source_code`)
      for (const [family, members] of Map.groupBy(rows, row => row.family as string))
        expect(new Set(members.map(row => row.name)).size, family).toBe(members.length)
    })

  it('un poids qui change vient du rendement de cuisson du référentiel (Bognár)', async () => {
    const { rows } = await owner.query(
      `select v.family, v.source_code, v.weight::float as weight from private.cuisiner_voisins() v
        order by v.family, v.weight, v.preference`)
    const conversions = JSON.parse(readFileSync(new URL('../../seed/conversions.json', import.meta.url), 'utf8'))
    const yields = new Map((conversions.cooking_yield.par_code as { ciqual_code: string; factor: number }[])
      .map(entry => [entry.ciqual_code, entry.factor]))
    for (const [family, members] of Map.groupBy(rows, row => row.family as string)) {
      const weights = new Set(members.map(row => row.weight as number))
      if (weights.size === 1) continue
      const lightest = members.filter(row => row.weight === 1)
      expect(lightest.length, family).toBeGreaterThan(0)
      for (const raw of lightest)
        expect(weights, `${family} : ${raw.source_code}`).toEqual(new Set([1, yields.get(raw.source_code)]))
    }
  })
})

describe('« Remplacer » (§ 9.4, critère 10)', () => {
  it('des épinards frais : des épinards surgelés, sous le nom de la liste, même quantité, au rayon surgelés ; rien n’est écrit',
    rolledBack(async () => {
      const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
      await cooking([{ food: fresh, qty: 800, unit: 'g' }])

      expect(await notFound(keyOf(fresh), 'replace')).toEqual({
        status: 'ok',
        proposal: { food_id: frozen, name: 'Épinard surgelé', aisle: 'frozen',
          quantities: [{ amount: 800, unit: 'g' }] },
        allergies_known: false,
      })
      expect(await savedLines()).toEqual([])
    }))

  it('« D’accord » : la ligne devient le remplaçant, sous son nom et dans son rayon, et la recette note le remplacement',
    rolledBack(async () => {
      const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
      const { recipe, session } = await cooking([{ food: fresh, qty: 800, unit: 'g' }])

      expect(await replace(keyOf(fresh), frozen)).toEqual({ status: 'ok', line_key: keyOf(frozen), ready: [] })

      expect(await lineOf(keyOf(fresh))).toBeUndefined()
      expect(await lineOf(keyOf(frozen))).toMatchObject({
        label: 'Épinard surgelé', aisle: 'frozen', state: 'to_buy', to_buy: { g: 800 } })
      expect(await substitutions(session)).toEqual([
        { recipe_id: recipe, from_food_id: fresh, to_food_id: frozen, to_amount: 800, to_unit: 'g' }])
    }))

  it('le remplaçant déjà au placard rend la session prête, et le plan est à refaire', rolledBack(async () => {
    const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
    const { session } = await cooking([{ food: fresh, qty: 800, unit: 'g' }])
    await stock(frozen, 1, 'kg')
    const { rows: [before] } = await owner.query('select inputs_epoch from public.cook_session where id = $1', [session])

    expect(await replace(keyOf(fresh), frozen)).toEqual({ status: 'ok', line_key: keyOf(frozen), ready: [session] })

    expect(await sessionState(session)).toBe('ready')
    const { rows: [after] } = await owner.query('select inputs_epoch from public.cook_session where id = $1', [session])
    expect(Number(after.inputs_epoch)).toBe(Number(before.inputs_epoch) + 1)
  }))

  it('remplacer le remplaçant garde l’aliment d’origine ; revenir à lui efface le remplacement',
    rolledBack(async () => {
      const [plain, organic, label] = [await ciqual('36017'), await ciqual('36039'), await ciqual('36040')]
      const { recipe, session } = await cooking([{ food: plain, qty: 600, unit: 'g' }], 'Poulet rôti')

      expect((await notFound(keyOf(plain), 'replace')).proposal).toMatchObject({ food_id: organic, name: 'Poulet bio' })
      await replace(keyOf(plain), organic)
      expect((await notFound(keyOf(organic), 'replace')).proposal).toMatchObject({ food_id: plain, name: 'Poulet' })
      await replace(keyOf(organic), label)
      expect(await lineOf(keyOf(label))).toMatchObject({ label: 'Poulet label rouge' })
      expect(await substitutions(session)).toEqual([
        { recipe_id: recipe, from_food_id: plain, to_food_id: label, to_amount: 600, to_unit: 'g' }])

      await replace(keyOf(label), plain)
      expect(await substitutions(session)).toEqual([])
      expect(await lineOf(keyOf(plain))).toMatchObject({ state: 'to_buy', to_buy: { g: 600 } })
    }))

  it('seules les sessions que le placard ne couvre pas changent de recette', rolledBack(async () => {
    const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
    const first = await cooking([{ food: fresh, qty: 300, unit: 'g' }], 'Quiche')
    const second = await cooking([{ food: fresh, qty: 500, unit: 'g' }], 'Lasagnes')
    await stock(fresh, 300, 'g')

    expect((await notFound(keyOf(fresh), 'replace')).proposal)
      .toMatchObject({ quantities: [{ amount: 500, unit: 'g' }] })
    await replace(keyOf(fresh), frozen)

    expect(await substitutions(first.session)).toEqual([])
    expect(await substitutions(second.session)).toEqual([
      { recipe_id: second.recipe, from_food_id: fresh, to_food_id: frozen, to_amount: 500, to_unit: 'g' }])
    expect(await lineOf(keyOf(fresh))).toMatchObject({ state: 'at_home', sessions: [first.session] })
  }))

  it('sans voisin dans la table : pas de proposition', rolledBack(async () => {
    const saffron = await addFood(owner, 'Safran du banc', 'épices')
    await cooking([{ food: saffron, qty: 2, unit: 'g', grams: 2 }])

    expect(await notFound(keyOf(saffron), 'replace')).toEqual({ status: 'ok', proposal: null, allergies_known: false })
  }))

  it('un aliment demandé en deux unités par une même recette : pas de proposition', rolledBack(async () => {
    const fresh = await ciqual('20059')
    await cooking([{ food: fresh, qty: 800, unit: 'g' }, { food: fresh, qty: 2, unit: null }])

    expect((await notFound(keyOf(fresh), 'replace')).proposal).toBeNull()
  }))

  it('un voisin que la session fait déjà sans n’est pas proposé', rolledBack(async () => {
    const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
    const { session } = await cooking([{ food: fresh, qty: 800, unit: 'g' }])
    await owner.query(`insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, 'without')`,
      [session, frozen])

    expect((await notFound(keyOf(fresh), 'replace')).proposal).toBeNull()
    expect(await replace(keyOf(fresh), frozen)).toEqual({ status: 'remplacant_refuse' })
  }))

  it('un aliment qui n’est pas un voisin est refusé, rien n’est écrit', rolledBack(async () => {
    const [fresh, leek] = [await ciqual('20059'), await ciqual('20039')]
    const { session } = await cooking([{ food: fresh, qty: 800, unit: 'g' }])

    expect(await replace(keyOf(fresh), leek)).toEqual({ status: 'remplacant_refuse' })
    expect(await substitutions(session)).toEqual([])
  }))

  it('des oignons comptés en pièces : la proposition dit les pièces que la liste en achètera, arrondies au-dessus',
    rolledBack(async () => {
      const [fresh, frozen] = [await ciqual('20034'), await ciqual('20235')]
      await cooking([{ food: fresh, qty: 2.25, unit: null }], 'Soupe à l’oignon')
      expect(await lineOf(keyOf(fresh))).toMatchObject({ label: 'Oignon', to_buy: { piece: 3 } })

      expect((await notFound(keyOf(fresh), 'replace')).proposal)
        .toMatchObject({ food_id: frozen, name: 'Oignon surgelé', quantities: [{ amount: 3, unit: 'piece' }] })
      await replace(keyOf(fresh), frozen)
      expect(await lineOf(keyOf(frozen))).toMatchObject({ label: 'Oignon surgelé', aisle: 'frozen', to_buy: { piece: 3 } })
    }))

  it('des épinards en boîtes : la proposition et la recette disent des boîtes', rolledBack(async () => {
    const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
    const { recipe, session } = await cooking([{ food: fresh, qty: 2, unit: 'boîte' }], 'Épinards à la crème')

    expect((await notFound(keyOf(fresh), 'replace')).proposal)
      .toMatchObject({ food_id: frozen, quantities: [{ amount: 2, unit: 'boîte' }] })
    expect(await replace(keyOf(fresh), frozen)).toMatchObject({ status: 'ok' })
    expect(await substitutions(session)).toEqual([
      { recipe_id: recipe, from_food_id: fresh, to_food_id: frozen, to_amount: 2, to_unit: 'boîte' }])
    expect(await lineOf(keyOf(frozen))).toMatchObject({ state: 'to_buy', to_buy: { boîte: 2 } })
  }))
})

describe('les allergies du foyer (D7, par le double de test)', () => {
  it('connues : un voisin qui contient un allergène dit n’est ni proposé ni accepté', rolledBack(async () => {
    const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
    const { session } = await cooking([{ food: fresh, qty: 800, unit: 'g' }])
    await allergies('sulphite')
    await owner.query(`update public.food_allergen set contains = array['sulphite'], unverifiable = '{}'
                        where food_id = $1`, [frozen])

    expect(await notFound(keyOf(fresh), 'replace')).toEqual({ status: 'ok', proposal: null, allergies_known: true })
    expect(await replace(keyOf(fresh), frozen)).toEqual({ status: 'remplacant_refuse' })
    expect(await substitutions(session)).toEqual([])
  }))

  it('connues : un voisin qu’on ne peut pas vérifier, ou que les règles n’ont pas lu, n’est pas proposé',
    rolledBack(async () => {
      const [plain, organic, label] = [await ciqual('36017'), await ciqual('36039'), await ciqual('36040')]
      await cooking([{ food: plain, qty: 600, unit: 'g' }], 'Poulet rôti')
      await allergies('mustard')
      await owner.query(`update public.food_allergen set contains = '{}', unverifiable = array['mustard']
                          where food_id = $1`, [organic])
      await owner.query('delete from public.food_allergen where food_id = $1', [label])

      expect(await notFound(keyOf(plain), 'replace')).toEqual({ status: 'ok', proposal: null, allergies_known: true })
    }))

  it('connues, et le voisin ne contient aucune d’elles : il est proposé', rolledBack(async () => {
    const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
    await cooking([{ food: fresh, qty: 800, unit: 'g' }])
    await allergies('peanut')
    await owner.query(`insert into public.food_allergen (food_id, contains, unverifiable) values ($1, '{}', '{}')
                       on conflict (food_id) do update set contains = '{}', unverifiable = '{}'`, [frozen])

    expect(await notFound(keyOf(fresh), 'replace'))
      .toMatchObject({ proposal: { food_id: frozen }, allergies_known: true })
  }))
})

describe('du cru au cuit, au rendement de cuisson', () => {
  it('du riz cru introuvable : du riz cuit, 2,5 fois plus ; « D’accord » le note', rolledBack(async () => {
    const [raw, cooked] = [await ciqual('9100'), await ciqual('9104')]
    const { recipe, session } = await cooking([{ food: raw, qty: 200, unit: 'g' }], 'Riz cantonais')

    expect((await notFound(keyOf(raw), 'replace')).proposal)
      .toMatchObject({ food_id: cooked, name: 'Riz blanc cuit', quantities: [{ amount: 500, unit: 'g' }] })
    expect(await replace(keyOf(raw), cooked)).toEqual({ status: 'ok', line_key: keyOf(cooked), ready: [] })

    expect(await substitutions(session)).toEqual([
      { recipe_id: recipe, from_food_id: raw, to_food_id: cooked, to_amount: 500, to_unit: 'g' }])
    expect(await lineOf(keyOf(cooked)))
      .toMatchObject({ label: 'Riz blanc cuit', state: 'to_buy', to_buy: { g: 500 } })
  }))

  // Vérification finale du 18/12 : « Pâtes sèches cuites, 700 g », rangées à l'épicerie à côté des pâtes introuvables.
  it('des pâtes sèches introuvables : des pâtes cuites, sous ce nom et au rayon frais', rolledBack(async () => {
    const [dry, cooked] = [await ciqual('9810'), await ciqual('9811')]
    await cooking([{ food: dry, qty: 300, unit: 'g' }], 'Pâtes brie et courgette')

    expect((await notFound(keyOf(dry), 'replace')).proposal).toMatchObject(
      { food_id: cooked, name: 'Pâtes cuites', aisle: 'chilled', quantities: [{ amount: 700, unit: 'g' }] })
    await replace(keyOf(dry), cooked)

    expect(await lineOf(keyOf(cooked))).toMatchObject({ label: 'Pâtes cuites', aisle: 'chilled', to_buy: { g: 700 } })
  }))

  it('des lentilles cuites introuvables : des lentilles sèches, 2,3 fois moins, au gramme dans la recette ; la proposition dit ce que la liste achètera',
    rolledBack(async () => {
      const [cooked, dry] = [await ciqual('20505'), await ciqual('20504')]
      const { recipe, session } = await cooking([{ food: cooked, qty: 300, unit: 'g' }], 'Salade de lentilles')

      expect((await notFound(keyOf(cooked), 'replace')).proposal)
        .toMatchObject({ food_id: dry, quantities: [{ amount: 150, unit: 'g' }] })
      await replace(keyOf(cooked), dry)
      expect(await substitutions(session)).toEqual([
        { recipe_id: recipe, from_food_id: cooked, to_food_id: dry, to_amount: 130, to_unit: 'g' }])
      expect(await lineOf(keyOf(dry))).toMatchObject({ to_buy: { g: 150 } })
    }))

  it('revenir à l’aliment d’origine rend sa quantité et efface le remplacement', rolledBack(async () => {
    const [raw, cooked] = [await ciqual('9100'), await ciqual('9104')]
    const { session } = await cooking([{ food: raw, qty: 200, unit: 'g' }], 'Riz cantonais')
    await replace(keyOf(raw), cooked)

    expect((await notFound(keyOf(cooked), 'replace')).proposal)
      .toMatchObject({ food_id: raw, quantities: [{ amount: 200, unit: 'g' }] })
    await replace(keyOf(cooked), raw)

    expect(await substitutions(session)).toEqual([])
    expect(await lineOf(keyOf(raw))).toMatchObject({ state: 'to_buy', to_buy: { g: 200 } })
  }))

  it('un rendement ne se lit qu’en grammes : demandé à la pièce, ni proposé ni accepté', rolledBack(async () => {
    const [raw, cooked] = [await ciqual('9100'), await ciqual('9104')]
    const { session } = await cooking([{ food: raw, qty: 2, unit: null }], 'Riz cantonais')

    expect((await notFound(keyOf(raw), 'replace')).proposal).toBeNull()
    expect(await replace(keyOf(raw), cooked)).toEqual({ status: 'remplacant_refuse' })
    expect(await substitutions(session)).toEqual([])
  }))
})

describe('le régime du foyer (0350, amendement n° 14)', () => {
  it.each([['28720', '28501'], ['10021', '10038']])(
    'végétarien : ni viande ni poisson proposé ou accepté (%s)', (origin, neighbour) => rolledBack(async () => {
      const [from, to] = [await ciqual(origin), await ciqual(neighbour)]
      const { session } = await cooking([{ food: from, qty: 200, unit: 'g' }], 'Plat du banc')
      await tastes(true)

      expect((await notFound(keyOf(from), 'replace')).proposal).toBeNull()
      expect(await replace(keyOf(from), to)).toEqual({ status: 'remplacant_refuse' })
      expect(await substitutions(session)).toEqual([])
    })())

  it('« plus protéiné » est une préférence : il ne refuse rien', rolledBack(async () => {
    const [smoked, plain] = [await ciqual('28720'), await ciqual('28501')]
    await cooking([{ food: smoked, qty: 200, unit: 'g' }], 'Quiche')
    await tastes(false, true)

    expect((await notFound(keyOf(smoked), 'replace')).proposal).toMatchObject({ food_id: plain })
  }))
})

describe('« Je repasserai » (§ 9.4)', () => {
  it('la ligne reste à prendre, « à reprendre » ; la session ne devient pas prête', rolledBack(async () => {
    const fresh = await ciqual('20059')
    const { session } = await cooking([{ food: fresh, qty: 800, unit: 'g' }])

    expect(await notFound(keyOf(fresh), 'later')).toEqual({ status: 'ok', version: 1 })

    expect(await lineOf(keyOf(fresh))).toMatchObject({ state: 'to_resume', to_buy: { g: 800 }, version: 1 })
    expect(await sessionState(session)).toBe('shopping')
  }))

  it('redit, c’est déjà fait, quelle que soit la version', rolledBack(async () => {
    const fresh = await ciqual('20059')
    await cooking([{ food: fresh, qty: 800, unit: 'g' }])
    await notFound(keyOf(fresh), 'later')

    expect(await notFound(keyOf(fresh), 'later', 7)).toEqual({ status: 'already_done', version: 1 })
  }))

  it('un article ajouté à la main est marqué lui aussi', rolledBack(async () => {
    await as(sam.userId, 'public.cuisiner_ajoute_un_article($1, $2, null)', [crypto.randomUUID(), 'Piles'])

    expect(await notFound('label:piles', 'later', 1)).toEqual({ status: 'ok', version: 2 })
    expect(await lineOf('label:piles')).toMatchObject({ state: 'to_resume' })
  }))

  it('prise, la ligne n’est plus à reprendre : décochée, elle redevient à acheter', rolledBack(async () => {
    const fresh = await ciqual('20059')
    await cooking([{ food: fresh, qty: 800, unit: 'g' }])
    await notFound(keyOf(fresh), 'later')
    const taken = JSON.stringify([{ amount: 800, unit: 'g' }])

    await as(sam.userId, 'public.cuisiner_coche($1, $2, 1)', [keyOf(fresh), taken])
    await as(sam.userId, 'public.cuisiner_decoche($1, 2)', [keyOf(fresh)])

    expect(await lineOf(keyOf(fresh))).toMatchObject({ state: 'to_buy' })
  }))
})

describe('« On fait sans » (§ 9.4)', () => {
  it('un ingrédient mineur (sous 5 % du plat) quitte la liste, la recette le note, la session est prête',
    rolledBack(async () => {
      const [pasta, nutmeg] = [await addFood(owner, 'Pâtes du banc'), await addFood(owner, 'Muscade du banc')]
      const { session } = await cooking([
        { food: pasta, qty: 1000, unit: 'g', grams: 1000 }, { food: nutmeg, qty: 2, unit: null, grams: 40 }])
      await stock(pasta, 1, 'kg')

      expect(await notFound(keyOf(nutmeg), 'without')).toEqual({ status: 'ok', ready: [session] })

      expect(await lineOf(keyOf(nutmeg))).toBeUndefined()
      expect(await overrides(session)).toEqual([{ food_id: nutmeg, mode: 'without' }])
      expect(await sessionState(session)).toBe('ready')
    }))

  it('un ingrédient qui compte : la recette est à retirer, rien n’est écrit', rolledBack(async () => {
    const [pasta, fresh] = [await addFood(owner, 'Pâtes du banc'), await ciqual('20059')]
    const { recipe, session } = await cooking([
      { food: pasta, qty: 1000, unit: 'g', grams: 1000 }, { food: fresh, qty: 800, unit: 'g', grams: 800 }])

    expect(await notFound(keyOf(fresh), 'without')).toEqual({ status: 'remove_recipe',
      recipes: [{ session_id: session, recipe_id: recipe, title: 'Lasagnes' }] })
    expect(await overrides(session)).toEqual([])
  }))

  it('à 5 % tout juste, il compte ; un poids inconnu compte aussi', rolledBack(async () => {
    const [pasta, garlic, cream] = [await addFood(owner, 'Pâtes du banc'), await addFood(owner, 'Ail du banc'),
      await addFood(owner, 'Crème du banc')]
    await cooking([{ food: pasta, qty: 950, unit: 'g', grams: 950 }, { food: garlic, qty: 50, unit: 'g', grams: 50 }])
    await cooking([{ food: pasta, qty: 950, unit: 'g', grams: 950 }, { food: cream, qty: 2, unit: 'pot' }], 'Gratin')

    expect(await notFound(keyOf(garlic), 'without')).toMatchObject({ status: 'remove_recipe' })
    expect(await notFound(keyOf(cream), 'without')).toMatchObject({ status: 'remove_recipe' })
  }))

  it('seules les recettes où il compte sont nommées, d’une session que le placard ne couvre pas',
    rolledBack(async () => {
      const [pasta, fresh] = [await addFood(owner, 'Pâtes du banc'), await ciqual('20059')]
      const minor = await cooking([{ food: pasta, qty: 1000, unit: 'g', grams: 1000 },
        { food: fresh, qty: 20, unit: 'g', grams: 20 }], 'Pâtes')
      const major = await cooking([{ food: fresh, qty: 800, unit: 'g', grams: 800 }], 'Épinards à la crème')
      const covered = await cooking([{ food: fresh, qty: 800, unit: 'g', grams: 800 }], 'Soupe', 'shopping')
      await owner.query(`insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, 'have')`,
        [covered.session, fresh])

      expect(await notFound(keyOf(fresh), 'without')).toEqual({ status: 'remove_recipe',
        recipes: [{ session_id: major.session, recipe_id: major.recipe, title: 'Épinards à la crème' }] })
      expect(await overrides(minor.session)).toEqual([])
    }))

  it('le remplaçant d’un ingrédient compte au poids de l’ingrédient d’origine', rolledBack(async () => {
    const [pasta, fresh, frozen] = [await addFood(owner, 'Pâtes du banc'), await ciqual('20059'),
      await ciqual('20083')]
    const { session } = await cooking([{ food: pasta, qty: 1000, unit: 'g', grams: 1000 },
      { food: fresh, qty: 20, unit: 'g', grams: 20 }])
    await replace(keyOf(fresh), frozen)

    expect(await notFound(keyOf(frozen), 'without')).toMatchObject({ status: 'ok' })
    expect(await overrides(session)).toEqual([{ food_id: frozen, mode: 'without' }])
  }))

  it('un article ajouté à la main quitte la liste', rolledBack(async () => {
    await as(sam.userId, 'public.cuisiner_ajoute_un_article($1, $2, null)', [crypto.randomUUID(), 'Piles'])

    expect(await notFound('label:piles', 'without', 1)).toEqual({ status: 'ok', ready: [] })
    expect(await savedLines()).toEqual([{ line_key: 'label:piles', resume_later: false, removed: true }])
  }))

  it('une ligne qui n’est plus sur la liste : c’est déjà fait', rolledBack(async () => {
    expect(await notFound('label:piles', 'without', 3)).toEqual({ status: 'already_done' })
    expect(await notFound('label:piles', 'without_anyway', 3)).toEqual({ status: 'already_done' })
  }))
})

describe('« Non, je le fais sans » : un ingrédient qui compte, la recette gardée', () => {
  it('la ligne quitte la liste, la recette le note, la session est prête', rolledBack(async () => {
    const [pasta, fresh] = [await addFood(owner, 'Pâtes du banc'), await ciqual('20059')]
    const { session } = await cooking([
      { food: pasta, qty: 1000, unit: 'g', grams: 1000 }, { food: fresh, qty: 800, unit: 'g', grams: 800 }])
    await stock(pasta, 1, 'kg')

    expect(await notFound(keyOf(fresh), 'without_anyway')).toEqual({ status: 'ok', ready: [session] })

    expect(await lineOf(keyOf(fresh))).toBeUndefined()
    expect(await overrides(session)).toEqual([{ food_id: fresh, mode: 'without' }])
    expect(await sessionState(session)).toBe('ready')
  }))

  it('seules les sessions que la ligne retient le notent ; celle qui l’a déjà le garde', rolledBack(async () => {
    const fresh = await ciqual('20059')
    const open = await cooking([{ food: fresh, qty: 800, unit: 'g', grams: 800 }], 'Épinards à la crème')
    const covered = await cooking([{ food: fresh, qty: 800, unit: 'g', grams: 800 }], 'Soupe')
    await owner.query(`insert into public.cook_need_override (session_id, food_id, mode) values ($1, $2, 'have')`,
      [covered.session, fresh])

    expect(await notFound(keyOf(fresh), 'without_anyway')).toMatchObject({ status: 'ok' })

    expect(await overrides(open.session)).toEqual([{ food_id: fresh, mode: 'without' }])
    expect(await overrides(covered.session)).toEqual([{ food_id: fresh, mode: 'have' }])
  }))

  it('un reste gardé pour plus tard (« Je repasserai ») quitte la liste avec sa recette, qui le note',
    rolledBack(async () => {
      const fresh = await ciqual('20059')
      const { session } = await cooking([{ food: fresh, qty: 800, unit: 'g', grams: 800 }])
      await as(sam.userId, `public.cuisiner_finit_les_courses($1, 'keep_them')`, [session])
      const kept = await lineOf(keyOf(fresh))
      expect(kept.state).toBe('to_resume')

      expect(await notFound(keyOf(fresh), 'without', kept.version)).toMatchObject({ status: 'remove_recipe' })
      // La session n'attendait plus que ce reste : elle est prête.
      expect(await notFound(keyOf(fresh), 'without_anyway', kept.version)).toEqual({ status: 'ok', ready: [session] })

      expect(await lineOf(keyOf(fresh))).toBeUndefined()
      expect(await overrides(session)).toEqual([{ food_id: fresh, mode: 'without' }])
    }))
})

describe('ce qui est refusé', () => {
  it('une version périmée, une ligne cochée ou chez soi, une ligne d’un autre foyer : la ligne a changé',
    rolledBack(async () => {
      const [fresh, onion, leek] = [await ciqual('20059'), await ciqual('20034'), await ciqual('20039')]
      await cooking([{ food: fresh, qty: 800, unit: 'g' }, { food: onion, qty: 2 }, { food: leek, qty: 2 }])
      await stock(onion, 2, 'u')
      await as(sam.userId, 'public.cuisiner_coche($1, $2, 0)', [keyOf(leek), JSON.stringify([{ amount: 2, unit: 'piece' }])])

      for (const choice of ['replace', 'later', 'without', 'without_anyway']) {
        expect(await notFound(keyOf(fresh), choice, 4), choice).toEqual({ status: 'ligne_changee' })
        expect(await notFound(keyOf(onion), choice), choice).toEqual({ status: 'ligne_changee' })
        expect(await notFound(keyOf(leek), choice, 1), choice).toEqual({ status: 'ligne_changee' })
      }
      expect(await notFoundAs(neighbour.userId, keyOf(fresh), 'later', 0)).toEqual({ status: 'ligne_changee' })
      expect(await replace(keyOf(fresh), await ciqual('20083'), 4)).toEqual({ status: 'ligne_changee' })
      expect(await replaceAs(neighbour.userId, keyOf(fresh), await ciqual('20083'), 0))
        .toEqual({ status: 'ligne_changee' })
      expect(await savedLines(neighbour.householdId)).toEqual([])
    }))

  it('un choix inconnu ou un paramètre nul : paramètre invalide', rolledBack(async () => {
    const fresh = await ciqual('20059')
    for (const [line, choice, version] of [[keyOf(fresh), 'skip', 0], [null, 'later', 0], [keyOf(fresh), null, 0],
      [keyOf(fresh), 'later', null], [keyOf(fresh), 'later', -1]] as const)
      expect(await notFoundAs(sam.userId, line, choice, version)).toEqual({ status: 'parametre_invalide' })
    for (const [line, food, version] of [[null, fresh, 0], [keyOf(fresh), null, 0], [keyOf(fresh), fresh, null],
      [keyOf(fresh), fresh, -1]] as const)
      expect(await replaceAs(sam.userId, line, food, version)).toEqual({ status: 'parametre_invalide' })
  }))

  it('sans foyer : aucun foyer', rolledBack(async () => {
    const orphan = (await makeOrphan()).userId
    try {
      expect(await notFoundAs(orphan, 'label:piles', 'later', 0)).toEqual({ status: 'aucun_foyer' })
      expect(await replaceAs(orphan, 'label:piles', await ciqual('20059'), 0)).toEqual({ status: 'aucun_foyer' })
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

  /** Un foyer à lui, validé pour que deux connexions le voient : une session qui demande des épinards frais. */
  async function household(name: string) {
    const actor = await makeActor(name)
    const partner = (await makeOrphan()).userId
    await owner.query(`insert into public.user_profile (id, household_id, display_name) values ($1, $2, 'Léa')`,
      [partner, actor.householdId])
    const { recipe } = await cooking([{ food: await ciqual('20059'), qty: 800, unit: 'g' }], 'Lasagnes', 'shopping',
      actor.householdId)
    return { actor, partner, recipe }
  }

  async function forget({ actor, partner, recipe }: { actor: Actor; partner: string; recipe: string }) {
    for (const user of [actor.userId, partner]) await admin().auth.admin.deleteUser(user)
    await admin().from('household').delete().eq('id', actor.householdId)
    await owner.query('delete from public.recipe where id = $1', [recipe])
  }

  async function gesture(client: pg.Client, person: string, sql: string, params: unknown[], commit = true) {
    await commeLui(client, person)
    const { rows } = await client.query(`select ${sql} as result`, params)
    if (commit) await client.query('commit')
    return rows[0].result as Result
  }

  it('Sam remplace pendant que Léa fait sans : Léa attend, puis trouve la ligne changée', async () => {
    const home = await household('sam-deux-pas-trouve-0379')
    try {
      const [fresh, frozen] = [await ciqual('20059'), await ciqual('20083')]
      const [samPhone, leaPhone] = [await phone(), await phone()]
      expect(await gesture(samPhone, home.actor.userId, 'public.cuisiner_remplace($1, $2, 0)',
        [keyOf(fresh), frozen], false)).toMatchObject({ status: 'ok' })
      const second = suivie(gesture(leaPhone, home.partner, `public.cuisiner_pas_trouve($1, 'later', 0)`,
        [keyOf(fresh)]))
      await attends(500)
      expect(second.fini).toBe(false)

      await samPhone.query('commit')

      expect(await second.p).toEqual({ status: 'ligne_changee' })
      expect(await savedLines(home.actor.householdId)).toEqual([])
    } finally {
      await forget(home)
    }
  })
})
