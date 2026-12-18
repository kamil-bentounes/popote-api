/**
 * Ce que la migration 0331 doit tenir : `cuisiner_recettes`, la liste des recettes par dix (spec § 7.1), sous la RLS
 * de l'appelant ; 0944 n'y montre du catalogue que les recettes planifiables. Le catalogue partagé est grand et bouge
 * sous les autres bancs : chaque cas isole ses recettes par un mot de recherche qui n'appartient qu'à lui, ou par le
 * filtre `mine` d'un foyer neuf.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

type Row = {
  id: string; title: string; active_time_min: number | null; kcal: number | null; protein_g: number | null
  freezable: boolean | null; missing_count: number | null; origin: string; own: boolean
  sort_key: Record<string, unknown>; has_more: boolean
}
type Ingredient = { food?: string | null; text?: string; qty?: number; unit?: string; grams?: number; state?: string }
type Recipe = {
  title: string; owner?: string | null; time?: number | null; freezable?: boolean | null; visibility?: string
  plannable?: boolean
  nutrition?: { kcal: number; protein: number; margin?: number }; ingredients?: Ingredient[]
}

let cook: Actor
let partner: Actor
let neighbour: Actor
let owner: pg.Client
const recipes: string[] = []
const foods: string[] = []
let food: { cream: string; leek: string; salt: string; egg: string; flour: string }

const token = () => `zq${Math.random().toString(36).slice(2, 10).replace(/\d/g, 'x')}`

async function addRecipe(spec: Recipe) {
  const { rows } = await owner.query(
    `insert into public.recipe (title, origin, owner_household_id, yield_servings, for_you_min, freezable,
                                visibility, source_url, plannable)
     values ($1, $2, $3, 4, $4, $5, $6, $7, $8) returning id`,
    [spec.title, spec.owner ? 'manuelle' : 'importee', spec.owner ?? null, spec.time ?? null, spec.freezable ?? null,
      spec.visibility ?? 'privee', spec.owner ? null : `https://exemple.test/${token()}`, spec.plannable ?? true])
  const id = rows[0].id as string
  recipes.push(id)
  for (const [ordinal, line] of (spec.ingredients ?? []).entries())
    await owner.query(
      `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference, state)
       values ($1, $2, $3, $4, $5, $6, $7, $8)`,
      [id, ordinal, line.text ?? 'un ingrédient', line.food ?? null, line.qty ?? null, line.unit ?? null,
        line.grams ?? null, line.state ?? null])
  if (spec.nutrition)
    await owner.query(
      `insert into public.recipe_nutrition (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, protein_g_margin,
                                            coverage)
       values ($1, 300, $2, $3, 0, 0, 0, $4, 1)`,
      [id, spec.nutrition.kcal, spec.nutrition.protein, spec.nutrition.margin ?? 0])
  return id
}

async function addFood(name: string, subgroup: string | null = null) {
  const { rows } = await owner.query(
    `insert into public.food (source, source_code, name, ciqual_subgroup) values ('ciqual', $1, $2, $3) returning id`,
    [`banc-0331-${token()}`, name, subgroup])
  foods.push(rows[0].id)
  return rows[0].id as string
}

async function stock(actor: Actor, foodId: string, quantity: number | null, unit: string | null) {
  await owner.query(
    `insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
     values ($1, 'banc 0331', $2, $3, $4, 'frigo')`, [actor.householdId, foodId, quantity, unit])
}

async function prefer(actor: Actor, recipe: string, kind: 'like' | 'never') {
  await owner.query(
    `insert into public.recipe_preference (household_id, recipe_id, kind, set_by) values ($1, $2, $3, $4)`,
    [actor.householdId, recipe, kind, actor.userId])
}

/** Une session du foyer menée jusqu'à `state`, avec ces recettes ; `dropped` : retirées du menu en route. */
async function cookedIn(actor: Actor, state: 'stored' | 'cooking', kept: string[], dropped: string[] = []) {
  const { rows } = await owner.query(
    `insert into public.cook_session (id, household_id, target_servings, created_on)
     values (gen_random_uuid(), $1, 4, current_date) returning id`, [actor.householdId])
  const session = rows[0].id
  for (const [position, recipe] of [...kept, ...dropped].entries())
    await owner.query(
      `insert into public.cook_session_recipe (session_id, recipe_id, servings, position, dropped_at)
       values ($1, $2, 4, $3, case when $4 then now() end)`, [session, recipe, position, dropped.includes(recipe)])
  const path = state === 'stored' ? ['ready', 'cooking', 'to_store', 'stored'] : ['ready', 'cooking']
  for (const next of path)
    await owner.query('update public.cook_session set state = $1 where id = $2', [next, session])
}

async function portion(actor: Actor, recipe: string, source: 'session' | 'manuel') {
  await owner.query(
    `insert into public.portion (household_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,
                                 expires_at, source)
     values ($1, $2, 'banc 0331', 300, 400, 20, 1, 1, 1, now() + interval '3 days', $3)`,
    [actor.householdId, recipe, source])
}

async function list(actor: Actor, options: { query?: string; filters?: string[]; after?: unknown; limit?: number }) {
  const { data, error } = await actor.client.rpc('cuisiner_recettes', {
    p_query: options.query ?? null, p_filters: options.filters ?? [], p_after: options.after ?? null,
    p_limit: options.limit ?? 10,
  })
  expect(error).toBeNull()
  return data as Row[]
}

async function failure(actor: Actor, parameters: Record<string, unknown>) {
  const { error } = await actor.client.rpc('cuisiner_recettes', {
    p_query: null, p_filters: [], p_after: null, p_limit: 10, ...parameters,
  })
  return error?.code
}

const titles = (rows: Row[]) => rows.map(row => row.title)

/** Toutes les pages d'une lecture, de `limit` en `limit`. */
async function allPages(actor: Actor, options: { query?: string; filters?: string[] }, limit: number) {
  const seen: Row[] = []
  let after: unknown = null
  for (;;) {
    const page = await list(actor, { ...options, after, limit })
    seen.push(...page)
    if (!page.at(-1)?.has_more) return seen
    after = page.at(-1)!.sort_key
  }
}

beforeAll(async () => {
  cook = await makeActor('cook-liste-0331')
  partner = await makeActor('partner-liste-0331')
  neighbour = await makeActor('voisin-liste-0331')
  const { error } = await admin().from('user_profile')
    .update({ household_id: cook.householdId }).eq('id', partner.userId)
  expect(error, 'le conjoint doit rejoindre le foyer').toBeNull()
  owner = await connexion()
  food = {
    cream: await addFood('Crème de banc'), leek: await addFood('Poireau de banc'),
    salt: await addFood('Sel de banc', 'sels'), egg: await addFood('Œuf de banc'),
    flour: await addFood('Farine de banc'),
  }
})

afterAll(async () => {
  await owner.query('delete from public.recipe where id = any($1)', [recipes])
  await owner.query('delete from public.food where id = any($1)', [foods])
  const check = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  for (const actor of [cook, partner, neighbour])
    check(`le compte ${actor.email}`, (await admin().auth.admin.deleteUser(actor.userId)).error)
  check('les foyers', (await admin().from('household').delete()
    .in('id', [cook.householdId, partner.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('ce que le foyer voit', () => {
  it("le catalogue et les recettes du foyer, jamais celles d'un autre foyer, même publiques", async () => {
    const word = token()
    const catalogue = await addRecipe({ title: `Catalogue ${word}` })
    const ours = await addRecipe({ title: `Nôtre ${word}`, owner: cook.householdId })
    await addRecipe({ title: `Voisine ${word}`, owner: neighbour.householdId, visibility: 'publique' })

    const rows = await list(partner, { query: word })
    expect(new Set(rows.map(row => row.id))).toEqual(new Set([catalogue, ours]))
    expect(rows.find(row => row.id === ours)).toMatchObject({ own: true, origin: 'manuelle' })
    expect(rows.find(row => row.id === catalogue)).toMatchObject({ own: false, origin: 'importee' })
  })

  it('une recette du catalogue que l’ingestion ne sait pas planifier ne paraît pas ; celle du foyer, si', async () => {
    const word = token()
    await addRecipe({ title: `Brochettes ${word}`, plannable: false })
    const ours = await addRecipe({ title: `Nôtre ${word}`, owner: cook.householdId, plannable: false })

    expect((await list(cook, { query: word })).map(row => row.id)).toEqual([ours])
    expect(await list(neighbour, { query: word })).toEqual([])
  })

  it('une recette du catalogue remplacée par la copie du foyer ne paraît que par sa copie', async () => {
    const word = token()
    const catalogue = await addRecipe({ title: `Remplacée ${word}` })
    const copy = await addRecipe({ title: `Remplacée ${word}`, owner: cook.householdId })
    await owner.query(
      `insert into public.household_recipe_override (household_id, catalogue_recipe_id, recipe_id) values ($1, $2, $3)`,
      [cook.householdId, catalogue, copy])

    expect((await list(cook, { query: word })).map(row => row.id)).toEqual([copy])
    expect((await list(neighbour, { query: word })).map(row => row.id)).toEqual([catalogue])
  })

  it('« Plus jamais » sort de la liste, sauf par « Mes recettes », celle du catalogue comprise', async () => {
    const word = token()
    const refusedCatalogue = await addRecipe({ title: `Refusée ${word}` })
    const refusedOurs = await addRecipe({ title: `Refusée aussi ${word}`, owner: cook.householdId })
    await prefer(cook, refusedCatalogue, 'never')
    await prefer(cook, refusedOurs, 'never')

    expect(await list(cook, { query: word })).toEqual([])
    const mine = (await list(cook, { query: word, filters: ['mine'] })).map(row => row.id)
    expect(mine.sort()).toEqual([refusedCatalogue, refusedOurs].sort())
    expect(await list(neighbour, { query: word })).toHaveLength(1)
  })

  it('les valeurs par part viennent de la nutrition ; sans elle, nulles', async () => {
    const word = token()
    await addRecipe({ title: `Valeurs ${word}`, time: 15, freezable: true, nutrition: { kcal: 480, protein: 36 } })
    await addRecipe({ title: `Sans valeurs ${word}` })
    const rows = await list(cook, { query: word })
    expect(rows.find(row => row.title === `Valeurs ${word}`))
      .toMatchObject({ active_time_min: 15, kcal: 480, protein_g: 36, freezable: true, missing_count: null })
    expect(rows.find(row => row.title === `Sans valeurs ${word}`)).toMatchObject({ kcal: null, protein_g: null })
  })
})

describe('la recherche', () => {
  it('chaque mot dans le titre ou dans un ingrédient, accents ignorés', async () => {
    const word = token()
    const title = await addRecipe({ title: `Crème brûlée ${word}` })
    const ingredient = await addRecipe({
      title: `Dessert ${word}`, ingredients: [{ text: '50 cl de CRÈME fraîche', food: food.cream }],
    })
    await addRecipe({ title: `Poêlée ${word}`, ingredients: [{ text: '2 poireaux', food: food.leek }] })

    expect(new Set((await list(cook, { query: `creme ${word.toUpperCase()}` })).map(row => row.id)))
      .toEqual(new Set([title, ingredient]))
    expect((await list(cook, { query: `brulee  ${word}` })).map(row => row.id)).toEqual([title])
    expect(await list(cook, { query: `creme poireau ${word}` })).toEqual([])
  })

  it('« œ » et « oe », « æ » et « ae » se valent : le catalogue écrit les deux', async () => {
    const word = token()
    const ligature = await addRecipe({ title: `Bœuf mode ${word}` })
    const twoLetters = await addRecipe({ title: `Boeuf bourguignon ${word}` })
    const ingredient = await addRecipe({ title: `Gratin ${word}`, ingredients: [{ text: '2 ŒUFS', food: food.egg }] })
    const ae = await addRecipe({ title: `Tarte ex æquo ${word}` })

    const found = async (query: string) => new Set((await list(cook, { query })).map(row => row.id))
    expect(await found(`boeuf ${word}`)).toEqual(new Set([ligature, twoLetters]))
    expect(await found(`Bœuf ${word}`)).toEqual(new Set([ligature, twoLetters]))
    expect(await found(`oeufs ${word}`)).toEqual(new Set([ingredient]))
    expect(await found(`Œufs ${word}`)).toEqual(new Set([ingredient]))
    expect(await found(`aequo ${word}`)).toEqual(new Set([ae]))
    expect(await found(`Æquo ${word}`)).toEqual(new Set([ae]))
    expect((await list(cook, { query: `boeuf ${word}` }))[0].sort_key).toMatchObject({ relevance: 2 })
  })

  it('un mot se cherche en début de mot : « oeuf » ne trouve pas « boeuf », « choco » trouve « chocolat »',
    async () => {
      const word = token()
      const beef = await addRecipe({ title: `Boeuf bourguignon ${word}` })
      const noodles = await addRecipe({ title: `Nouilles sautées aux œufs ${word}` })
      const pancakes = await addRecipe({
        title: `Crêpes ${word}`, ingredients: [{ text: '3 oeufs', food: food.egg }],
      })
      const mousse = await addRecipe({ title: `Mousse au chocolat ${word}` })

      for (const query of ['oeufs', 'oeuf', 'Œuf', 'Oeufs']) {
        const rows = await list(cook, { query: `${query} ${word}` })
        expect(rows.map(row => row.id), query).toEqual([noodles, pancakes])
        expect(rows.map(row => row.sort_key.relevance), query).toEqual([2, 1])
      }
      expect((await list(cook, { query: `choco ${word}` })).map(row => row.id)).toEqual([mousse])
      expect((await list(cook, { query: `uf ${word}` })).map(row => row.id)).toEqual([])
      expect((await list(cook, { query: `bourguignon ${word}` })).map(row => row.id)).toEqual([beef])
    })

  it('« st » se lit « saint » et « ste » « sainte », et l’inverse en mot entier ; « st » reste un début de mot',
    async () => {
      const word = token()
      const scallops = await addRecipe({ title: `Noix de Saint-Jacques ${word}` })
      const soup = await addRecipe({ title: `Velouté de st-jacques ${word}` })
      const tart = await addRecipe({ title: `Tarte au sainte-maure ${word}` })
      const steak = await addRecipe({ title: `Steak frites ${word}` })
      const found = async (query: string) =>
        new Set((await list(cook, { query: `${query} ${word}` })).map(row => row.id))

      expect(await found('st jacques')).toEqual(new Set([scallops, soup]))
      expect(await found('St. Jacques')).toEqual(new Set([scallops, soup]))
      expect(await found('saint jacques')).toEqual(new Set([scallops, soup]))
      expect(await found('ste maure')).toEqual(new Set([tart]))
      expect(await found('sainte maure')).toEqual(new Set([tart]))
      expect(await found('st')).toEqual(new Set([scallops, soup, tart, steak]))
      expect((await list(cook, { query: `st jacques ${word}` }))[0].sort_key).toMatchObject({ relevance: 3 })
    })

  it('chaque partie d’un mot composé lit « st » comme « saint », et l’inverse', async () => {
    const word = token()
    const scallops = await addRecipe({ title: `Noix de Saint-Jacques ${word}` })
    const soup = await addRecipe({ title: `Velouté de st-jacques ${word}` })
    const tart = await addRecipe({ title: `Tarte au sainte-maure ${word}` })
    await addRecipe({ title: `Steak-frites ${word}` })
    const found = async (query: string) =>
      new Set((await list(cook, { query: `${query} ${word}` })).map(row => row.id))

    expect(await found('st-jacques')).toEqual(new Set([scallops, soup]))
    expect(await found('St.-Jacques')).toEqual(new Set([scallops, soup]))
    expect(await found('saint-jacques')).toEqual(new Set([scallops, soup]))
    expect(await found('ste-maure')).toEqual(new Set([tart]))
    expect(await found('saint-frites')).toEqual(new Set())
  })

  // Vérification finale (verif-banc, tour 4, T4-4) : « pommes-de-terre » ne trouvait que le titre au trait d'union,
  // « pommes de terre » les deux.
  it('un mot composé trouve aussi le titre qui l’écrit en mots séparés', async () => {
    const word = token()
    const joined = await addRecipe({ title: `Purée de pommes-de-terre ${word}` })
    const spaced = await addRecipe({ title: `Gratin de pommes de terre ${word}` })
    const scallops = await addRecipe({ title: `Coquilles St Jacques ${word}` })
    await addRecipe({ title: `Pommes au four ${word}` })
    const found = async (query: string) =>
      new Set((await list(cook, { query: `${query} ${word}` })).map(row => row.id))

    expect(await found('pommes-de-terre')).toEqual(new Set([joined, spaced]))
    expect(await found('pommes de terre')).toEqual(new Set([joined, spaced]))
    expect(await found('saint-jacques')).toEqual(new Set([scallops]))
  })

  it('un mot qui n’est pas une lettre (un emoji) se cherche aussi, sans début de mot', async () => {
    const word = token()
    const gratin = await addRecipe({ title: `Gratin dauphinois 🥔 ${word}` })
    await addRecipe({ title: `Pot-au-feu 🥕 ${word}` })
    const found = async (query: string) =>
      new Set((await list(cook, { query: `${query} ${word}` })).map(row => row.id))

    expect(await found('gratin 🥔')).toEqual(new Set([gratin]))
    expect(await found('🥔')).toEqual(new Set([gratin]))
    expect(await found('gratin 🥕')).toEqual(new Set())
  })

  it('suit chaque ingrédient ajouté, réécrit ou retiré ; ce qu’elle lit, un foyer ne l’écrit pas', async () => {
    const word = token()
    const id = await addRecipe({ title: `Potée ${word}`, ingredients: [{ text: '2 poireaux', food: food.leek }] })
    const found = async (query: string) => (await list(cook, { query: `${query} ${word}` })).map(row => row.id)

    await owner.query(
      `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text) values ($1, 1, '3 navets')`, [id])
    expect(await found('poireau navet')).toEqual([id])

    await owner.query(`update public.recipe_ingredient set raw_text = '1 chou' where recipe_id = $1 and ordinal = 0`,
      [id])
    expect(await found('poireau')).toEqual([])
    expect(await found('chou navet')).toEqual([id])

    await owner.query('delete from public.recipe_ingredient where recipe_id = $1 and ordinal = 1', [id])
    expect(await found('navet')).toEqual([])

    // une recette du catalogue : sinon un foyer la ferait trouver par un mot qu'elle ne contient pas, chez tous
    const { data, error } = await cook.client.from('recipe').update({ comparable_ingredients: 'licorne' })
      .eq('id', id).select('id')
    expect(error).toBeNull()
    expect(data, 'la mise à jour passe : seule la colonne ne la suit pas').toHaveLength(1)
    expect(await found('licorne')).toEqual([])
    expect(await found('chou')).toEqual([id])
  })

  it('deux lignes écrites ensemble dans une recette : la seconde attend la première, la recherche voit les deux',
    async () => {
      const word = token()
      const id = await addRecipe({ title: `Pot-au-feu ${word}` })
      const first = await connexion()
      const second = await connexion()
      const line = (client: pg.Client, ordinal: number, text: string) => client.query(
        'insert into public.recipe_ingredient (recipe_id, ordinal, raw_text) values ($1, $2, $3)',
        [id, ordinal, text])
      try {
        await first.query('begin')
        await line(first, 0, '2 carottes')
        const pid = (await second.query('select pg_backend_pid() as pid')).rows[0].pid
        const waiting = line(second, 1, '3 navets')
        await expect.poll(async () => (await owner.query(
          'select wait_event_type from pg_stat_activity where pid = $1', [pid])).rows[0].wait_event_type,
        { message: 'la seconde attend la ligne de la recette' }).toBe('Lock')
        await first.query('commit')
        await waiting
      } finally {
        await first.end()
        await second.end()
      }
      expect((await list(cook, { query: `carotte navet ${word}` })).map(row => row.id)).toEqual([id])
    })

  it('la pertinence : le nombre de mots trouvés dans le titre, puis le titre, puis l’identifiant', async () => {
    const word = token()
    const inTitle = [
      await addRecipe({ title: `Zèbre gratin ${word}` }), await addRecipe({ title: `Zèbre gratin ${word}` }),
    ]
    const inIngredient = await addRecipe({
      title: `Albatros ${word}`, ingredients: [{ text: 'un gratin tout prêt', food: food.egg }],
    })
    const rows = await list(cook, { query: `gratin ${word}` })
    expect(rows.map(row => row.id)).toEqual([...inTitle.sort(), inIngredient])
    expect(rows[0].sort_key).toEqual({ relevance: 2, title: `Zèbre gratin ${word}`, id: rows[0].id })
  })
})

describe('le temps « pour toi »', () => {
  it('les étapes « tes gestes » et « à surveiller », chacune arrondie à la minute, comme la fiche ; suit chaque écriture',
    async () => {
      const word = token()
      const id = await addRecipe({ title: `Mijoté ${word}` })
      const forYou = async () => (await list(cook, { query: word }))[0].active_time_min
      const step = (ordinal: number, loadType: string | null, minutes: number, gestures: number | null = null) =>
        owner.query(
          `insert into public.recipe_step (recipe_id, ordinal, text, duration_min, duration_source, load_type, gesture_min)
           values ($1, $2, 'une étape', $3, 'declaree', $4, $5)`, [id, ordinal, minutes, loadType, gestures])

      await step(1, 'actif', 4.5, 6)
      await step(2, 'bloquant', 0.2)
      await step(3, 'passif', 30, 3)
      expect(Number(await forYou()), 'les gestes mesurés ne comptent pas ; 0,2 min compte une minute').toBe(6)

      await owner.query('update public.recipe_step set load_type = null where recipe_id = $1 and ordinal = 2', [id])
      expect(await forYou(), "une étape de nature inconnue : on ne sait pas").toBeNull()

      await owner.query(`update public.recipe_step set load_type = 'passif' where recipe_id = $1 and ordinal = 2`, [id])
      await owner.query('delete from public.recipe_step where recipe_id = $1 and ordinal = 1', [id])
      expect(await forYou(), "tout cuit seul : « 0 min pour toi » ne se croit pas").toBeNull()
    })
})

describe('les filtres', () => {
  it('« Rapide » : 20 min pour toi au plus ; un temps inconnu ne passe pas', async () => {
    const word = token()
    await addRecipe({ title: `Vingt ${word}`, time: 20 })
    await addRecipe({ title: `Vingt et une ${word}`, time: 21 })
    await addRecipe({ title: `Inconnue ${word}`, time: null })
    expect(titles(await list(cook, { query: word, filters: ['quick'] }))).toEqual([`Vingt ${word}`])
  })

  it('« Protéiné » : au moins 30 g par part, sur la borne basse', async () => {
    const word = token()
    await addRecipe({ title: `Juste ${word}`, nutrition: { kcal: 500, protein: 33, margin: 3 } })
    await addRecipe({ title: `Presque ${word}`, nutrition: { kcal: 500, protein: 32, margin: 3 } })
    await addRecipe({ title: `Inconnue ${word}` })
    expect(titles(await list(cook, { query: word, filters: ['protein'] }))).toEqual([`Juste ${word}`])
  })

  it('« Se congèle » : oui seulement, jamais « on ne sait pas »', async () => {
    const word = token()
    await addRecipe({ title: `Oui ${word}`, freezable: true })
    await addRecipe({ title: `Non ${word}`, freezable: false })
    await addRecipe({ title: `Peut-être ${word}`, freezable: null })
    expect(titles(await list(cook, { query: word, filters: ['freezable'] }))).toEqual([`Oui ${word}`])
  })

  it('« On aime » : les recettes aimées du foyer', async () => {
    const word = token()
    const liked = await addRecipe({ title: `Aimée ${word}` })
    await addRecipe({ title: `Neutre ${word}` })
    await prefer(cook, liked, 'like')
    expect(titles(await list(partner, { query: word, filters: ['liked'] }))).toEqual([`Aimée ${word}`])
    expect(await list(neighbour, { query: word, filters: ['liked'] })).toEqual([])
  })

  it('« Jamais essayée » : aucune session rangée du foyer ni barquette de session ne la nomme', async () => {
    const word = token()
    const stored = await addRecipe({ title: `Rangée ${word}` })
    const dropped = await addRecipe({ title: `Retirée du menu ${word}` })
    const stillCooking = await addRecipe({ title: `En cuisine ${word}` })
    const neighbourCooked = await addRecipe({ title: `Cuisinée chez le voisin ${word}` })
    const oldApp = await addRecipe({ title: `Barquette ${word}` })
    const manual = await addRecipe({ title: `Barquette à la main ${word}` })
    await cookedIn(cook, 'stored', [stored], [dropped])
    await cookedIn(cook, 'cooking', [stillCooking])
    await owner.query(`update public.cook_session set state = 'stopped' where household_id = $1 and state = 'cooking'`,
      [cook.householdId])
    await cookedIn(neighbour, 'stored', [neighbourCooked])
    await portion(cook, oldApp, 'session')
    await portion(cook, manual, 'manuel')

    expect(new Set(titles(await list(cook, { query: word, filters: ['never_cooked'] })))).toEqual(new Set([
      `Retirée du menu ${word}`, `En cuisine ${word}`, `Cuisinée chez le voisin ${word}`,
      `Barquette à la main ${word}`,
    ]))
  })

  it('« Mes recettes » : celles du foyer seulement', async () => {
    const word = token()
    await addRecipe({ title: `Catalogue ${word}` })
    await addRecipe({ title: `Nôtre ${word}`, owner: cook.householdId })
    expect(titles(await list(cook, { query: word, filters: ['mine'] }))).toEqual([`Nôtre ${word}`])
  })

  it('les filtres se cumulent', async () => {
    const word = token()
    await addRecipe({ title: `Les deux ${word}`, time: 10, freezable: true })
    await addRecipe({ title: `Rapide seulement ${word}`, time: 10, freezable: false })
    await addRecipe({ title: `Congelable seulement ${word}`, time: 40, freezable: true })
    expect(titles(await list(cook, { query: word, filters: ['quick', 'freezable'] }))).toEqual([`Les deux ${word}`])
  })
})

describe('« Avec mon frigo »', () => {
  let fridge: Actor

  beforeAll(async () => {
    fridge = await makeActor('frigo-liste-0331')
    await stock(fridge, food.cream, 200, 'g')
    await stock(fridge, food.flour, 300, 'g')
    await stock(fridge, food.flour, 250, 'g')
    await stock(fridge, food.egg, 6, 'u')
  })

  afterAll(async () => {
    await admin().auth.admin.deleteUser(fridge.userId)
    await admin().from('household').delete().eq('id', fridge.householdId)
  })

  it('compte les ingrédients manquants et garde les recettes où il en manque au plus 2', async () => {
    const word = token()
    await addRecipe({ title: `Tout est là ${word}`, ingredients: [
      { food: food.cream, qty: 150, unit: 'g' }, { food: food.flour, qty: 0.5, unit: 'kg' },
      { food: food.egg, qty: 12 },
    ] })
    await addRecipe({ title: `Deux manquent ${word}`, ingredients: [
      { food: food.cream, qty: 250, unit: 'g' }, { food: food.leek, qty: 2 }, { food: food.egg, qty: 2 },
    ] })
    await addRecipe({ title: `Trois manquent ${word}`, ingredients: [
      { food: food.cream, qty: 201, unit: 'g' }, { food: food.leek }, { food: food.flour, qty: 600, unit: 'g' },
    ] })

    const rows = await list(fridge, { query: word, filters: ['with_fridge'] })
    expect(Object.fromEntries(rows.map(row => [row.title, row.missing_count])))
      .toEqual({ [`Tout est là ${word}`]: 0, [`Deux manquent ${word}`]: 2 })
  })

  it("un assaisonnement et une ligne non reconnue ne comptent pas ; sans ligne comptée, rien n'est promis",
  async () => {
    const word = token()
    await addRecipe({ title: `Assaisonnée ${word}`, ingredients: [
      { food: food.cream, qty: 100, unit: 'g' }, { food: food.salt }, { food: food.leek, unit: 'pincée' },
      { food: food.leek, state: 'seasoning' }, { text: 'une herbe inconnue' },
    ] })
    await addRecipe({ title: `Sel pesé ${word}`, ingredients: [
      { food: food.cream, qty: 100, unit: 'g' }, { food: food.salt, qty: 10, unit: 'g', grams: 10 },
      { food: food.leek }, { food: food.leek, state: 'to_confirm', qty: 1 },
    ] })
    await addRecipe({ title: `Rien de compté ${word}`, ingredients: [{ food: food.salt }, { text: 'du mystère' }] })

    const rows = await list(fridge, { query: word, filters: ['with_fridge'] })
    expect(Object.fromEntries(rows.map(row => [row.title, row.missing_count]))).toEqual({ [`Assaisonnée ${word}`]: 0 })
  })

  it('sans le filtre, le nombre de manquants reste nul', async () => {
    const word = token()
    await addRecipe({ title: `Sans filtre ${word}`, ingredients: [{ food: food.leek }] })
    expect((await list(fridge, { query: word }))[0].missing_count).toBeNull()
  })
})

describe("l'ordre et le curseur", () => {
  let shelf: Actor

  beforeAll(async () => {
    shelf = await makeActor('etagere-liste-0331')
  })

  afterAll(async () => {
    await admin().auth.admin.deleteUser(shelf.userId)
    await admin().from('household').delete().eq('id', shelf.householdId)
  })

  it('sans recherche : aimées, puis jamais essayées, puis le reste ; puis le temps, le titre, l’identifiant',
  async () => {
    const mine = (title: string, time: number | null) => addRecipe({ title, time, owner: shelf.householdId })
    const cooked = [await mine('C rapide', 5), await mine('B lente', 50), await mine('A sans temps', null)]
    const liked = [await mine('Z aimée', 40), await mine('Y aimée et cuisinée', 30)]
    const fresh = [await mine('M neuve', 10), await mine('L neuve', 10)]
    for (const recipe of liked) await prefer(shelf, recipe, 'like')
    await cookedIn(shelf, 'stored', [...cooked, liked[1]])

    const rows = await list(shelf, { filters: ['mine'] })
    expect(titles(rows)).toEqual([
      'Y aimée et cuisinée', 'Z aimée', 'L neuve', 'M neuve', 'C rapide', 'B lente', 'A sans temps',
    ])
    expect(rows.map(row => row.id)).toEqual([liked[1], liked[0], fresh[1], fresh[0], ...cooked])
    expect(rows.at(-1)!.sort_key).toEqual({ bucket: 2, untimed: true, time: 0, title: 'A sans temps', id: cooked[2] })
  })

  it("à égalité de tout, l'identifiant départage : un ordre total sur 50 recettes", async () => {
    const word = token()
    const ids: string[] = []
    for (let index = 0; index < 50; index++) ids.push(await addRecipe({ title: `Pareille ${word}`, time: 20 }))
    const seen = await allPages(cook, { query: word }, 7)
    expect(seen.map(row => row.id)).toEqual([...ids].sort())
  })

  it('une recette ajoutée entre deux pages ne fait ni sauter ni doubler une autre', async () => {
    const word = token()
    const titled = (letter: string) => `Page ${word} ${letter}`
    for (const letter of ['b', 'd', 'f', 'h', 'j', 'l']) await addRecipe({ title: titled(letter) })
    const first = await list(cook, { query: word, limit: 3 })
    expect(first.map(row => row.title)).toEqual(['b', 'd', 'f'].map(titled))
    expect(first.at(-1)!.has_more).toBe(true)

    await addRecipe({ title: titled('c') })
    await addRecipe({ title: titled('i') })
    const second = await list(cook, { query: word, after: first.at(-1)!.sort_key, limit: 3 })
    expect(second.map(row => row.title)).toEqual(['h', 'i', 'j'].map(titled))
    const third = await list(cook, { query: word, after: second.at(-1)!.sort_key, limit: 3 })
    expect(third.map(row => row.title)).toEqual([titled('l')])
    expect(third[0].has_more).toBe(false)
  })

  it('sans résultat : une liste vide', async () => {
    expect(await list(cook, { query: token() })).toEqual([])
  })
})

describe('les paramètres', () => {
  it.each([
    ['une page de 11', { p_limit: 11 }],
    ['une page vide', { p_limit: 0 }],
    ['une page sans taille', { p_limit: null }],
    ['un filtre inconnu', { p_filters: ['cheap'] }],
    ['un filtre nul', { p_filters: [null] }],
    ['une recherche de plus de 100 caractères', { p_query: 'a'.repeat(101) }],
    ['un curseur de liste pour une recherche', { p_query: 'gratin', p_after: { bucket: 0, untimed: false, time: 1,
      title: 'a', id: '00000000-0000-0000-0000-000000000000' } }],
    ['un curseur de recherche pour une liste', { p_after: { relevance: 1, title: 'a',
      id: '00000000-0000-0000-0000-000000000000' } }],
    ['un curseur mal typé', { p_after: { bucket: 'zéro', untimed: false, time: 1, title: 'a',
      id: '00000000-0000-0000-0000-000000000000' } }],
  ])('%s est refusé (22023)', async (_case, parameters) => {
    expect(await failure(cook, parameters)).toBe('22023')
  })

  it("une recherche faite d'espaces lit comme sans recherche", async () => {
    const word = token()
    await addRecipe({ title: `Espace ${word}`, owner: neighbour.householdId })
    const rows = await list(neighbour, { query: '   ', filters: ['mine'] })
    expect(titles(rows)).toContain(`Espace ${word}`)
    expect(rows[0].sort_key).toHaveProperty('bucket')
  })

  it("ni un visiteur ni le rôle de service ne l'appellent", async () => {
    const { error } = await admin()
      .rpc('cuisiner_recettes', { p_query: null, p_filters: [], p_after: null, p_limit: 10 })
    expect(error, 'le rôle de service ne lit pas la liste').not.toBeNull()
    const { rows } = await owner.query(
      `select has_function_privilege('anon', 'public.cuisiner_recettes(text, text[], jsonb, integer)', 'execute')
                as anon,
              has_function_privilege('authenticated', 'public.cuisiner_recettes(text, text[], jsonb, integer)',
                                     'execute') as authenticated`)
    expect(rows).toEqual([{ anon: false, authenticated: true }])
  })
})
