/**
 * Ce que la migration 0260 doit tenir : les colonnes du monde Cuisiner sur les recettes, sans rien refuser à
 * l'appli en ligne, et une version de la fiche que seul le déclencheur écrit.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { admin, makeActor, type Actor } from './helpers/db'

let sam: Actor
let lea: Actor
const unique = () => `${Date.now()}-${Math.random().toString(36).slice(2)}`
const PREFIXE = 'Banc 0260'

async function recetteDuCatalogue() {
  const { data, error } = await admin().from('recipe').insert({
    title: `${PREFIXE} ${unique()}`, origin: 'importee', yield_servings: 4,
    source_url: `https://exemple.test/${unique()}`,
  }).select().single()
  expect(error, "l'amorce a échoué : le test serait vert à vide").toBeNull()
  return data!
}

async function recetteDeSam() {
  const { data, error } = await sam.client.from('recipe').insert({
    title: `${PREFIXE} ${unique()}`, origin: 'manuelle', owner_household_id: sam.householdId, yield_servings: 2,
  }).select().single()
  expect(error).toBeNull()
  return data!
}

async function version(recipeId: string): Promise<number> {
  const { data, error } = await admin().from('recipe').select('version').eq('id', recipeId).single()
  expect(error).toBeNull()
  return data!.version
}

async function etape(recipeId: string, ordinal: number) {
  const { data, error } = await admin().from('recipe_step')
    .insert({ recipe_id: recipeId, ordinal, text: 'Émincer', confidence: 0.5 }).select().single()
  expect(error).toBeNull()
  return data!
}

beforeAll(async () => {
  sam = await makeActor('sam-recettes-0260')
  lea = await makeActor('lea-recettes-0260')
})

afterAll(async () => {
  const rendre = (quoi: string, error: { message: string } | null) => {
    if (error) throw new Error(`le banc n’a pas rendu ${quoi} : ${error.message}`)
  }
  rendre('les recettes', (await admin().from('recipe').delete().like('title', `${PREFIXE} %`)).error)
  for (const a of [sam, lea])
    rendre(`le compte ${a.email}`, (await admin().auth.admin.deleteUser(a.userId)).error)
  rendre('les foyers', (await admin().from('household').delete().in('id', [sam.householdId, lea.householdId])).error)
})

describe("l'appli en ligne écrit comme avant", () => {
  it('une ligne et une étape sans les colonnes neuves passent, nulles ou à leur défaut', async () => {
    const recette = await recetteDeSam()
    expect(recette.servings_origin).toBeNull()

    const ligne = await sam.client.from('recipe_ingredient')
      .insert({ recipe_id: recette.id, ordinal: 1, raw_text: '200 g de farine', qty: 200, unit: 'g' })
      .select('state, container_g').single()
    expect(ligne.error).toBeNull()
    expect(ligne.data).toEqual({ state: null, container_g: null })

    const pas = await sam.client.from('recipe_step')
      .insert({ recipe_id: recette.id, ordinal: 1, text: 'Mélanger', duration_min: 5 })
      .select('scale_rule, chained, needs_check, time_origin, food_id, cut').single()
    expect(pas.error).toBeNull()
    expect(pas.data).toEqual({
      scale_rule: null, chained: false, needs_check: false, time_origin: null, food_id: null, cut: null,
    })
  })
})

describe('les colonnes neuves ne prennent que leurs valeurs', () => {
  it.each([
    ['recipe_ingredient', { state: 'peut-etre' }],
    ['recipe_ingredient', { container_g: 0 }],
    ['recipe_step', { scale_rule: 'cubic' }],
    ['recipe_step', { time_origin: 'guessed' }],
  ])('%s refuse %o', async (table, valeur) => {
    const recette = await recetteDuCatalogue()
    const ligne = table === 'recipe_ingredient'
      ? { recipe_id: recette.id, ordinal: 1, raw_text: 'un pot de crème' }
      : { recipe_id: recette.id, ordinal: 1, text: 'Cuire' }
    const { error } = await admin().from(table).insert({ ...ligne, ...valeur })
    expect(error?.code).toBe('23514')
  })

  it("refuse une origine des parts inconnue et accepte « written » et « assumed »", async () => {
    const recette = await recetteDuCatalogue()
    const refus = await admin().from('recipe').update({ servings_origin: 'guessed' }).eq('id', recette.id)
    expect(refus.error?.code).toBe('23514')
    for (const origine of ['written', 'assumed']) {
      const { error } = await admin().from('recipe').update({ servings_origin: origine }).eq('id', recette.id)
      expect(error).toBeNull()
    }
  })

  it('accepte les valeurs prévues sur une ligne et une étape', async () => {
    const recette = await recetteDuCatalogue()
    const ligne = await admin().from('recipe_ingredient').insert({
      recipe_id: recette.id, ordinal: 1, raw_text: '1 pot de crème', state: 'how_much', container_g: 125,
    })
    expect(ligne.error).toBeNull()
    const pas = await admin().from('recipe_step').insert({
      recipe_id: recette.id, ordinal: 1, text: 'Émincer les oignons', scale_rule: 'sqrt', chained: true,
      needs_check: true, time_origin: 'learned', cut: 'émincé',
    })
    expect(pas.error).toBeNull()
  })

  it("une étape ne désigne qu'un aliment du référentiel", async () => {
    const recette = await recetteDuCatalogue()
    const { error } = await admin().from('recipe_step').insert({
      recipe_id: recette.id, ordinal: 1, text: 'Émincer', food_id: crypto.randomUUID(),
    })
    expect(error?.code).toBe('23503')
  })
})

describe('la version de la fiche', () => {
  it('naît à 1, quoi que le client écrive', async () => {
    const { data, error } = await sam.client.from('recipe').insert({
      title: `${PREFIXE} ${unique()}`, origin: 'manuelle', owner_household_id: sam.householdId, version: 42,
    }).select('version').single()
    expect(error).toBeNull()
    expect(data!.version).toBe(1)
  })

  it('avance de un à chaque modification de la recette, et le client ne la pose pas', async () => {
    const recette = await recetteDeSam()
    await sam.client.from('recipe').update({ title: `${PREFIXE} ${unique()}` }).eq('id', recette.id)
    expect(await version(recette.id)).toBe(2)

    const { error } = await sam.client.from('recipe').update({ version: 99 }).eq('id', recette.id)
    expect(error).toBeNull()
    expect(await version(recette.id)).toBe(3)
  })

  it("avance quand une ligne est ajoutée, corrigée ou retirée", async () => {
    const recette = await recetteDeSam()
    const { data: ligne } = await sam.client.from('recipe_ingredient')
      .insert({ recipe_id: recette.id, ordinal: 1, raw_text: '2 œufs', qty: 2 }).select().single()
    expect(await version(recette.id)).toBe(2)

    await sam.client.from('recipe_ingredient').update({ qty: 3 }).eq('id', ligne!.id)
    expect(await version(recette.id)).toBe(3)

    await sam.client.from('recipe_ingredient').delete().eq('id', ligne!.id)
    expect(await version(recette.id)).toBe(4)
  })

  it("avance d'un pas quand une étape change", async () => {
    const recette = await recetteDuCatalogue()
    const pas = await etape(recette.id, 1)
    expect(await version(recette.id)).toBe(2)

    await admin().from('recipe_step').update({ duration_min: 7 }).eq('id', pas.id)
    expect(await version(recette.id)).toBe(3)
  })

  it("avance quand l'ordre des étapes change", async () => {
    const recette = await recetteDuCatalogue()
    const avant = await etape(recette.id, 1)
    const apres = await etape(recette.id, 2)
    const depart = await version(recette.id)

    const { error } = await admin().from('recipe_step_dependency')
      .insert({ before_id: avant.id, after_id: apres.id })
    expect(error).toBeNull()
    expect(await version(recette.id)).toBe(depart + 1)

    await admin().from('recipe_step_dependency').delete().eq('before_id', avant.id).eq('after_id', apres.id)
    expect(await version(recette.id)).toBe(depart + 2)
  })

  it("avance quand un foyer corrige une ligne peu sûre du catalogue", async () => {
    const recette = await recetteDuCatalogue()
    const { data: ligne } = await admin().from('recipe_ingredient')
      .insert({ recipe_id: recette.id, ordinal: 1, raw_text: 'du sel', confidence: 0.4 }).select().single()
    const depart = await version(recette.id)

    const { error } = await sam.client.from('recipe_ingredient').update({ qty: 1, unit: 'pincée' }).eq('id', ligne!.id)
    expect(error).toBeNull()
    expect(await version(recette.id)).toBe(depart + 1)
  })

  it("ne bouge pas quand un autre foyer tente d'écrire les lignes de la recette", async () => {
    const recette = await recetteDeSam()
    const { data: ligne } = await sam.client.from('recipe_ingredient')
      .insert({ recipe_id: recette.id, ordinal: 1, raw_text: '1 citron', qty: 1 }).select().single()
    const depart = await version(recette.id)

    const correction = await lea.client.from('recipe_ingredient').update({ qty: 9 }).eq('id', ligne!.id).select()
    expect(correction.data).toEqual([])
    const ajout = await lea.client.from('recipe_ingredient')
      .insert({ recipe_id: recette.id, ordinal: 2, raw_text: 'du poivre' })
    expect(ajout.error?.code).toBe('42501')
    expect(await version(recette.id)).toBe(depart)
  })
})
