/**
 * Ce que la migration 0268 doit tenir : garder un brouillon lu écrit la recette du foyer d'un bloc (ses lignes, ses
 * étapes enchaînées, ses valeurs par part) et marque le brouillon gardé ; un second appui rend la même recette ; une
 * version périmée, un brouillon pas encore lu ou celui d'un autre ne gardent rien. 0943 : le verbe de chaque étape
 * s'écrit, et un préchauffage n'est attendu que par la cuisson qui se sert de son appareil. 1190 : une étape sans toi
 * garde les gestes écrits avant son attente, comptés pour toi et en tout.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

let sam: Actor
let lea: Actor
let neighbour: Actor
let owner: pg.Client
let food: string
const TITLE_PREFIX = 'Banc 0268'

const ingredient = (rank: number, text: string, extra: Record<string, unknown> = {}) => ({
  rank, text, food_id: null, quantity: null, unit: null, grams: null, confidence: 1, state: 'not_recognized',
  ...extra,
})
const step = (rank: number, text: string, extra: Record<string, unknown> = {}) => ({
  rank, text, verb: null, load_type: null, minutes: null, time_origin: null, scale_rule: null, appliance_type: null,
  temperature_c: null, hands_minutes: null, needs_check: false, ...extra,
})
const NUTRITION = {
  grams: 320, kcal: 410, protein_g: 21, fiber_g: 4, carb_g: 30, fat_g: 22, kcal_margin: 12, protein_g_margin: 1,
  coverage: 1,
}

function recipeOf(title: string, extra: Record<string, unknown> = {}) {
  return {
    title: `${TITLE_PREFIX} ${title}`, servings: 4, servings_origin: 'written', plannable: true,
    ingredients: [
      ingredient(1, '200 g de crème', { food_id: food, quantity: 200, unit: 'g', grams: 200, state: 'recognized' }),
      ingredient(2, 'Sel', { state: 'seasoning' }),
    ],
    steps: [
      step(1, 'Mélanger', { verb: 'mélanger', load_type: 'actif', minutes: 5, time_origin: 'written' }),
      step(2, 'Cuire', { verb: 'enfourner', load_type: 'passif', minutes: 30, time_origin: 'estimated',
        appliance_type: 'four', temperature_c: 180, scale_rule: 'fixed' }),
      step(3, 'Servir', { load_type: 'actif', minutes: 2, time_origin: 'said', needs_check: true }),
    ],
    nutrition: NUTRITION,
    ...extra,
  }
}

async function keep(actor: { client: Actor['client'] }, draft: string | null, version: number | null, recipe: unknown) {
  const { data, error } = await actor.client.rpc('cuisiner_garde_une_recette', {
    p_draft: draft, p_version: version, p_recipe: recipe,
  })
  expect(error).toBeNull()
  return data
}

/** Un brouillon de cette personne, lu : ouvert puis écrit `ready` (version 2). */
async function readyDraft(actor: Actor, kind = 'text') {
  const draft = crypto.randomUUID()
  const opened = await actor.client.rpc('cuisiner_ouvre_un_brouillon', { p_draft: draft, p_source_kind: kind })
  expect(opened.data).toEqual({ status: 'ouvert', version: 1 })
  const written = await actor.client.rpc('cuisiner_ecrit_un_brouillon', {
    p_draft: draft, p_version: 1, p_state: 'ready', p_content: { title: 'Tarte' },
  })
  expect(written.data).toEqual({ status: 'ok', version: 2 })
  return draft
}

async function draftRow(draft: string) {
  const { rows } = await owner.query(
    `select state, version, kept_recipe_id, content,
            expires_at <= now() + interval '24 hours' as expires_within_a_day,
            expires_at > now() + interval '23 hours' as expires_after_23_hours
       from public.recipe_draft where id = $1`, [draft])
  return rows[0] ?? null
}

async function recipesTitled(title: string) {
  const { rows } = await owner.query(
    `select id, owner_household_id, origin, visibility, title, yield_servings, servings_origin, plannable, created_by,
            step_count, active_time_min, appliances
       from public.recipe where title = $1`, [`${TITLE_PREFIX} ${title}`])
  return rows
}

beforeAll(async () => {
  sam = await makeActor('sam-garder-0268')
  lea = await makeActor('lea-garder-0268')
  neighbour = await makeActor('voisin-garder-0268')
  const { error } = await admin().from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)
  expect(error, 'Léa doit rejoindre le foyer de Sam').toBeNull()
  owner = await connexion()
  const { rows } = await owner.query(
    `insert into public.food (source, source_code, name) values ('ciqual', $1, 'Crème du banc 0268') returning id`,
    [`banc-0268-${crypto.randomUUID()}`])
  food = rows[0].id
})

afterAll(async () => {
  const giveBack = (what: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${what} : ${error.message}`)
  }
  giveBack('les recettes', (await admin().from('recipe').delete().like('title', `${TITLE_PREFIX} %`)).error)
  await owner.query('delete from public.food where id = $1', [food])
  for (const actor of [sam, lea, neighbour])
    giveBack(`le compte ${actor.email}`, (await admin().auth.admin.deleteUser(actor.userId)).error)
  giveBack('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, lea.householdId, neighbour.householdId])).error)
  await owner.end()
})

describe('garder un brouillon lu', () => {
  it('écrit la recette privée du foyer, ses lignes, ses étapes enchaînées et ses valeurs, et marque le brouillon', async () => {
    const draft = await readyDraft(sam)
    const result = await keep(sam, draft, 2, recipeOf('Gratin'))

    expect(result).toMatchObject({ status: 'ok', version: 3 })
    const [recipe] = await recipesTitled('Gratin')
    expect(result.recipe_id).toBe(recipe.id)
    expect(recipe).toMatchObject({
      owner_household_id: sam.householdId, origin: 'manuelle', visibility: 'privee', yield_servings: 4,
      servings_origin: 'written', plannable: true, created_by: sam.userId, step_count: 3, appliances: ['four'],
    })
    expect(Number(recipe.active_time_min)).toBe(7)

    const lines = await owner.query(
      `select ordinal, raw_text, food_id, qty::float, unit, grams_reference::float, resolution_source,
              confidence::float, state
         from public.recipe_ingredient where recipe_id = $1 order by ordinal`, [recipe.id])
    expect(lines.rows).toEqual([
      { ordinal: 1, raw_text: '200 g de crème', food_id: food, qty: 200, unit: 'g', grams_reference: 200,
        resolution_source: 'reference', confidence: 1, state: 'recognized' },
      { ordinal: 2, raw_text: 'Sel', food_id: null, qty: null, unit: null, grams_reference: null,
        resolution_source: 'aucune', confidence: 1, state: 'seasoning' },
    ])
    const steps = await owner.query(
      `select ordinal, text, verb, load_type, duration_min::float, time_origin, scale_rule, appliance_type,
              temperature_c, needs_check
         from public.recipe_step where recipe_id = $1 order by ordinal`, [recipe.id])
    expect(steps.rows).toEqual([
      { ordinal: 1, text: 'Mélanger', verb: 'mélanger', load_type: 'actif', duration_min: 5, time_origin: 'written',
        scale_rule: null, appliance_type: null, temperature_c: null, needs_check: false },
      { ordinal: 2, text: 'Cuire', verb: 'enfourner', load_type: 'passif', duration_min: 30,
        time_origin: 'estimated', scale_rule: 'fixed', appliance_type: 'four', temperature_c: 180,
        needs_check: false },
      { ordinal: 3, text: 'Servir', verb: null, load_type: 'actif', duration_min: 2, time_origin: 'said',
        scale_rule: null, appliance_type: null, temperature_c: null, needs_check: true },
    ])
    const arcs = await owner.query(
      `select b.ordinal as before, a.ordinal as after, d.origin
         from public.recipe_step_dependency d
         join public.recipe_step b on b.id = d.before_id
         join public.recipe_step a on a.id = d.after_id
        where a.recipe_id = $1 order by a.ordinal`, [recipe.id])
    expect(arcs.rows).toEqual([{ before: 1, after: 2, origin: 'defaut' }, { before: 2, after: 3, origin: 'defaut' }])
    const values = await owner.query(
      `select grams::float, kcal::float, protein_g::float, fiber_g::float, carb_g::float, fat_g::float,
              kcal_margin::float, protein_g_margin::float, coverage::float
         from public.recipe_nutrition where recipe_id = $1`, [recipe.id])
    expect(values.rows).toEqual([NUTRITION])

    expect(await draftRow(draft)).toMatchObject({
      state: 'kept', version: 3, kept_recipe_id: recipe.id, content: { title: 'Tarte' },
      expires_within_a_day: true, expires_after_23_hours: true,
    })
  })

  it('une recette inventée est générée ; des parts supposées le restent', async () => {
    const draft = await readyDraft(sam, 'invented')
    await keep(sam, draft, 2, recipeOf('Inventée', { servings_origin: 'assumed' }))
    expect((await recipesTitled('Inventée'))[0]).toMatchObject({ origin: 'generee', servings_origin: 'assumed' })
  })

  it('sans valeurs connues, la recette est gardée sans ligne de valeurs ; une seule étape, sans arc', async () => {
    const draft = await readyDraft(sam)
    const result = await keep(sam, draft, 2, recipeOf('Sans valeurs', {
      nutrition: null, plannable: false, steps: [step(1, 'Laisser reposer')],
    }))
    const values = await owner.query('select 1 from public.recipe_nutrition where recipe_id = $1', [result.recipe_id])
    expect(values.rows).toEqual([])
    const arcs = await owner.query(
      `select 1 from public.recipe_step_dependency d join public.recipe_step s on s.id = d.after_id
        where s.recipe_id = $1`, [result.recipe_id])
    expect(arcs.rows).toEqual([])
    expect((await recipesTitled('Sans valeurs'))[0]).toMatchObject({ plannable: false, step_count: 1 })
  })

  it('le four préchauffe pendant les gestes : seule la cuisson au four attend le préchauffage (0943)', async () => {
    const draft = await readyDraft(sam)
    const result = await keep(sam, draft, 2, recipeOf('Quiche', {
      steps: [
        step(1, 'Préchauffer le four', { verb: 'préchauffer', load_type: 'passif', minutes: 12,
          time_origin: 'estimated', appliance_type: 'four' }),
        step(2, 'Garnir la pâte', { verb: 'garnir', load_type: 'actif', minutes: 20, time_origin: 'estimated' }),
        step(3, 'Cuire 45 minutes', { verb: 'enfourner', load_type: 'passif', minutes: 45, time_origin: 'written',
          appliance_type: 'four' }),
        step(4, 'Servir', { load_type: 'actif', minutes: 2, time_origin: 'estimated' }),
      ],
    }))
    const arcs = await owner.query(
      `select b.ordinal as before, a.ordinal as after
         from public.recipe_step_dependency d
         join public.recipe_step b on b.id = d.before_id
         join public.recipe_step a on a.id = d.after_id
        where a.recipe_id = $1 order by a.ordinal, b.ordinal`, [result.recipe_id])
    expect(arcs.rows).toEqual([
      { before: 1, after: 3 }, { before: 2, after: 3 }, { before: 3, after: 4 },
    ])
    const verbs = await owner.query(
      'select verb from public.recipe_step where recipe_id = $1 order by ordinal', [result.recipe_id])
    expect(verbs.rows.map((row) => row.verb)).toEqual(['préchauffer', 'garnir', 'enfourner', null])
    const { rows: [times] } = await owner.query(
      'select in_all_min::float from public.recipe where id = $1', [result.recipe_id])
    expect(times.in_all_min).toBe(67)
  })

  it('les gestes écrits avant une attente sont à toi, puis l’attente compte en tout (1190)', async () => {
    const draft = await readyDraft(sam)
    const result = await keep(sam, draft, 2, recipeOf('Gratin', {
      steps: [
        step(1, 'Mélanger', { verb: 'mélanger', load_type: 'actif', minutes: 5, time_origin: 'written' }),
        step(2, 'Couper, verser et enfourner 40 min', { verb: 'enfourner', load_type: 'passif', minutes: 40,
          time_origin: 'written', appliance_type: 'four', hands_minutes: 6 }),
      ],
    }))
    const { rows } = await owner.query(
      'select hands_min::float from public.recipe_step where recipe_id = $1 order by ordinal', [result.recipe_id])
    expect(rows.map((row) => row.hands_min)).toEqual([null, 6])
    const { rows: [times] } = await owner.query(
      'select for_you_min::float, in_all_min::float from public.recipe where id = $1', [result.recipe_id])
    expect(times).toEqual({ for_you_min: 11, in_all_min: 51 })
  })

  it('une étape « pendant ce temps » se fait pendant celle d’avant, malgré la chaîne écrite en arcs (1310)', async () => {
    const draft = await readyDraft(sam)
    const result = await keep(sam, draft, 2, recipeOf('Mijoté', {
      steps: [
        step(1, 'Émincer', { load_type: 'actif', minutes: 5, time_origin: 'estimated' }),
        step(2, 'Laisser mijoter', { load_type: 'passif', minutes: 30, time_origin: 'written' }),
        step(3, 'Pendant ce temps, râper le fromage', { load_type: 'actif', minutes: 4, time_origin: 'estimated' }),
        step(4, 'Servir', { load_type: 'actif', minutes: 3, time_origin: 'estimated' }),
      ],
    }))
    const { rows: [times] } = await owner.query(
      'select in_all_min::float from public.recipe where id = $1', [result.recipe_id])
    expect(times.in_all_min).toBe(38)
  })

  it('Léa, du même foyer, retrouve la recette gardée par Sam', async () => {
    const draft = await readyDraft(sam)
    const { recipe_id: recipe } = await keep(sam, draft, 2, recipeOf('Du foyer'))
    const { data } = await lea.client.from('recipe').select('id').eq('id', recipe)
    expect(data).toEqual([{ id: recipe }])
    const seen = await neighbour.client.from('recipe').select('id').eq('id', recipe)
    expect(seen.data).toEqual([])
  })
})

describe('un second appui', () => {
  it('rend la même recette, quelle que soit la version envoyée, et ne garde rien de plus', async () => {
    const draft = await readyDraft(sam)
    const first = await keep(sam, draft, 2, recipeOf('Deux fois'))
    expect(await keep(sam, draft, 2, recipeOf('Deux fois'))).toEqual({
      status: 'deja_gardee', recipe_id: first.recipe_id, version: 3,
    })
    expect(await keep(sam, draft, 3, recipeOf('Deux fois'))).toMatchObject({ status: 'deja_gardee' })
    expect(await recipesTitled('Deux fois')).toHaveLength(1)
  })

  it('deux appuis simultanés : le second attend le premier, puis rend sa recette', async () => {
    const draft = await readyDraft(sam)
    const [first, second] = [await connexion(), await connexion()]
    try {
      await commeLui(first, sam.userId)
      await commeLui(second, sam.userId)
      const call = 'select public.cuisiner_garde_une_recette($1, 2, $2::jsonb) as r'
      const recipe = JSON.stringify(recipeOf('Simultanée'))
      const { rows: kept } = await first.query(call, [draft, recipe])
      const waiting = suivie(second.query(call, [draft, recipe]))
      await attends(300)
      expect(waiting.fini, 'le second doit attendre le premier').toBe(false)
      await first.query('commit')
      const { rows } = await waiting.p
      await second.query('commit')
      expect(rows[0].r).toEqual({ status: 'deja_gardee', recipe_id: kept[0].r.recipe_id, version: 3 })
    } finally {
      await Promise.all([first.end(), second.end()])
    }
    expect(await recipesTitled('Simultanée')).toHaveLength(1)
  })

  it('la recette gardée supprimée depuis : le brouillon reste gardé, sans recette à rendre', async () => {
    const draft = await readyDraft(sam)
    const { recipe_id: recipe } = await keep(sam, draft, 2, recipeOf('Supprimée'))
    await owner.query('delete from public.recipe where id = $1', [recipe])
    expect(await keep(sam, draft, 3, recipeOf('Supprimée'))).toEqual({
      status: 'transition_refusee', state: 'kept', version: 3,
    })
    expect(await recipesTitled('Supprimée')).toEqual([])
  })
})

describe('ce qui ne garde rien', () => {
  it('une version périmée rend l’état et la version courants', async () => {
    const draft = await readyDraft(sam)
    expect(await keep(sam, draft, 1, recipeOf('Périmée'))).toEqual({
      status: 'version_perimee', state: 'ready', version: 2,
    })
    expect(await recipesTitled('Périmée')).toEqual([])
    expect(await draftRow(draft)).toMatchObject({ state: 'ready', version: 2, kept_recipe_id: null })
  })

  it.each(['reading', 'failed'])('un brouillon %s ne se garde pas', async state => {
    const draft = crypto.randomUUID()
    await sam.client.rpc('cuisiner_ouvre_un_brouillon', { p_draft: draft, p_source_kind: 'text' })
    if (state === 'failed')
      await sam.client.rpc('cuisiner_ecrit_un_brouillon', {
        p_draft: draft, p_version: 1, p_state: 'failed', p_content: { reason: 'illegible' },
      })
    const version = state === 'failed' ? 2 : 1
    expect(await keep(sam, draft, version, recipeOf(`Non lu ${state}`))).toEqual({
      status: 'transition_refusee', state, version,
    })
    expect(await recipesTitled(`Non lu ${state}`)).toEqual([])
  })

  async function correctionOf(recipe: string) {
    const draft = crypto.randomUUID()
    await owner.query(
      `insert into public.recipe_draft
         (id, household_id, person_id, state, source_kind, version, replaces_recipe_id, replaces_version)
       values ($1, $2, $3, 'ready', 'correction', 2, $4, 1)`, [draft, sam.householdId, sam.userId, recipe])
    return draft
  }

  it('une correction dont la recette est là ne se garde pas ici : elle la remplace en place', async () => {
    const corrected = await keep(sam, await readyDraft(sam), 2, recipeOf('Corrigée'))
    const draft = await correctionOf(corrected.recipe_id)
    expect(await keep(sam, draft, 2, recipeOf('Correction'))).toEqual({ status: 'recette_presente', version: 2 })
    expect(await recipesTitled('Correction')).toEqual([])
    expect(await draftRow(draft)).toMatchObject({ state: 'ready', version: 2 })
  })

  it('une correction dont la recette a été supprimée se garde ici, comme une recette neuve du foyer (1241)', async () => {
    const corrected = await keep(sam, await readyDraft(sam), 2, recipeOf('Supprimée'))
    const draft = await correctionOf(corrected.recipe_id)
    expect((await sam.client.from('recipe').delete().eq('id', corrected.recipe_id)).error).toBeNull()

    const kept = await keep(sam, draft, 2, recipeOf('Correction gardée'))

    expect(kept).toMatchObject({ status: 'ok', version: 3 })
    expect(kept.recipe_id).not.toBe(corrected.recipe_id)
    expect(await recipesTitled('Correction gardée')).toMatchObject([
      { id: kept.recipe_id, owner_household_id: sam.householdId, origin: 'manuelle' },
    ])
  })

  it("le brouillon de Sam ne se garde ni par Léa, du même foyer, ni par le voisin ; inconnu ou échu non plus", async () => {
    const draft = await readyDraft(sam)
    const expired = await readyDraft(sam)
    await owner.query(`update public.recipe_draft set expires_at = now() - interval '1 second' where id = $1`, [expired])
    for (const [actor, id] of [[lea, draft], [neighbour, draft], [sam, crypto.randomUUID()], [sam, expired]] as const)
      expect(await keep(actor, id, 2, recipeOf('Pas à toi'))).toEqual({ status: 'brouillon_introuvable' })
    expect(await recipesTitled('Pas à toi')).toEqual([])
    expect(await draftRow(draft)).toMatchObject({ state: 'ready', version: 2 })
  })

  it.each([
    ['sans brouillon', null, 2, {}],
    ['sans version', 'draft', null, {}],
    ['sans recette', 'draft', 2, null],
    ['une recette qui n’est pas un objet', 'draft', 2, []],
  ])('%s : parametre_invalide', async (_case, draft, version, recipe) => {
    const id = draft === null ? null : await readyDraft(sam)
    expect(await keep(sam, id, version, recipe)).toEqual({ status: 'parametre_invalide' })
  })

  it('une ligne refusée par la table ne garde rien : ni recette, ni brouillon gardé', async () => {
    const draft = await readyDraft(sam)
    const broken = recipeOf('Refusée', { ingredients: [ingredient(1, 'Crème', { state: 'inconnu' })] })
    const { error } = await sam.client.rpc('cuisiner_garde_une_recette', {
      p_draft: draft, p_version: 2, p_recipe: broken,
    })
    expect(error?.code).toBe('23514')
    expect(await recipesTitled('Refusée')).toEqual([])
    expect(await draftRow(draft)).toMatchObject({ state: 'ready', version: 2 })
  })

  it('des gestes à part sur une étape où tu es déjà : refusé par la table, rien n’est gardé (1190)', async () => {
    const draft = await readyDraft(sam)
    const broken = recipeOf('Gestes en double', {
      steps: [step(1, 'Mélanger', { load_type: 'actif', minutes: 5, time_origin: 'written', hands_minutes: 3 })],
    })
    const { error } = await sam.client.rpc('cuisiner_garde_une_recette', {
      p_draft: draft, p_version: 2, p_recipe: broken,
    })
    expect(error?.code).toBe('23514')
    expect(await recipesTitled('Gestes en double')).toEqual([])
  })
})

describe('sans foyer', () => {
  it('garder rend aucun_foyer', async () => {
    const orphan = await makeOrphan()
    try {
      expect(await keep(orphan, crypto.randomUUID(), 2, recipeOf('Orpheline'))).toEqual({ status: 'aucun_foyer' })
    } finally {
      await admin().auth.admin.deleteUser(orphan.userId)
    }
  })
})
