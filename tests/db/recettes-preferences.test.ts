/**
 * Ce que la migration 0261 doit tenir : quatre tables du foyer que le foyer lit et que personne n'écrit en direct, et
 * « On aime » / « Plus jamais » posés par une seule fonction, versionnée, qui ne dit rien des recettes des autres.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, commeLui, connexion, suivie } from './helpers/pg'

let sam: Actor
let lea: Actor
let voisin: Actor
let proprietaire: pg.Client
let aliment: string
const unique = () => `${Date.now()}-${Math.random().toString(36).slice(2)}`
const PREFIXE = 'Banc 0261'
const TABLES = ['recipe_preference', 'household_recipe_override', 'household_container_weight', 'cook_quota'] as const

async function recetteDuCatalogue() {
  const { data, error } = await admin().from('recipe').insert({
    title: `${PREFIXE} ${unique()}`, origin: 'importee', yield_servings: 4,
    source_url: `https://exemple.test/${unique()}`,
  }).select().single()
  expect(error, "l'amorce a échoué : le test serait vert à vide").toBeNull()
  return data!
}

async function recetteDe(a: Actor, champs: Record<string, unknown> = {}) {
  const { data, error } = await a.client.from('recipe').insert({
    title: `${PREFIXE} ${unique()}`, origin: 'manuelle', owner_household_id: a.householdId, yield_servings: 2, ...champs,
  }).select().single()
  expect(error).toBeNull()
  return data!
}

async function prefere(a: Actor, recette: string, kind: string | null, version: number | null) {
  const { data, error } = await a.client.rpc('cuisiner_prefere_une_recette', {
    p_recipe: recette, p_kind: kind, p_version: version,
  })
  expect(error).toBeNull()
  return data
}

async function preference(foyer: string, recette: string) {
  const { rows } = await proprietaire.query(
    'select kind, version, set_by from public.recipe_preference where household_id = $1 and recipe_id = $2',
    [foyer, recette])
  return rows[0] ?? null
}

/** Une ligne de chaque table pour ce foyer, écrite en propriétaire : aucun rôle de l'appli n'y écrit. */
async function amorceLesTables(a: Actor) {
  const catalogue = await recetteDuCatalogue()
  const copie = await recetteDe(a)
  await proprietaire.query(
    `insert into public.recipe_preference (household_id, recipe_id, kind, set_by) values ($1, $2, 'like', $3)`,
    [a.householdId, catalogue.id, a.userId])
  await proprietaire.query(
    `insert into public.household_recipe_override (household_id, catalogue_recipe_id, recipe_id) values ($1, $2, $3)`,
    [a.householdId, catalogue.id, copie.id])
  await proprietaire.query(
    `insert into public.household_container_weight (household_id, food_id, container, grams) values ($1, $2, 'pot', 125)`,
    [a.householdId, aliment])
  await proprietaire.query(
    `insert into public.cook_quota (household_id, month, kind, used) values ($1, '2026-11-01', 'read', 3)`,
    [a.householdId])
}

beforeAll(async () => {
  sam = await makeActor('sam-recettes-0261')
  lea = await makeActor('lea-recettes-0261')
  voisin = await makeActor('voisin-recettes-0261')
  const { error } = await admin().from('user_profile').update({ household_id: sam.householdId }).eq('id', lea.userId)
  expect(error, 'Léa doit rejoindre le foyer de Sam').toBeNull()
  proprietaire = await connexion()
  const { rows } = await proprietaire.query(
    `insert into public.food (source, source_code, name) values ('ciqual', $1, 'Crème de test') returning id`,
    [`${PREFIXE}-${unique()}`])
  aliment = rows[0].id
  await amorceLesTables(sam)
  await amorceLesTables(voisin)
})

afterAll(async () => {
  const rendre = (quoi: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${quoi} : ${error.message}`)
  }
  rendre('les recettes', (await admin().from('recipe').delete().like('title', `${PREFIXE} %`)).error)
  for (const a of [sam, lea, voisin])
    rendre(`le compte ${a.email}`, (await admin().auth.admin.deleteUser(a.userId)).error)
  rendre('les foyers', (await admin().from('household').delete()
    .in('id', [sam.householdId, lea.householdId, voisin.householdId])).error)
  await proprietaire.query('delete from public.food where id = $1', [aliment])
  await proprietaire.end()
})

describe('le foyer lit ses lignes, et seulement les siennes', () => {
  it.each(TABLES)('%s : Léa lit les lignes du foyer de Sam, le voisin ne les lit pas', async table => {
    const deLea = await lea.client.from(table).select('household_id')
    expect(deLea.error).toBeNull()
    expect(deLea.data!.length).toBeGreaterThan(0)
    expect(deLea.data!.every(l => l.household_id === sam.householdId)).toBe(true)

    const duVoisin = await voisin.client.from(table).select('household_id')
    expect(duVoisin.error).toBeNull()
    expect(duVoisin.data!.length).toBeGreaterThan(0)
    expect(duVoisin.data!.every(l => l.household_id === voisin.householdId)).toBe(true)
  })
})

describe("aucun client n'écrit en direct", () => {
  const lignes: Record<(typeof TABLES)[number], () => Record<string, unknown>> = {
    recipe_preference: () => ({ household_id: sam.householdId, recipe_id: crypto.randomUUID(), kind: 'never' }),
    household_recipe_override: () => ({
      household_id: sam.householdId, catalogue_recipe_id: crypto.randomUUID(), recipe_id: crypto.randomUUID(),
    }),
    household_container_weight: () => ({ household_id: sam.householdId, food_id: aliment, container: 'jar', grams: 1 }),
    cook_quota: () => ({ household_id: sam.householdId, month: '2026-12-01', kind: 'invent' }),
  }

  it.each(TABLES)('%s : ni insertion, ni modification, ni suppression (42501)', async table => {
    const insertion = await sam.client.from(table).insert(lignes[table]())
    expect(insertion.error?.code).toBe('42501')
    const modification = await sam.client.from(table).update({ household_id: sam.householdId })
      .eq('household_id', sam.householdId)
    expect(modification.error?.code).toBe('42501')
    const suppression = await sam.client.from(table).delete().eq('household_id', sam.householdId)
    expect(suppression.error?.code).toBe('42501')
  })

  it('le compteur du mois ne bouge pas sous un client', async () => {
    const { error } = await sam.client.from('cook_quota').update({ used: 0 }).eq('household_id', sam.householdId)
    expect(error?.code).toBe('42501')
    const { rows } = await proprietaire.query(
      'select used from public.cook_quota where household_id = $1', [sam.householdId])
    expect(rows).toEqual([{ used: 3 }])
  })
})

describe('les tables ne prennent que leurs valeurs', () => {
  it("une copie du foyer ne remplace qu'une recette du catalogue (23505)", async () => {
    const copie = await recetteDe(sam)
    const [premier, second] = [await recetteDuCatalogue(), await recetteDuCatalogue()]
    const ecris = (catalogue: string) => proprietaire.query(
      `insert into public.household_recipe_override (household_id, catalogue_recipe_id, recipe_id) values ($1, $2, $3)`,
      [sam.householdId, catalogue, copie.id])
    await ecris(premier.id)
    await expect(ecris(second.id)).rejects.toMatchObject({ code: '23505' })
  })

  it.each([
    ['une copie d\'un autre foyer', 'voisin', 'catalogue'],
    ['une recette du catalogue à la place de la copie', 'catalogue', 'catalogue'],
    ['une recette du foyer à la place du catalogue', 'sam', 'sam'],
  ])('une copie du foyer refuse %s (23514)', async (_cas, copie, remplacee) => {
    const recette = async (de: string) =>
      de === 'catalogue' ? recetteDuCatalogue() : recetteDe(de === 'sam' ? sam : voisin)
    const [laCopie, laRemplacee] = [await recette(copie), await recette(remplacee)]
    await expect(proprietaire.query(
      `insert into public.household_recipe_override (household_id, catalogue_recipe_id, recipe_id) values ($1, $2, $3)`,
      [sam.householdId, laRemplacee.id, laCopie.id])).rejects.toMatchObject({ code: '23514' })
  })

  it('une copie qui change de recette remplacée reste gardée (23514)', async () => {
    const [catalogue, copie, autre] = [await recetteDuCatalogue(), await recetteDe(sam), await recetteDe(sam)]
    await proprietaire.query(
      `insert into public.household_recipe_override (household_id, catalogue_recipe_id, recipe_id) values ($1, $2, $3)`,
      [sam.householdId, catalogue.id, copie.id])
    await expect(proprietaire.query(
      'update public.household_recipe_override set catalogue_recipe_id = $1 where recipe_id = $2',
      [autre.id, copie.id])).rejects.toMatchObject({ code: '23514' })
  })

  it.each([
    ['0 g', 'pot', 0, '23514'],
    ['plus de 5 kg', 'pot', 5000.5, '23514'],
    ['un contenant inconnu', 'tube', 100, '23514'],
  ])('un poids de contenant refuse %s', async (_cas, container, grams, code) => {
    await expect(proprietaire.query(
      `insert into public.household_container_weight (household_id, food_id, container, grams) values ($1, $2, $3, $4)`,
      [lea.householdId, aliment, container, grams])).rejects.toMatchObject({ code })
  })

  it("un poids de contenant accepte 5 kg et refuse un aliment hors du référentiel (23503)", async () => {
    await proprietaire.query(
      `insert into public.household_container_weight (household_id, food_id, container, grams) values ($1, $2, 'can', 5000)`,
      [lea.householdId, aliment])
    await expect(proprietaire.query(
      `insert into public.household_container_weight (household_id, food_id, container, grams) values ($1, $2, 'can', 10)`,
      [lea.householdId, crypto.randomUUID()])).rejects.toMatchObject({ code: '23503' })
  })

  it.each([
    ['un mois qui ne commence pas le 1er', "'2026-11-02'", 0],
    ['un compteur négatif', "'2026-11-01'", -1],
    ['un mois infini', "'infinity'", 0],
  ])('le compteur refuse %s (23514)', async (_cas, mois, used) => {
    await expect(proprietaire.query(
      `insert into public.cook_quota (household_id, month, kind, used) values ($1, ${mois}, 'ticket', $2)`,
      [lea.householdId, used])).rejects.toMatchObject({ code: '23514' })
  })
})

describe('« On aime » et « Plus jamais » ne passent que par la fonction', () => {
  it('sans ligne, la version attendue est 0 ; la fonction pose la sorte, la version et la personne', async () => {
    const recette = await recetteDe(sam)
    expect(await prefere(sam, recette.id, 'like', 0)).toEqual({ status: 'ok', kind: 'like', version: 1 })
    expect(await preference(sam.householdId, recette.id)).toEqual({ kind: 'like', version: 1, set_by: sam.userId })

    expect(await prefere(lea, recette.id, 'never', 1)).toEqual({ status: 'ok', kind: 'never', version: 2 })
    expect(await preference(sam.householdId, recette.id)).toEqual({ kind: 'never', version: 2, set_by: lea.userId })
  })

  it('une version périmée ne change rien et rend la version courante', async () => {
    const recette = await recetteDe(sam)
    await prefere(sam, recette.id, 'like', 0)
    expect(await prefere(lea, recette.id, 'never', 0)).toEqual({ status: 'version_perimee', kind: 'like', version: 1 })
    expect(await preference(sam.householdId, recette.id)).toEqual({ kind: 'like', version: 1, set_by: sam.userId })
  })

  it("redemander ce qui est déjà posé est un rejeu : rien ne change, même avec l'ancienne version", async () => {
    const recette = await recetteDe(sam)
    await prefere(sam, recette.id, 'like', 0)
    expect(await prefere(sam, recette.id, 'like', 0)).toEqual({ status: 'ok', kind: 'like', version: 1 })
    expect(await preference(sam.householdId, recette.id)).toEqual({ kind: 'like', version: 1, set_by: sam.userId })
  })

  it('une sorte nulle retire la ligne et la version attendue redevient 0', async () => {
    const recette = await recetteDe(sam)
    await prefere(sam, recette.id, 'never', 0)
    expect(await prefere(sam, recette.id, null, 1)).toEqual({ status: 'ok', kind: null, version: 0 })
    expect(await preference(sam.householdId, recette.id)).toBeNull()
    expect(await prefere(sam, recette.id, null, 0)).toEqual({ status: 'ok', kind: null, version: 0 })
    expect(await prefere(sam, recette.id, 'like', 0)).toEqual({ status: 'ok', kind: 'like', version: 1 })
  })

  it('une recette du catalogue se préfère comme une recette du foyer', async () => {
    const catalogue = await recetteDuCatalogue()
    expect(await prefere(lea, catalogue.id, 'never', 0)).toEqual({ status: 'ok', kind: 'never', version: 1 })
    expect(await preference(sam.householdId, catalogue.id)).toEqual({ kind: 'never', version: 1, set_by: lea.userId })
  })

  it("une recette d'un autre foyer, même publique, répond comme une recette inconnue", async () => {
    const privee = await recetteDe(voisin)
    const publique = await recetteDe(voisin, { visibility: 'publique' })
    const inconnue = await prefere(sam, crypto.randomUUID(), 'like', 0)
    expect(inconnue).toEqual({ status: 'recette_introuvable' })
    expect(await prefere(sam, privee.id, 'like', 0)).toEqual(inconnue)
    expect(await prefere(sam, publique.id, 'like', 0)).toEqual(inconnue)
    expect(await preference(sam.householdId, publique.id)).toBeNull()
  })

  it.each([
    ['une sorte inconnue', 'adore', 0],
    ['une version absente', 'like', null],
    ['une version négative', 'like', -1],
  ])('%s : parametre_invalide', async (_cas, kind, version) => {
    const recette = await recetteDe(sam)
    expect(await prefere(sam, recette.id, kind, version)).toEqual({ status: 'parametre_invalide' })
    expect(await preference(sam.householdId, recette.id)).toBeNull()
  })

  it('une personne sans foyer : aucun_foyer', async () => {
    const orphelin = await makeOrphan()
    const catalogue = await recetteDuCatalogue()
    const { data, error } = await orphelin.client.rpc('cuisiner_prefere_une_recette', {
      p_recipe: catalogue.id, p_kind: 'like', p_version: 0,
    })
    await admin().auth.admin.deleteUser(orphelin.userId)
    expect(error).toBeNull()
    expect(data).toEqual({ status: 'aucun_foyer' })
  })

  it('deux membres sur la même version : le second attend le premier, puis apprend que la version a changé', async () => {
    const recette = await recetteDe(sam)
    const [premier, second] = [await connexion(), await connexion()]
    try {
      await commeLui(premier, sam.userId)
      await commeLui(second, lea.userId)
      await premier.query(`select public.cuisiner_prefere_une_recette($1, 'like', 0)`, [recette.id])
      const attente = suivie(second.query(
        `select public.cuisiner_prefere_une_recette($1, 'never', 0) as r`, [recette.id]))
      await attends(300)
      expect(attente.fini, 'le second doit attendre le verrou du foyer').toBe(false)
      await premier.query('commit')
      const { rows } = await attente.p
      await second.query('commit')
      expect(rows[0].r).toEqual({ status: 'version_perimee', kind: 'like', version: 1 })
    } finally {
      await Promise.all([premier.end(), second.end()])
    }
    expect(await preference(sam.householdId, recette.id)).toEqual({ kind: 'like', version: 1, set_by: sam.userId })
  })
})

describe("l'export du foyer", () => {
  it('porte les quatre tables, avec les lignes du foyer seulement', async () => {
    const { data, error } = await lea.client.rpc('export_my_data')
    expect(error).toBeNull()
    for (const cle of ['recipe_preferences', 'household_recipe_overrides', 'household_container_weights', 'cook_quotas']) {
      expect(data[cle].length, cle).toBeGreaterThan(0)
      expect(data[cle].every((l: { household_id: string }) => l.household_id === sam.householdId), cle).toBe(true)
    }
  })
})
