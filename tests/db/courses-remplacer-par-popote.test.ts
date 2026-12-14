/**
 * Ce que la migration 0623 doit tenir : « Remplacer » un aliment que la table des voisins ne connaît pas (spec § 4.7,
 * § 9.4 ; plan IA, tâche `remplacer`). `public.cuisiner_question_de_remplacement(ligne, version)` dit au serveur s'il
 * peut demander au modèle, et quoi ; `public.cuisiner_retient_un_remplacant(ligne, version, aliments, rapports)`
 * revérifie ce que le modèle a nommé (allergies, régime, quantité), garde le premier sûr une heure et rend la
 * proposition de « Pas trouvé ». « D'accord » (`public.cuisiner_remplace`) l'accepte comme un voisin de la table.
 * Chaque cas joue dans une transaction annulée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { addFood, addRecipe, addSession, type Ingredient } from './helpers/courses'
import { connexion } from './helpers/pg'

type Result = { status: string; [field: string]: unknown }

let sam: Actor
let neighbour: Actor
let owner: pg.Client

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

const questionAs = (person: string, line: string | null, version: number | null) =>
  as(person, 'public.cuisiner_question_de_remplacement($1, $2)', [line, version])
const question = (line: string, version = 0) => questionAs(sam.userId, line, version)
const retain = (line: string, candidates: [string, number][], version = 0) =>
  as(sam.userId, 'public.cuisiner_retient_un_remplacant($1, $2, $3, $4)',
    [line, version, candidates.map(([food]) => food), candidates.map(([, ratio]) => ratio)])
const notFound = (line: string) => as(sam.userId, `public.cuisiner_pas_trouve($1, 'replace', 0)`, [line])
const replace = (line: string, food: string) => as(sam.userId, 'public.cuisiner_remplace($1, $2, 0)', [line, food])

const keyOf = (food: string) => `food:${food}`

async function ciqual(code: string) {
  const { rows } = await owner.query(`select id from public.food where source = 'ciqual' and source_code = $1`, [code])
  return rows[0].id as string
}

async function substitutions(session: string) {
  const { rows } = await owner.query(
    `select from_food_id, to_food_id, to_amount::float as to_amount, to_unit from public.cook_substitution
      where session_id = $1`, [session])
  return rows
}

async function kept(household = sam.householdId) {
  const { rows } = await owner.query(
    'select food_id, replacement_id, ratio::float as ratio from private.remplacant_propose where household_id = $1',
    [household])
  return rows
}

async function cooking(ingredients: Ingredient[], title = 'Tarte du banc', household = sam.householdId) {
  const recipe = await addRecipe(owner, household, ingredients)
  return addSession(owner, household, 'shopping', [{ recipe, servings: 4, title }])
}

/** Ce que contient un aliment, pour les allergies du foyer. */
async function allergens(food: string, ...contains: string[]) {
  await owner.query(
    `insert into public.food_allergen (food_id, contains, unverifiable) values ($1, $2, '{}')
     on conflict (food_id) do update set contains = excluded.contains, unverifiable = '{}'`, [food, contains])
}

/** Les allergies du foyer, comme le double de test de R10 : le corps des deux fonctions change dans la transaction. */
async function allergies(...known: string[]) {
  await owner.query(`create or replace function private.allergies_du_foyer(p_household uuid)
    returns table (allergen text) language sql stable set search_path = '' as $$
      select a from unnest(array[${known.map(a => `'${a}'`).join(', ')}]::text[]) a $$`)
  await owner.query(`create or replace function private.allergies_connues(p_household uuid)
    returns boolean language sql stable set search_path = '' as $$ select true $$`)
}

async function tastes(vegetarian: boolean, moreProtein = false) {
  await owner.query(
    `insert into public.person_food_preference (person_id, vegetarian, more_protein) values ($1, $2, $3)
     on conflict (person_id) do update set vegetarian = excluded.vegetarian, more_protein = excluded.more_protein`,
    [sam.userId, vegetarian, moreProtein])
}

const rolledBack = (body: () => Promise<void>) => async () => {
  await owner.query('begin')
  try {
    await body()
  } finally {
    await owner.query('rollback')
  }
}

beforeAll(async () => {
  sam = await makeActor('sam-remplacer-0623')
  neighbour = await makeActor('voisin-remplacer-0623')
  owner = await connexion()
})

afterAll(async () => {
  const fail = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const user of [sam.userId, neighbour.userId])
    fail(`le compte ${user}`, (await admin().auth.admin.deleteUser(user)).error)
  fail('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('la question au modèle', () => {
  it('un aliment hors de la table : son nom, s’il est pesé, les recettes et les goûts du foyer',
    rolledBack(async () => {
      const cream = await addFood(owner, 'Crème fraîche du banc', 'crèmes')
      await cooking([{ food: cream, qty: 200, unit: 'g' }], 'Quiche')
      await tastes(true, true)

      expect(await question(keyOf(cream))).toEqual({ status: 'ok', question: {
        food: 'Crème fraîche du banc', weighed: true, recipes: ['Quiche'], vegetarian: true, more_protein: true } })
    }))

  it('demandé à la pièce, il n’est pas pesé ; sans goût dit, ni végétarien ni plus protéiné', rolledBack(async () => {
    const mango = await addFood(owner, 'Mangue du banc', 'fruits crus')
    await cooking([{ food: mango, qty: 2, unit: null }], 'Salade de fruits')

    expect(await question(keyOf(mango))).toMatchObject({ question: {
      weighed: false, vegetarian: false, more_protein: false } })
  }))

  it('un aliment de la table ne part jamais au modèle, même sans voisin sûr', rolledBack(async () => {
    const [smoked, fresh] = [await ciqual('28720'), await ciqual('20059')]
    await cooking([{ food: smoked, qty: 200, unit: 'g' }, { food: fresh, qty: 400, unit: 'g' }])
    await tastes(true)

    expect(await question(keyOf(smoked))).toEqual({ status: 'ok', question: null })
    expect(await question(keyOf(fresh))).toEqual({ status: 'ok', question: null })
  }))

  it('demandé en deux unités par une même recette : rien à demander', rolledBack(async () => {
    const mango = await addFood(owner, 'Mangue du banc', 'fruits crus')
    await cooking([{ food: mango, qty: 300, unit: 'g' }, { food: mango, qty: 1, unit: null }])

    expect(await question(keyOf(mango))).toEqual({ status: 'ok', question: null })
  }))

  it('une version périmée, une ligne d’un autre foyer : la ligne a changé', rolledBack(async () => {
    const cream = await addFood(owner, 'Crème fraîche du banc', 'crèmes')
    await cooking([{ food: cream, qty: 200, unit: 'g' }])

    expect(await question(keyOf(cream), 3)).toEqual({ status: 'ligne_changee' })
    expect(await questionAs(neighbour.userId, keyOf(cream), 0)).toEqual({ status: 'ligne_changee' })
  }))

  it('un paramètre nul ou une version négative : paramètre invalide ; sans foyer : aucun foyer',
    rolledBack(async () => {
      expect(await questionAs(sam.userId, null, 0)).toEqual({ status: 'parametre_invalide' })
      expect(await questionAs(sam.userId, 'label:piles', null)).toEqual({ status: 'parametre_invalide' })
      expect(await questionAs(sam.userId, 'label:piles', -1)).toEqual({ status: 'parametre_invalide' })
      const orphan = (await makeOrphan()).userId
      try {
        expect(await questionAs(orphan, 'label:piles', 0)).toEqual({ status: 'aucun_foyer' })
        expect(await as(orphan, 'public.cuisiner_retient_un_remplacant($1, 0, $2, $3)',
          ['label:piles', [], []])).toEqual({ status: 'aucun_foyer' })
      } finally {
        await admin().auth.admin.deleteUser(orphan)
      }
    }))
})

describe('ce que le serveur retient', () => {
  it('un remplaçant sûr : proposé au rapport dit, gardé, puis accepté par « D’accord »', rolledBack(async () => {
    const [cream, yoghurt] = [await addFood(owner, 'Crème fraîche du banc', 'crèmes'),
      await addFood(owner, 'Yaourt grec du banc', 'yaourts')]
    const session = await cooking([{ food: cream, qty: 200, unit: 'g' }])

    expect(await retain(keyOf(cream), [[yoghurt, 1.5]])).toMatchObject({ status: 'ok', proposal: {
      food_id: yoghurt, name: 'Yaourt grec du banc', quantities: [{ amount: 300, unit: 'g' }] } })
    expect(await kept()).toEqual([{ food_id: cream, replacement_id: yoghurt, ratio: 1.5 }])
    expect((await notFound(keyOf(cream))).proposal).toMatchObject({ food_id: yoghurt })
    expect(await replace(keyOf(cream), yoghurt)).toMatchObject({ status: 'ok', line_key: keyOf(yoghurt) })
    expect(await substitutions(session)).toEqual([
      { from_food_id: cream, to_food_id: yoghurt, to_amount: 300, to_unit: 'g' }])
  }))

  it('allergies connues : un nom qui contient un allergène est passé, le suivant sûr est gardé',
    rolledBack(async () => {
      const [cream, butter, oil] = [await addFood(owner, 'Crème fraîche du banc', 'crèmes'),
        await addFood(owner, 'Beurre du banc', 'beurres'), await addFood(owner, 'Huile du banc', 'huiles')]
      await cooking([{ food: cream, qty: 200, unit: 'g' }])
      await allergies('milk')
      await allergens(butter, 'milk')
      await allergens(oil)

      expect(await retain(keyOf(cream), [[butter, 1], [oil, 0.5]])).toMatchObject({
        proposal: { food_id: oil, quantities: [{ amount: 100, unit: 'g' }] }, allergies_known: true })
      expect(await kept()).toEqual([{ food_id: cream, replacement_id: oil, ratio: 0.5 }])
      expect(await replace(keyOf(cream), butter)).toEqual({ status: 'remplacant_refuse' })
    }))

  it('allergies connues : un aliment dont on ne sait pas ce qu’il contient n’est pas gardé', rolledBack(async () => {
    const [cream, unknown] = [await addFood(owner, 'Crème fraîche du banc', 'crèmes'),
      await addFood(owner, 'Fromage blanc du banc', 'fromages blancs')]
    await cooking([{ food: cream, qty: 200, unit: 'g' }])
    await allergies('peanut')

    expect(await retain(keyOf(cream), [[unknown, 1]])).toMatchObject({ proposal: null, allergies_known: true })
    expect(await kept()).toEqual([])
  }))

  it('un foyer végétarien : ni viande ni poisson, même nommés par le modèle', rolledBack(async () => {
    const [stock, ham] = [await addFood(owner, 'Bouillon de légumes du banc', 'bouillons'),
      await addFood(owner, 'Jambon du banc', 'charcuteries et assimilés')]
    const session = await cooking([{ food: stock, qty: 50, unit: 'cl' }], 'Soupe')
    await tastes(true)

    expect((await retain(keyOf(stock), [[ham, 1]])).proposal).toBeNull()
    expect(await replace(keyOf(stock), ham)).toEqual({ status: 'remplacant_refuse' })
    expect(await substitutions(session)).toEqual([])
  }))

  it('« plus protéiné » ne refuse rien', rolledBack(async () => {
    const [cream, ham] = [await addFood(owner, 'Crème fraîche du banc', 'crèmes'),
      await addFood(owner, 'Jambon du banc', 'charcuteries et assimilés')]
    await cooking([{ food: cream, qty: 200, unit: 'g' }])
    await tastes(false, true)

    expect((await retain(keyOf(cream), [[ham, 1]])).proposal).toMatchObject({ food_id: ham })
  }))

  it('une autre quantité ne se lit qu’en grammes : à la pièce, seul le même nombre est gardé', rolledBack(async () => {
    const [mango, peach] = [await addFood(owner, 'Mangue du banc', 'fruits crus'),
      await addFood(owner, 'Pêche du banc', 'fruits crus')]
    await cooking([{ food: mango, qty: 2, unit: null }], 'Salade de fruits')

    expect((await retain(keyOf(mango), [[peach, 2]])).proposal).toBeNull()
    expect(await kept()).toEqual([])
    expect((await retain(keyOf(mango), [[peach, 1]])).proposal)
      .toMatchObject({ food_id: peach, quantities: [{ amount: 2, unit: 'piece' }] })
  }))

  it('pour un aliment de la table, seule la table décide', rolledBack(async () => {
    const [fresh, leek] = [await ciqual('20059'), await ciqual('20039')]
    await cooking([{ food: fresh, qty: 800, unit: 'g' }])

    expect((await retain(keyOf(fresh), [[leek, 1]])).proposal).toMatchObject({ food_id: await ciqual('20083') })
    expect(await kept()).toEqual([])
    expect(await replace(keyOf(fresh), leek)).toEqual({ status: 'remplacant_refuse' })
  }))

  it('l’aliment lui-même n’est pas un remplaçant', rolledBack(async () => {
    const cream = await addFood(owner, 'Crème fraîche du banc', 'crèmes')
    await cooking([{ food: cream, qty: 200, unit: 'g' }])

    expect((await retain(keyOf(cream), [[cream, 1]])).proposal).toBeNull()
    expect(await kept()).toEqual([])
  }))

  it('au bout d’une heure, la proposition n’est plus un remplaçant', rolledBack(async () => {
    const [cream, yoghurt] = [await addFood(owner, 'Crème fraîche du banc', 'crèmes'),
      await addFood(owner, 'Yaourt grec du banc', 'yaourts')]
    await cooking([{ food: cream, qty: 200, unit: 'g' }])
    await retain(keyOf(cream), [[yoghurt, 1]])
    await owner.query(`update private.remplacant_propose set proposed_at = proposed_at - interval '61 minutes'`)

    expect((await notFound(keyOf(cream))).proposal).toBeNull()
    expect(await replace(keyOf(cream), yoghurt)).toEqual({ status: 'remplacant_refuse' })
  }))

  it('une proposition est celle du foyer : l’autre foyer ne la voit pas', rolledBack(async () => {
    const [cream, yoghurt] = [await addFood(owner, 'Crème fraîche du banc', 'crèmes'),
      await addFood(owner, 'Yaourt grec du banc', 'yaourts')]
    await cooking([{ food: cream, qty: 200, unit: 'g' }])
    await cooking([{ food: cream, qty: 200, unit: 'g' }], 'Tarte voisine', neighbour.householdId)
    await retain(keyOf(cream), [[yoghurt, 1]])

    expect(await as(neighbour.userId, `public.cuisiner_pas_trouve($1, 'replace', 0)`, [keyOf(cream)]))
      .toMatchObject({ proposal: null })
  }))

  it('une version périmée : la ligne a changé, rien n’est gardé', rolledBack(async () => {
    const [cream, yoghurt] = [await addFood(owner, 'Crème fraîche du banc', 'crèmes'),
      await addFood(owner, 'Yaourt grec du banc', 'yaourts')]
    await cooking([{ food: cream, qty: 200, unit: 'g' }])

    expect(await retain(keyOf(cream), [[yoghurt, 1]], 2)).toEqual({ status: 'ligne_changee' })
    expect(await kept()).toEqual([])
  }))

  it.each([[[0.2]], [[4.5]], [[1, 1]], [[]]])('un rapport hors de 0,25 à 4, des listes inégales ou vides : '
    + 'paramètre invalide (%j)', ratios => rolledBack(async () => {
    const [cream, yoghurt] = [await addFood(owner, 'Crème fraîche du banc', 'crèmes'),
      await addFood(owner, 'Yaourt grec du banc', 'yaourts')]
    await cooking([{ food: cream, qty: 200, unit: 'g' }])

    expect(await as(sam.userId, 'public.cuisiner_retient_un_remplacant($1, 0, $2, $3)',
      [keyOf(cream), ratios.length === 0 ? [] : [yoghurt], ratios])).toEqual({ status: 'parametre_invalide' })
  })())

  it('la table des propositions n’est lisible par aucun rôle du client', rolledBack(async () => {
    await owner.query('set local role authenticated')
    await expect(owner.query('select 1 from private.remplacant_propose')).rejects.toThrow(/permission denied/)
  }))
})
