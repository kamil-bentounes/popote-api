/**
 * Ce que la migration 0335 doit tenir : le menu d'une session (spec § 4.2, § 4.3, K2, K17). Retenir une recette (8 au
 * plus, 1 à 20 parts, une recette non planifiable acceptée), régler ses parts, la retirer avant la cuisine. Un bloc de
 * Popote validé deux fois n'agit qu'une fois (son identifiant). Chaque changement du menu oublie le plan, avance
 * l'époque des entrées et recalcule l'état : une session prête dont le menu change redevient « Courses » s'il manque
 * un article.
 */
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { setCurrentPlan } from './helpers/cuisine'
import { admin, makeActor, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

type Result = { status: string, id?: string, version?: number, state?: string, servings?: number, max?: number }

let cook: Actor
let partner: Actor
let neighbour: Actor
let owner: pg.Client
const recipes: string[] = []
let rice: string

async function rpc(actor: Actor, name: string, args: Record<string, unknown>) {
  const { data, error } = await actor.client.rpc(name, args)
  expect(error).toBeNull()
  return data as Result
}

async function addRecipe(household: string | null, options: { servings?: number | null, visibility?: string } = {}) {
  const { rows } = await owner.query(
    `insert into public.recipe (title, origin, owner_household_id, visibility, source_url, yield_servings)
     values ('banc 0335', $1, $2, $3, $4, $5) returning id`,
    [household ? 'manuelle' : 'importee', household, options.visibility ?? 'privee',
      household ? null : `https://exemple.test/${crypto.randomUUID()}`,
      options.servings === undefined ? 4 : options.servings])
  recipes.push(rows[0].id)
  return rows[0].id as string
}

/** Un ingrédient que le placard, vide, ne couvre pas : la recette laisse quelque chose à acheter. */
async function needRice(recipe: string) {
  await owner.query(
    `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit)
     values ($1, 1, '300 g de riz', $2, 300, 'g')`, [recipe, rice])
}

async function newSession(actor: Actor = cook) {
  const result = await rpc(actor, 'cuisiner_cree_une_session',
    { p_id: crypto.randomUUID(), p_target: 8, p_day: null, p_reuse: false })
  expect(result.status).toBe('ok')
  return result.id as string
}

const retain = (actor: Actor, session: string, recipe: string, servings = 2, op: string = crypto.randomUUID()) =>
  rpc(actor, 'cuisiner_retient_une_recette', { p_op: op, p_session: session, p_recipe: recipe, p_servings: servings })

const setServings = async (actor: Actor, session: string, recipe: string, servings: number, version?: number) =>
  rpc(actor, 'cuisiner_regle_les_parts', {
    p_session: session, p_version: version ?? (await sessionRow(session)).version, p_recipe: recipe,
    p_servings: servings,
  })

const drop = async (actor: Actor, session: string, recipe: string, version?: number) =>
  rpc(actor, 'cuisiner_retire_une_recette', {
    p_session: session, p_version: version ?? (await sessionRow(session)).version, p_recipe: recipe,
  })

async function sessionRow(id: string) {
  const { rows } = await owner.query(
    `select state, version, plan_version, current_plan_id, inputs_epoch::int
       from public.cook_session where id = $1`, [id])
  return rows[0]
}

async function retained(session: string) {
  const { rows } = await owner.query(
    `select recipe_id, title_copy, servings, position, dropped_at is not null as dropped
       from public.cook_session_recipe where session_id = $1 order by position`, [session])
  return rows
}

async function moveTo(id: string, ...states: string[]) {
  for (const state of states) {
    await owner.query('update public.cook_session set state = $2 where id = $1', [id, state])
  }
}

beforeAll(async () => {
  cook = await makeActor('cuisinier-menu-0335')
  partner = await makeActor('conjoint-menu-0335')
  neighbour = await makeActor('voisin-menu-0335')
  const { error } = await admin().from('user_profile')
    .update({ household_id: cook.householdId }).eq('id', partner.userId)
  expect(error, 'le conjoint doit rejoindre le foyer').toBeNull()
  owner = await connexion()
  const { rows } = await owner.query(
    `insert into public.food (source, source_code, name) values ('ciqual', $1, 'Riz') returning id`,
    [`banc-0335-${crypto.randomUUID()}`])
  rice = rows[0].id
})

afterEach(async () => {
  await owner.query('delete from public.cook_session where household_id = any($1)',
    [[cook.householdId, neighbour.householdId]])
})

afterAll(async () => {
  await owner.query('delete from public.recipe where id = any($1)', [recipes])
  await owner.query('delete from public.food where id = $1', [rice])
  await owner.end()
})

describe('0335 · retenir une recette', () => {
  it('l\'ajoute au menu avec son titre et ses parts, oublie le plan et avance l\'époque', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    await setCurrentPlan(owner, session)
    const before = await sessionRow(session)

    expect(await retain(partner, session, recipe, 6))
      .toEqual({ status: 'ok', id: session, version: before.version + 1, state: 'menu' })

    expect(await retained(session))
      .toEqual([{ recipe_id: recipe, title_copy: 'banc 0335', servings: 6, position: 1, dropped: false }])
    expect(await sessionRow(session)).toMatchObject({
      plan_version: null, current_plan_id: null, inputs_epoch: before.inputs_epoch + 1,
    })
  })

  it('accepte une recette du catalogue et une recette non planifiable', async () => {
    const session = await newSession()
    const catalogue = await addRecipe(null)
    const { rows } = await owner.query('select plannable from public.recipe where id = $1', [catalogue])
    expect(rows[0].plannable).toBe(false)

    expect((await retain(cook, session, catalogue)).status).toBe('ok')
  })

  it('n\'agit qu\'une fois pour le même bloc, même après le retrait de la recette', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    const op = crypto.randomUUID()
    await retain(cook, session, recipe, 2, op)
    await drop(cook, session, recipe)
    const { version } = await sessionRow(session)

    expect(await retain(partner, session, recipe, 2, op))
      .toEqual({ status: 'replay', id: session, version, state: 'menu' })
    expect((await retained(session))[0].dropped).toBe(true)
  })

  it('rend l\'état d\'une recette déjà retenue par un autre geste', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    await retain(cook, session, recipe, 3)
    const { version } = await sessionRow(session)

    expect(await retain(partner, session, recipe, 5))
      .toEqual({ status: 'recette_deja_retenue', id: session, version, state: 'menu', servings: 3 })
  })

  it('remet une recette retirée à la fin du menu, avec ses nouvelles parts', async () => {
    const session = await newSession()
    const first = await addRecipe(cook.householdId)
    const second = await addRecipe(cook.householdId)
    await retain(cook, session, first)
    await retain(cook, session, second)
    await drop(cook, session, first)

    expect((await retain(cook, session, first, 5)).status).toBe('ok')

    expect(await retained(session)).toEqual([
      expect.objectContaining({ recipe_id: second, position: 2, dropped: false }),
      expect.objectContaining({ recipe_id: first, servings: 5, position: 3, dropped: false }),
    ])
  })

  it('refuse une neuvième recette ; une recette retirée ne compte plus', async () => {
    const session = await newSession()
    const eight = []
    for (let n = 0; n < 8; n++) {
      eight.push(await addRecipe(cook.householdId))
      expect((await retain(cook, session, eight[n])).status).toBe('ok')
    }
    const ninth = await addRecipe(cook.householdId)

    expect(await retain(cook, session, ninth)).toEqual({ status: 'trop_de_recettes', max: 8 })
    await drop(cook, session, eight[0])
    expect((await retain(cook, session, ninth)).status).toBe('ok')
  })

  it('demande les parts d\'une recette qui ne les dit pas, écarte une recette « Plus jamais »', async () => {
    const session = await newSession()
    const unknown = await addRecipe(cook.householdId, { servings: null })
    const never = await addRecipe(cook.householdId)
    await owner.query(`insert into public.recipe_preference (household_id, recipe_id, kind, set_by)
                       values ($1, $2, 'never', $3)`, [cook.householdId, never, cook.userId])

    expect(await retain(cook, session, unknown)).toEqual({ status: 'recette_sans_parts' })
    expect(await retain(cook, session, never)).toEqual({ status: 'recette_ecartee' })
    expect(await retained(session)).toEqual([])
  })

  it('ne trouve ni la recette d\'un autre foyer, même publique, ni sa session', async () => {
    const session = await newSession()
    const theirs = await addRecipe(neighbour.householdId, { visibility: 'publique' })
    const theirSession = await newSession(neighbour)
    const mine = await addRecipe(cook.householdId)

    expect(await retain(cook, session, theirs)).toEqual({ status: 'recette_introuvable' })
    expect(await retain(cook, session, crypto.randomUUID())).toEqual({ status: 'recette_introuvable' })
    expect(await retain(cook, theirSession, mine)).toEqual({ status: 'session_introuvable' })
  })

  it('n\'ajoute plus rien une fois la cuisine lancée', async () => {
    const session = await newSession()
    await moveTo(session, 'ready', 'cooking')

    expect(await retain(cook, session, await addRecipe(cook.householdId)))
      .toEqual({ status: 'session_etat_incompatible', state: 'cooking' })
  })

  it('refuse des parts hors de 1 à 20 ou un paramètre absent', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)

    for (const servings of [0, 21]) {
      expect(await retain(cook, session, recipe, servings)).toEqual({ status: 'parametre_invalide' })
    }
    expect(await rpc(cook, 'cuisiner_retient_une_recette',
      { p_op: null, p_session: session, p_recipe: recipe, p_servings: 2 })).toEqual({ status: 'parametre_invalide' })
  })

  it('tient la recette : sa suppression attend, puis la voit cuisinée', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    const first = await connexion()
    const second = await connexion()
    try {
      await commeLui(first, cook.userId)
      await commeLui(second, partner.userId)
      await first.query('select public.cuisiner_retient_une_recette($1, $2, $3, 2)',
        [crypto.randomUUID(), session, recipe])

      const removal = suivie(second.query('select public.cuisiner_supprime_une_recette($1, 1) as r', [recipe]))
      await attends(300)
      expect(removal.fini, 'la suppression attend la recette retenue').toBe(false)
      await first.query('commit')

      expect((await removal.p).rows[0].r).toEqual({ status: 'deja_cuisinee' })
      await second.query('commit')
    } finally {
      await first.end()
      await second.end()
    }
  })

  it('ne dépasse pas huit recettes quand deux téléphones ajoutent la huitième en même temps', async () => {
    const session = await newSession()
    for (let n = 0; n < 7; n++) await retain(cook, session, await addRecipe(cook.householdId))
    const [one, other] = [await addRecipe(cook.householdId), await addRecipe(cook.householdId)]
    const first = await connexion()
    const second = await connexion()
    try {
      await commeLui(first, cook.userId)
      await commeLui(second, partner.userId)
      const call = 'select public.cuisiner_retient_une_recette($1, $2, $3, 2) as r'
      const { rows } = await first.query(call, [crypto.randomUUID(), session, one])
      expect(rows[0].r.status).toBe('ok')

      const late = suivie(second.query(call, [crypto.randomUUID(), session, other]))
      await attends(300)
      expect(late.fini, 'le second attend la session').toBe(false)
      await first.query('commit')

      expect((await late.p).rows[0].r).toEqual({ status: 'trop_de_recettes', max: 8 })
      await second.query('commit')
    } finally {
      await first.end()
      await second.end()
    }
  })
})

describe('0335 · régler les parts et retirer une recette', () => {
  it('change les parts d\'une recette retenue, à la version lue', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    await retain(cook, session, recipe, 2)
    const before = await sessionRow(session)

    expect(await setServings(partner, session, recipe, 7, before.version))
      .toEqual({ status: 'ok', id: session, version: before.version + 1, state: 'menu' })

    expect((await retained(session))[0].servings).toBe(7)
    expect((await sessionRow(session)).inputs_epoch).toBe(before.inputs_epoch + 1)
    expect(await setServings(cook, session, recipe, 3, before.version))
      .toEqual({ status: 'version_perimee', version: before.version + 1 })
  })

  it('refuse les parts d\'une recette absente ou retirée, ou hors bornes', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    await retain(cook, session, recipe)
    await drop(cook, session, recipe)

    expect(await setServings(cook, session, recipe, 4)).toEqual({ status: 'recette_introuvable' })
    expect(await setServings(cook, session, crypto.randomUUID(), 4)).toEqual({ status: 'recette_introuvable' })
    for (const servings of [0, 21]) {
      expect(await setServings(cook, session, recipe, servings)).toEqual({ status: 'parametre_invalide' })
    }
  })

  it('retire une recette avant la cuisine ; la retirer encore ne la trouve plus', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    await retain(cook, session, recipe)
    const before = await sessionRow(session)

    expect(await drop(partner, session, recipe, before.version))
      .toEqual({ status: 'ok', id: session, version: before.version + 1, state: 'menu' })

    expect((await retained(session))[0].dropped).toBe(true)
    expect((await sessionRow(session)).inputs_epoch).toBe(before.inputs_epoch + 1)
    expect(await drop(cook, session, recipe)).toEqual({ status: 'recette_introuvable' })
    expect(await drop(cook, session, recipe, before.version))
      .toEqual({ status: 'version_perimee', version: before.version + 1 })
  })

  // Retirer une recette en cuisine est permis depuis 0400 (le recalcul suit) ; en pause, non.
  it('ne règle pas en cuisine, ne retire pas en pause, ni rien dans la session d\'un autre foyer', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    await retain(cook, session, recipe)
    await moveTo(session, 'ready', 'cooking')
    const theirs = await newSession(neighbour)

    expect(await setServings(cook, session, recipe, 4))
      .toEqual({ status: 'session_etat_incompatible', state: 'cooking' })
    await moveTo(session, 'paused')
    expect(await drop(cook, session, recipe)).toEqual({ status: 'session_etat_incompatible', state: 'paused' })
    expect(await setServings(cook, theirs, recipe, 4, 1)).toEqual({ status: 'session_introuvable' })
    expect(await drop(cook, theirs, recipe, 1)).toEqual({ status: 'session_introuvable' })
  })
})

describe('0335 · l\'état suit le menu', () => {
  it('garde au menu une session dont le menu n\'est pas validé', async () => {
    const session = await newSession()

    await retain(cook, session, await addRecipe(cook.householdId))

    expect((await sessionRow(session)).state).toBe('menu')
  })

  it('fait redevenir « Courses » une session prête dont le menu change', async () => {
    const session = await newSession()
    await moveTo(session, 'ready')
    const recipe = await addRecipe(cook.householdId)
    await needRice(recipe)

    await retain(cook, session, recipe)

    expect((await sessionRow(session)).state).toBe('shopping')
  })

  it('rend prête tout de suite une session validée qui n\'a plus rien à acheter (critère 27)', async () => {
    const session = await newSession()
    const recipe = await addRecipe(cook.householdId)
    await retain(cook, session, recipe)
    await owner.query('update public.cook_session set menu_validated_at = now() where id = $1', [session])

    expect(await drop(cook, session, recipe)).toMatchObject({ status: 'ok', state: 'ready' })
  })
})
