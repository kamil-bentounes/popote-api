/**
 * Ce que les migrations 0333 et 0832 doivent tenir : `cuisiner_supprime_une_recette` ne supprime qu'une recette du
 * foyer que rien n'a cuisinée (spec § 7.2, K4). Une session lancée qui l'avait au départ, une portion ou un cycle de
 * l'ancienne appli qui la nomme la garde : « Plus jamais » la retire de la liste à la place. Au menu d'une session qui
 * n'a pas commencé, elle est gardée aussi, et le refus le dit (`au_menu`). Une session annulée, ou un menu dont elle a
 * été retirée avant le départ, ne la retient pas. Comme toute écriture d'une recette du foyer, elle porte la version
 * lue.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

let cook: Actor
let partner: Actor
let neighbour: Actor
let owner: pg.Client
const recipes: string[] = []
const cycles: string[] = []
const sessions: string[] = []

async function addRecipe(household: string | null, visibility = 'privee') {
  const { rows } = await owner.query(
    `insert into public.recipe (title, origin, owner_household_id, visibility, source_url)
     values ('banc 0333', $1, $2, $3, $4) returning id`,
    [household ? 'manuelle' : 'importee', household, visibility,
      household ? null : `https://exemple.test/${crypto.randomUUID()}`])
  recipes.push(rows[0].id)
  await owner.query(
    `insert into public.recipe_ingredient (recipe_id, ordinal, raw_text) values ($1, 0, '2 œufs')`, [rows[0].id])
  return rows[0].id as string
}

async function versionOf(recipe: string) {
  const { rows } = await owner.query('select version from public.recipe where id = $1', [recipe])
  return (rows[0]?.version ?? 1) as number
}

async function call(actor: Actor, recipe: string | null, version: number | null) {
  const { data, error } = await actor.client.rpc(
    'cuisiner_supprime_une_recette', { p_recipe: recipe, p_version: version })
  expect(error).toBeNull()
  return data as { status: string, version?: number }
}

async function remove(actor: Actor, recipe: string) {
  return (await call(actor, recipe, await versionOf(recipe))).status
}

async function sessionNaming(recipe: string, droppedAt: Date | null) {
  const { rows } = await owner.query(
    `insert into public.cook_session (id, household_id, target_servings, created_on)
     values (gen_random_uuid(), $1, 4, current_date) returning id`, [cook.householdId])
  sessions.push(rows[0].id)
  await owner.query(
    `insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position, dropped_at)
     values ($1, $2, 'banc 0333', 4, 0, $3)`, [rows[0].id, recipe, droppedAt])
  return rows[0].id as string
}

async function startCooking(session: string) {
  await owner.query(`update public.cook_session set state = 'ready' where id = $1`, [session])
  await owner.query(`update public.cook_session set state = 'cooking', started_at = now() where id = $1`, [session])
}

async function stopCooking(session: string) {
  await owner.query(`update public.cook_session set state = 'stopped' where id = $1`, [session])
}

async function exists(recipe: string) {
  const { rows } = await owner.query('select 1 from public.recipe where id = $1', [recipe])
  return rows.length === 1
}

beforeAll(async () => {
  cook = await makeActor('cuisinier-suppression-0333')
  partner = await makeActor('conjoint-suppression-0333')
  neighbour = await makeActor('voisin-suppression-0333')
  const { error } = await admin().from('user_profile').update({ household_id: cook.householdId }).eq('id', partner.userId)
  expect(error, 'le conjoint doit rejoindre le foyer').toBeNull()
  owner = await connexion()
})

afterAll(async () => {
  await owner.query('delete from public.cook_session where id = any($1)', [sessions])
  await owner.query('delete from public.cycle where id = any($1)', [cycles])
  await owner.query('delete from public.portion where recipe_id = any($1)', [recipes])
  await owner.query('delete from public.recipe where id = any($1)', [recipes])
  await owner.end()
})

describe('0333 · supprimer une recette', () => {
  it('supprime une recette du foyer jamais cuisinée, ses lignes et ses préférences avec elle', async () => {
    const recipe = await addRecipe(cook.householdId)
    await owner.query(
      `insert into public.recipe_preference (household_id, recipe_id, kind, set_by) values ($1, $2, 'like', $3)`,
      [cook.householdId, recipe, cook.userId])

    expect(await remove(partner, recipe)).toBe('ok')

    expect(await exists(recipe)).toBe(false)
    const { rows } = await owner.query(
      `select (select count(*) from public.recipe_ingredient where recipe_id = $1)::int as lines,
              (select count(*) from public.recipe_preference where recipe_id = $1)::int as preferences`, [recipe])
    expect(rows[0]).toEqual({ lines: 0, preferences: 0 })
  })

  it('rend la recette du catalogue que la copie du foyer remplaçait', async () => {
    const catalogue = await addRecipe(null)
    const copy = await addRecipe(cook.householdId)
    await owner.query(
      `insert into public.household_recipe_override (household_id, catalogue_recipe_id, recipe_id)
       values ($1, $2, $3)`, [cook.householdId, catalogue, copy])

    expect(await remove(cook, copy)).toBe('ok')

    const { rows } = await owner.query(
      'select count(*)::int as n from public.household_recipe_override where catalogue_recipe_id = $1', [catalogue])
    expect(rows[0].n).toBe(0)
    expect(await exists(catalogue)).toBe(true)
  })

  it('supprime une recette qu’une session annulée nommait : la session garde son titre', async () => {
    const recipe = await addRecipe(cook.householdId)
    const session = await sessionNaming(recipe, null)
    await owner.query(`update public.cook_session set state = 'cancelled' where id = $1`, [session])

    expect(await remove(cook, recipe)).toBe('ok')

    expect(await exists(recipe)).toBe(false)
    const { rows } = await owner.query(
      'select title_copy from public.cook_session_recipe where session_id = $1 and recipe_id = $2', [session, recipe])
    expect(rows).toEqual([{ title_copy: 'banc 0333' }])
  })

  it('supprime une recette retirée du menu avant que la cuisine commence', async () => {
    const recipe = await addRecipe(cook.householdId)
    const session = await sessionNaming(recipe, new Date(Date.now() - 60_000))
    await startCooking(session)
    await stopCooking(session)

    expect(await remove(cook, recipe)).toBe('ok')
    expect(await exists(recipe)).toBe(false)
  })

  it('garde une recette au menu d’une session qui n’a pas commencé, et le dit', async () => {
    for (const state of ['menu', 'shopping', 'ready']) {
      const recipe = await addRecipe(cook.householdId)
      const session = await sessionNaming(recipe, null)
      if (state !== 'menu') await owner.query('update public.cook_session set state = $2 where id = $1', [session, state])

      expect(await remove(cook, recipe), state).toBe('au_menu')
      expect(await exists(recipe)).toBe(true)
    }
  })

  it('garde une recette qu’une session a cuisinée, même retirée en cours de cuisine', async () => {
    const kept = await addRecipe(cook.householdId)
    const dropped = await addRecipe(cook.householdId)
    const session = await sessionNaming(kept, null)
    await owner.query(
      `insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)
       values ($1, $2, 'banc 0333', 4, 1)`, [session, dropped])
    await startCooking(session)
    await owner.query(
      'update public.cook_session_recipe set dropped_at = now() where session_id = $1 and recipe_id = $2',
      [session, dropped])
    await stopCooking(session)

    expect(await remove(cook, kept)).toBe('deja_cuisinee')
    expect(await remove(cook, dropped)).toBe('deja_cuisinee')
    expect(await exists(kept) && await exists(dropped)).toBe(true)
  })

  it('garde une recette qu’une portion nomme', async () => {
    const recipe = await addRecipe(cook.householdId)
    await owner.query(
      `insert into public.portion (household_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,
                                   expires_at, source)
       values ($1, $2, 'banc 0333', 300, 400, 20, 1, 1, 1, now() + interval '3 days', 'manuel')`,
      [cook.householdId, recipe])

    expect(await remove(cook, recipe)).toBe('deja_cuisinee')
    expect(await exists(recipe)).toBe(true)
  })

  it('garde une recette qu’un cycle de l’ancienne appli nomme, au lieu de buter sur sa clé étrangère', async () => {
    const recipe = await addRecipe(cook.householdId)
    const { rows } = await owner.query(
      `insert into public.cycle (household_id, week_of) values ($1, current_date) returning id`, [cook.householdId])
    cycles.push(rows[0].id)
    await owner.query(
      'insert into public.cycle_recipe (cycle_id, household_id, recipe_id, servings) values ($1, $2, $3, 4)',
      [rows[0].id, cook.householdId, recipe])

    expect(await remove(cook, recipe)).toBe('deja_cuisinee')
    expect(await exists(recipe)).toBe(true)
  })

  it('refuse une recette du catalogue', async () => {
    const recipe = await addRecipe(null)

    expect(await remove(cook, recipe)).toBe('recette_du_catalogue')
    expect(await exists(recipe)).toBe(true)
  })

  it('ne dit rien d’une recette d’un autre foyer, même publique, ni d’une recette inconnue', async () => {
    const theirs = await addRecipe(neighbour.householdId, 'publique')

    expect(await remove(cook, theirs)).toBe('recette_introuvable')
    expect(await remove(cook, crypto.randomUUID())).toBe('recette_introuvable')
    expect(await exists(theirs)).toBe(true)
  })

  it('garde une recette qui a changé depuis qu’on l’a lue, et dit sa version', async () => {
    const recipe = await addRecipe(cook.householdId)
    const read = await versionOf(recipe)
    await owner.query(`update public.recipe set title = 'banc 0333 corrigé' where id = $1`, [recipe])

    expect(await call(cook, recipe, read)).toEqual({ status: 'version_perimee', version: read + 1 })
    expect(await exists(recipe)).toBe(true)
  })

  it('refuse un identifiant ou une version nuls, ou une version négative', async () => {
    const recipe = await addRecipe(cook.householdId)

    expect((await call(cook, null, 1)).status).toBe('parametre_invalide')
    expect((await call(cook, recipe, null)).status).toBe('parametre_invalide')
    expect((await call(cook, recipe, -1)).status).toBe('parametre_invalide')
    expect(await exists(recipe)).toBe(true)
  })

  it('n’est exécutable que par une personne connectée', async () => {
    const { rows } = await owner.query(
      `select r.rolname, has_function_privilege(r.rolname, 'public.cuisiner_supprime_une_recette(uuid, integer)', 'execute') as can
         from pg_roles r
        where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
        order by r.rolname`)
    expect(rows).toEqual([
      { rolname: 'anon', can: false }, { rolname: 'authenticated', can: true },
      { rolname: 'popote_api', can: false }, { rolname: 'popote_internal', can: false },
      { rolname: 'service_role', can: false },
    ])
  })
})
