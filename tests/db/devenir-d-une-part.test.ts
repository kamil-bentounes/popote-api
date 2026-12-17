/**
 * Le devenir d'une part prévue qu'on ne mange pas (plan Semaine et Frigo, W13c ; D20, A-11 ; critères 39, 40, 65).
 * Noter « autre chose » sur un repas qui portait une part du frigo, ou sortie : `part_fate` donné, la part va au frigo
 * (libre, sa date ne change pas, une offre de repas), au congélateur (les règles de « Congeler ») ou à la poubelle ;
 * absent, elle attend sa réponse (`part_fate_pending`), réservée sans limite de jour. Une part congelée n'a pas de
 * question ; une part à jeter est déliée. Le rattrapage « Rien » porte le même devenir ; `public.repond_a_une_part`
 * répond plus tard.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le vendredi 20 novembre 2026 à 10 h (Paris) sauf mention. Les verrous se prouvent entre deux connexions, sur des
 * lignes validées d'un foyer neuf.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-20T10:00:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string
const ouvertes: pg.Client[] = []

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `devenir-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('devenir-sam')
  voisin = await makeActor('devenir-voisin')
  orphelin = (await makeOrphan()).userId
  lea = await unMembre(sam, 'Léa')
})
afterAll(async () => {
  for (const o of ouvertes) await o.end().catch(() => {})
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string | null }

/** Le cas entier dans une transaction annulée : les lignes s'écrivent en propriétaire, les appels en `authenticated`. */
async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {},
  client: pg.Client = c) {
  await client.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [qui === null ? '' : JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await client.query('set local role authenticated')
  const { rows: [{ r }] } = await client.query(sql, valeurs)
  await client.query('reset role')
  return r as T
}

type Part = { location?: 'frigo' | 'congelateur', state?: string, due_on?: string, cooked_on?: string,
  taken_out_on?: string | null, recette?: string | null, foyer?: string }
/** Des lasagnes cuites mercredi, bonnes jusqu'à dimanche : « Au congélateur » leur est offert. */
async function unePart({ location = 'frigo', state = 'au_frais', due_on = '2026-11-22', cooked_on = '2026-11-18',
  taken_out_on = null, recette = null, foyer = sam.householdId }: Part = {}, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       taken_out_on, recipe_id)
    values ($1, 'Lasagnes aux légumes', 400, 480, 31, 4, 40, 20, $2, $3,
            case when $2 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end, $4, $6, $5, $7)
    returning id, dish_id, version`, [foyer, location, state, due_on, taken_out_on, cooked_on, recette])
  return p as { id: string, dish_id: string, version: number }
}

async function uneRecette(freezable: boolean) {
  const { rows: [r] } = await c.query('insert into public.recipe (title, freezable) values ($1, $2) returning id',
    ['Gratin dauphinois', freezable])
  return r.id as string
}

/** Une case prévue qui porte la part ; rend sa version. */
async function uneCase(personne: string, day: string, meal: string, portion: string | null,
  foyer = sam.householdId, client: pg.Client = c) {
  const { rows: [s] } = await client.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, portion_id)
    values ($1, $2, $3, $4, 'prevu', $5) returning version`, [foyer, personne, day, meal, portion])
  return s.version as number
}

async function laCase(personne: string, day: string, meal: string) {
  const { rows } = await c.query(`select state, portion_id from public.meal_slot
    where user_profile_id = $1 and day = $2 and meal = $3`, [personne, day, meal])
  return rows[0] as R | undefined
}

async function laPart(id: string) {
  const { rows: [p] } = await c.query(
    'select state, location, due_on::text, frozen_at is not null as gelee, version from public.portion where id = $1', [id])
  return p as R
}

async function enAttente() {
  const { rows } = await c.query(`select portion_id, person_id, day::text, meal from public.part_fate_pending
    where household_id = $1 order by portion_id`, [sam.householdId])
  return rows
}

async function reservees(at = MAINTENANT) {
  const { rows } = await c.query('select portion_id from private.parts_reservees($1, $2)', [sam.householdId, at])
  return rows.map(r => r.portion_id)
}

const chose = async (at = MAINTENANT) => (await c.query(
  'select private.chose_a_faire_du_foyer($1, $2) as chose', [sam.householdId, at])).rows[0].chose as R | null

const kebab = JSON.stringify([{ type: 'free', label: 'Kebab-frites', kcal: 900, protein_g: 35, grams: null,
  estimated: true }])
const mange = (portion: string) => JSON.stringify([{ type: 'planned_dish', portion_id: portion }])

type Note = Appel & { id?: string, fate?: string | null }
/** Note le repas de `personne` (Léa par défaut) comme Sam, à l'écran de vendredi midi. */
const note = (day: string, meal: string, items: string, { id = randomUUID(), fate = null, ...appel }: Note = {},
  personne = lea) =>
  comme(`select public.note_un_repas_pour($1, $2, $3, $4, '2026-11-20', 'dejeuner', null, $5, $6) as r`,
    [personne, id, day, meal, items, fate], appel)

type Reponse = { portion: string, version: number, fate: string, op?: string }
const repond = ({ portion, version, fate, op = randomUUID() }: Reponse, appel: Appel = {}) =>
  comme('select public.repond_a_une_part($1, $2, $3, $4) as r', [op, portion, version, fate], appel)

const annule = (entry: string, appel: Appel = {}) =>
  comme(`select public.annule_une_saisie($1, 1, '2026-11-20', 'dejeuner') as r`, [entry], appel)

describe('noter « autre chose » sur un repas qui portait une part du frigo', () => {
  it('sans réponse : la part attend, liée à aucune case, réservée au-delà de la règle 2, et la question est posée',
    () => dans(async () => {
      const lasagnes = await unePart()
      await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

      const r = await note('2026-11-17', 'dejeuner', kebab)

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', release_offer: null })
      // Jamais une case `mange` qui porte une part non mangée : le déclencheur la consommerait.
      expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'mange', portion_id: null })
      expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais', location: 'frigo', due_on: '2026-11-22' })
      expect(await enAttente()).toEqual([
        { portion_id: lasagnes.id, person_id: lea, day: '2026-11-17', meal: 'dejeuner' }])
      // Critère 65 : mardi midi est passé depuis plus d'un jour, la règle 2 l'aurait libérée.
      expect(await reservees()).toEqual([lasagnes.id])
      expect(await chose()).toMatchObject({ kind: 'ask_fate', portion_ids: [lasagnes.id], person_id: lea,
        noted: 'eaten_other', freeze: 'check', freeze_refusal: null })
    }))

  it('une part sortie du congélateur attend aussi sa réponse', () => dans(async () => {
    const curry = await unePart({ state: 'decongelee', taken_out_on: '2026-11-19', due_on: '2026-11-21' })
    await uneCase(lea, '2026-11-20', 'dejeuner', curry.id)

    expect(await note('2026-11-20', 'dejeuner', kebab)).toMatchObject({ status: 'ok' })

    expect(await enAttente()).toEqual([expect.objectContaining({ portion_id: curry.id })])
    // Critère 40 : « Au congélateur » est éteint, et dit pourquoi.
    expect(await chose()).toMatchObject({ kind: 'ask_fate', freeze: 'no', freeze_refusal: 'taken_out' })
  }))

  it('« Au frigo » : la part est libre, sa date ne change pas, et le prochain repas vide de Léa est offert',
    () => dans(async () => {
      const lasagnes = await unePart()
      await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

      const r = await note('2026-11-17', 'dejeuner', kebab, { fate: 'fridge' })

      // Léa remplit ses soirs (le réglage par défaut) : vendredi soir est le prochain, encore vide.
      expect(r).toMatchObject({ status: 'ok', release_offer: {
        portion_id: lasagnes.id, day: '2026-11-20', meal: 'dinner', person_id: lea, slot_version: 0 } })
      expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais', location: 'frigo', due_on: '2026-11-22' })
      expect(await enAttente()).toEqual([])
      expect(await reservees()).toEqual([])
    }))

  it('« Au frigo » sans repas vide avant sa date : aucune offre', () => dans(async () => {
    const lasagnes = await unePart({ due_on: '2026-11-21' })
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)
    await uneCase(lea, '2026-11-20', 'diner', null)
    await c.query(`insert into public.meal_extra (household_id, meal_slot_id, label, planifie)
      select household_id, id, 'Resto', true from public.meal_slot
       where user_profile_id = $1 and day = '2026-11-20' and meal = 'diner'`, [lea])

    expect(await note('2026-11-17', 'dejeuner', kebab, { fate: 'fridge' }))
      .toMatchObject({ status: 'ok', release_offer: null })
  }))

  it('« Au congélateur » : la part est congelée pour 90 jours, sans attente', () => dans(async () => {
    const lasagnes = await unePart()
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await note('2026-11-17', 'dejeuner', kebab, { fate: 'freezer' }))
      .toMatchObject({ status: 'ok', release_offer: null })

    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais', location: 'congelateur', gelee: true,
      due_on: '2027-02-18' })
    expect(await enAttente()).toEqual([])
  }))

  it.each([
    ['sortie du congélateur', { state: 'decongelee', taken_out_on: '2026-11-19', due_on: '2026-11-21' }, 'taken_out'],
    ['cuite il y a plus de 2 jours', { cooked_on: '2026-11-15' }, 'freeze_too_late'],
  ] as const)('« Au congélateur » refusé pour une part %s : rien n’est noté', (_, part, reason) => dans(async () => {
    const p = await unePart(part)
    const v = await uneCase(lea, '2026-11-17', 'dejeuner', p.id)
    const entry = randomUUID()

    const r = await note('2026-11-17', 'dejeuner', kebab, { id: entry, fate: 'freezer' })

    expect(r).toMatchObject({ status: 'devenir_non_eligible', parts: [{ portion_id: p.id, reason }] })
    expect(r.today).toBeDefined()
    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'prevu', portion_id: p.id })
    expect((await c.query('select version from public.meal_slot where user_profile_id = $1 and day = $2',
      [lea, '2026-11-17'])).rows[0].version).toBe(v)
    expect((await c.query('select 1 from public.meal_entry where id = $1', [entry])).rowCount).toBe(0)
  }))

  it('« Au congélateur » refusé pour un gratin dont la recette ne se congèle pas', () => dans(async () => {
    const gratin = await unePart({ recette: await uneRecette(false) })
    await uneCase(lea, '2026-11-17', 'dejeuner', gratin.id)

    expect(await note('2026-11-17', 'dejeuner', kebab, { fate: 'freezer' })).toMatchObject({
      status: 'devenir_non_eligible', parts: [{ portion_id: gratin.id, reason: 'not_freezable' }] })
  }))

  it('« À la poubelle » : la part est jetée, et comptée', () => dans(async () => {
    const lasagnes = await unePart()
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await note('2026-11-17', 'dejeuner', kebab, { fate: 'trash' })).toMatchObject({ status: 'ok' })

    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'jetee' })
    expect(await enAttente()).toEqual([])
  }))

  it('une part encore congelée n’a pas de question : déliée, elle reste libre au congélateur', () => dans(async () => {
    const curry = await unePart({ location: 'congelateur', due_on: '2027-01-30' })
    await uneCase(lea, '2026-11-17', 'dejeuner', curry.id)

    expect(await note('2026-11-17', 'dejeuner', kebab)).toMatchObject({ status: 'ok' })

    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'mange', portion_id: null })
    expect(await laPart(curry.id)).toMatchObject({ state: 'au_frais', location: 'congelateur' })
    expect(await enAttente()).toEqual([])
  }))

  it('une part déjà à jeter est déliée : elle est « à jeter » simple, sans question de devenir', () => dans(async () => {
    const lasagnes = await unePart({ due_on: '2026-11-19' })
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await note('2026-11-17', 'dejeuner', kebab)).toMatchObject({ status: 'ok' })

    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'mange', portion_id: null })
    expect(await enAttente()).toEqual([])
    expect(await chose()).toMatchObject({ kind: 'discard', portion_ids: [lasagnes.id] })
  }))

  it('« À la poubelle » d’une part à jeter la jette', () => dans(async () => {
    const lasagnes = await unePart({ due_on: '2026-11-19' })
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await note('2026-11-17', 'dejeuner', kebab, { fate: 'trash' })).toMatchObject({ status: 'ok' })

    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'jetee' })
  }))

  it('manger le plat prévu ne pose aucune question, `part_fate` ou non', () => dans(async () => {
    const lasagnes = await unePart()
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await note('2026-11-17', 'dejeuner', mange(lasagnes.id), { fate: 'trash' }))
      .toMatchObject({ status: 'ok', release_offer: null })

    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'mangee' })
    expect(await enAttente()).toEqual([])
  }))

  it('un `part_fate` hors de fridge, freezer, trash : `donnees_invalides`', () => dans(async () => {
    const lasagnes = await unePart()
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await note('2026-11-17', 'dejeuner', kebab, { fate: 'cave' })).toEqual({ status: 'donnees_invalides' })
  }))

  it('rejouer la même saisie avec le même devenir ne refait rien ; avec un autre, l’identifiant est pris',
    () => dans(async () => {
      const lasagnes = await unePart()
      await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)
      const id = randomUUID()
      expect(await note('2026-11-17', 'dejeuner', kebab, { id, fate: 'fridge' })).toMatchObject({ status: 'ok' })

      expect(await note('2026-11-17', 'dejeuner', kebab, { id, fate: 'fridge' }))
        .toMatchObject({ status: 'ok', replay: true, outcome: 'already_done', release_offer: null })
      expect((await note('2026-11-17', 'dejeuner', kebab, { id, fate: 'trash' })).status)
        .toBe('identifiant_deja_utilise')
      expect((await note('2026-11-17', 'dejeuner', kebab, { id })).status).toBe('identifiant_deja_utilise')
      expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais', location: 'frigo' })
    }))

  it('l’enveloppe de 0286 (sans `part_fate`) note toujours : la part attend', () => dans(async () => {
    const lasagnes = await unePart()
    await uneCase(sam.userId, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await comme(`select public.note_un_repas($1, '2026-11-17', 'dejeuner', '2026-11-20', 'dejeuner', null, $2)
      as r`, [randomUUID(), kebab])).toMatchObject({ status: 'ok' })

    expect(await enAttente()).toEqual([expect.objectContaining({ portion_id: lasagnes.id, person_id: sam.userId })])
  }))
})

describe('la part qui attend, ensuite', () => {
  it('annuler la saisie rend la part à sa case, qui ne l’attend plus', () => dans(async () => {
    const lasagnes = await unePart()
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)
    const r = await note('2026-11-17', 'dejeuner', kebab)

    expect(await annule(r.entry.id)).toMatchObject({ status: 'ok', restored_planned: true })

    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'prevu', portion_id: lasagnes.id })
    expect(await enAttente()).toEqual([])
  }))

  it('mangée ailleurs (le plat du stock), elle n’attend plus', () => dans(async () => {
    const lasagnes = await unePart()
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)
    await note('2026-11-17', 'dejeuner', kebab)
    const stock = JSON.stringify([{ type: 'stock_dish', dish: { label: 'Lasagnes aux légumes', recipe_id: null,
      location: 'frigo', state: 'au_frais' } }])

    expect(await note('2026-11-20', 'dejeuner', stock, {}, sam.userId)).toMatchObject({ status: 'ok' })

    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'mangee' })
    expect(await enAttente()).toEqual([])
  }))

  it('sa date passée, elle n’est plus réservée : « à jeter » simple, la question s’éteint', () => dans(async () => {
    const lasagnes = await unePart()
    await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)
    await note('2026-11-17', 'dejeuner', kebab)

    const lundi = '2026-11-23T10:00:00+01:00'
    expect(await reservees(lundi)).toEqual([])
    expect(await chose(lundi)).toMatchObject({ kind: 'discard', portion_ids: [lasagnes.id] })
  }))
})

describe('annuler la saisie ne rend à sa case qu’une part restée où elle était', () => {
  it('mise « Au congélateur » à la saisie : le repas redevient prévu sans part, et elle reste libre au congélateur',
    () => dans(async () => {
      const soupe = await unePart()
      await uneCase(lea, '2026-11-17', 'dejeuner', soupe.id)
      const r = await note('2026-11-17', 'dejeuner', kebab, { fate: 'freezer' })

      expect(await annule(r.entry.id)).toMatchObject({ status: 'ok', restored_planned: false })

      expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'prevu', portion_id: null })
      expect(await laPart(soupe.id)).toMatchObject({ state: 'au_frais', location: 'congelateur' })
    }))

  it('mise « Au congélateur » plus tard, en réponse à la question : de même', () => dans(async () => {
    const soupe = await unePart()
    await uneCase(lea, '2026-11-17', 'dejeuner', soupe.id)
    const r = await note('2026-11-17', 'dejeuner', kebab)
    const { version } = await laPart(soupe.id)
    expect(await repond({ portion: soupe.id, version, fate: 'freezer' })).toMatchObject({ status: 'ok' })

    expect(await annule(r.entry.id)).toMatchObject({ status: 'ok', restored_planned: false })

    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'prevu', portion_id: null })
    expect(await laPart(soupe.id)).toMatchObject({ location: 'congelateur' })
  }))

  it('un « Rien » rattrapé, la part mise « Au congélateur » : de même', () => dans(async () => {
    const soupe = await unePart()
    const v = await uneCase(lea, '2026-11-17', 'dejeuner', soupe.id)
    expect(await comme('select public.rattrape_un_repas($1, $2, $3, $4, $5, $6, $7) as r',
      [randomUUID(), lea, '2026-11-17', 'lunch', v, 'nothing', 'freezer'])).toMatchObject({ status: 'ok' })
    const { rows: [entry] } = await c.query(
      `select id from public.meal_entry where person_id = $1 and day = '2026-11-17' and kind = 'nothing'`, [lea])

    expect(await annule(entry.id)).toMatchObject({ status: 'ok', restored_planned: false })

    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'prevu', portion_id: null })
    expect(await laPart(soupe.id)).toMatchObject({ location: 'congelateur' })
  }))

  it('une part déjà congelée à la saisie, restée au congélateur, revient à sa case', () => dans(async () => {
    const curry = await unePart({ location: 'congelateur', due_on: '2027-01-30' })
    await uneCase(lea, '2026-11-17', 'dejeuner', curry.id)
    const r = await note('2026-11-17', 'dejeuner', kebab)

    expect(await annule(r.entry.id)).toMatchObject({ status: 'ok', restored_planned: true })

    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'prevu', portion_id: curry.id })
  }))
})

describe('répondre plus tard : `repond_a_une_part`', () => {
  /** Les lasagnes de Léa, mardi midi, notées « autre chose » sans réponse. */
  async function enAttenteDeReponse(part: Part = {}) {
    const p = await unePart(part)
    await uneCase(lea, '2026-11-17', 'dejeuner', p.id)
    expect(await note('2026-11-17', 'dejeuner', kebab)).toMatchObject({ status: 'ok' })
    // Quitter sa case a monté sa version : la question porte celle-ci (`portion_version`).
    return { ...p, version: (await laPart(p.id)).version as number }
  }

  it('« Au frigo » : la part est libre, et le prochain repas vide de Léa est offert, quel que soit qui répond',
    () => dans(async () => {
      const lasagnes = await enAttenteDeReponse()

      const r = await repond({ portion: lasagnes.id, version: lasagnes.version, fate: 'fridge' })

      expect(r).toEqual({ status: 'ok', outcome: 'done', offer: {
        portion_id: lasagnes.id, day: '2026-11-20', meal: 'dinner', person_id: lea, slot_version: 0 } })
      expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais', location: 'frigo', due_on: '2026-11-22',
        version: lasagnes.version })
      expect(await enAttente()).toEqual([])
      expect(await chose()).toBeNull()
    }))

  it('« Au congélateur » : congelée pour 90 jours', () => dans(async () => {
    const lasagnes = await enAttenteDeReponse()

    expect(await repond({ portion: lasagnes.id, version: lasagnes.version, fate: 'freezer' }))
      .toEqual({ status: 'ok', outcome: 'done', offer: null })

    expect(await laPart(lasagnes.id)).toMatchObject({ location: 'congelateur', due_on: '2027-02-18' })
    expect(await enAttente()).toEqual([])
  }))

  it('« Au congélateur » refusé : la raison, la fiche relue, et la part attend toujours', () => dans(async () => {
    const curry = await enAttenteDeReponse({ state: 'decongelee', taken_out_on: '2026-11-19', due_on: '2026-11-21' })

    const r = await repond({ portion: curry.id, version: curry.version, fate: 'freezer' })

    expect(r).toMatchObject({ status: 'part_non_eligible', parts: [{ portion_id: curry.id, reason: 'taken_out' }],
      dish: expect.objectContaining({ dish: expect.objectContaining({ dish_id: curry.dish_id }) }) })
    expect(await enAttente()).toEqual([expect.objectContaining({ portion_id: curry.id })])
  }))

  it('« À la poubelle » : jetée', () => dans(async () => {
    const lasagnes = await enAttenteDeReponse()

    expect(await repond({ portion: lasagnes.id, version: lasagnes.version, fate: 'trash' }, { qui: lea }))
      .toMatchObject({ status: 'ok', outcome: 'done' })

    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'jetee' })
    expect(await enAttente()).toEqual([])
  }))

  it('une autre version, ou une part qui n’attend rien : `parts_changees` avec la fiche relue', () => dans(async () => {
    const lasagnes = await enAttenteDeReponse()
    const libre = await unePart()

    expect(await repond({ portion: lasagnes.id, version: lasagnes.version + 1, fate: 'trash' }))
      .toMatchObject({ status: 'parts_changees', dish: expect.objectContaining({ dish: expect.objectContaining({ dish_id: lasagnes.dish_id }) }) })
    expect(await repond({ portion: libre.id, version: libre.version, fate: 'trash' }))
      .toMatchObject({ status: 'parts_changees' })
    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais' })
    expect(await laPart(libre.id)).toMatchObject({ state: 'au_frais' })
  }))

  it('rejouer la même réponse ne refait rien ; un autre contenu ou un autre auteur : l’identifiant est pris',
    () => dans(async () => {
      const lasagnes = await enAttenteDeReponse()
      const op = randomUUID()
      expect(await repond({ op, portion: lasagnes.id, version: lasagnes.version, fate: 'fridge' }))
        .toMatchObject({ status: 'ok', outcome: 'done' })

      expect(await repond({ op, portion: lasagnes.id, version: lasagnes.version, fate: 'fridge' }))
        .toEqual({ status: 'ok', outcome: 'already_done', offer: null })
      expect(await repond({ op, portion: lasagnes.id, version: lasagnes.version, fate: 'trash' }))
        .toEqual({ status: 'identifiant_deja_utilise' })
      expect(await repond({ op, portion: lasagnes.id, version: lasagnes.version, fate: 'fridge' }, { qui: lea }))
        .toEqual({ status: 'identifiant_deja_utilise' })
      expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais' })
    }))

  it('une part d’un autre foyer ou inconnue : `introuvable`, sans rien écrire', () => dans(async () => {
    const lasagnes = await enAttenteDeReponse()

    expect(await repond({ portion: lasagnes.id, version: lasagnes.version, fate: 'trash' }, { qui: voisin.userId }))
      .toEqual({ status: 'introuvable' })
    expect(await repond({ portion: randomUUID(), version: 1, fate: 'trash' })).toEqual({ status: 'introuvable' })
    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'au_frais' })
  }))

  it('sans foyer, ou sans session : `aucun_foyer` ; un envoi illisible : `donnees_invalides`', () => dans(async () => {
    const lasagnes = await enAttenteDeReponse()
    const envoi = { portion: lasagnes.id, version: lasagnes.version, fate: 'trash' }

    expect(await repond(envoi, { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
    expect(await repond(envoi, { qui: null })).toEqual({ status: 'aucun_foyer' })
    expect(await repond({ ...envoi, fate: 'cave' })).toEqual({ status: 'donnees_invalides' })
    expect(await repond({ ...envoi, version: -1 })).toEqual({ status: 'donnees_invalides' })
  }))
})

describe('rattraper « Rien » avec le devenir de la part prévue', () => {
  type Carte = { version: number, answer?: string, fate?: string | null, op?: string }
  /** Répond, comme Sam, à la carte de mardi midi de Léa. */
  const rattrape = ({ version, answer = 'nothing', fate = null, op = randomUUID() }: Carte) =>
    comme('select public.rattrape_un_repas($1, $2, $3, $4, $5, $6, $7) as r',
      [op, lea, '2026-11-17', 'lunch', version, answer, fate])

  it('« Au frigo » : la part est libre, et le prochain repas vide de Léa est offert', () => dans(async () => {
    const lasagnes = await unePart()
    const v = await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await rattrape({ version: v, fate: 'fridge' })).toMatchObject({ status: 'ok', outcome: 'done',
      release_offer: { portion_id: lasagnes.id, day: '2026-11-20', meal: 'dinner', person_id: lea, slot_version: 0 } })

    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'saute', portion_id: null })
    expect(await enAttente()).toEqual([])
  }))

  it('sans devenir : la part attend sa réponse, sans offre', () => dans(async () => {
    const lasagnes = await unePart()
    const v = await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await rattrape({ version: v })).toMatchObject({ status: 'ok', release_offer: null })

    expect(await enAttente()).toEqual([expect.objectContaining({ portion_id: lasagnes.id, person_id: lea })])
  }))

  it('« Au congélateur » refusé : la raison et la semaine relue, rien d’écrit', () => dans(async () => {
    const curry = await unePart({ state: 'decongelee', taken_out_on: '2026-11-19', due_on: '2026-11-21' })
    const v = await uneCase(lea, '2026-11-17', 'dejeuner', curry.id)

    const r = await rattrape({ version: v, fate: 'freezer' })

    expect(r).toMatchObject({ status: 'part_non_eligible', parts: [{ portion_id: curry.id, reason: 'taken_out' }] })
    expect(r.week).toBeDefined()
    expect(await laCase(lea, '2026-11-17', 'dejeuner')).toEqual({ state: 'prevu', portion_id: curry.id })
    expect((await c.query(`select 1 from public.meal_entry where person_id = $1 and day = '2026-11-17'`, [lea]))
      .rowCount).toBe(0)
  }))

  it.each(['eaten_planned', 'skip'])('un devenir avec « %s » : `donnees_invalides`', answer => dans(async () => {
    const lasagnes = await unePart()
    const v = await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)

    expect(await rattrape({ version: v, answer, fate: 'trash' })).toEqual({ status: 'donnees_invalides' })
  }))

  it('rejouer avec le même devenir ne refait rien ; avec un autre, l’identifiant est pris', () => dans(async () => {
    const lasagnes = await unePart()
    const v = await uneCase(lea, '2026-11-17', 'dejeuner', lasagnes.id)
    const op = randomUUID()
    expect(await rattrape({ op, version: v, fate: 'trash' })).toMatchObject({ status: 'ok', outcome: 'done' })

    expect(await rattrape({ op, version: v, fate: 'trash' }))
      .toMatchObject({ status: 'ok', outcome: 'already_done', release_offer: null })
    expect(await rattrape({ op, version: v, fate: 'fridge' })).toEqual({ status: 'identifiant_deja_utilise' })
    expect(await rattrape({ op, version: v })).toEqual({ status: 'identifiant_deja_utilise' })
    expect(await laPart(lasagnes.id)).toMatchObject({ state: 'jetee' })
  }))
})

describe('les droits', () => {
  it('noter avec un devenir, rattraper avec un devenir et répondre : le seul rôle authenticated ; le cœur, aucun',
    async () => {
      const { rows } = await c.query(`select f.nom, r.rolname
        from pg_roles r
        cross join (values ('public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb, text)'),
                           ('public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text)'),
                           ('public.repond_a_une_part(uuid, uuid, integer, text)'),
                           ('private.decide_du_devenir(uuid, uuid, date, text, text, timestamptz)')) as f (nom)
        where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
          and has_function_privilege(r.rolname, f.nom, 'execute')
        order by f.nom, r.rolname`)
      expect(rows).toEqual([
        { nom: 'public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb, text)',
          rolname: 'authenticated' },
        { nom: 'public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text)', rolname: 'authenticated' },
        { nom: 'public.repond_a_une_part(uuid, uuid, integer, text)', rolname: 'authenticated' },
      ])
    })
})

describe('le devenir, les verrous : jamais 40P01', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('devenir-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  async function ouvre(qui: string) {
    const o = await connexion()
    ouvertes.push(o)
    await o.query('begin')
    await o.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: qui, role: 'authenticated' }), MAINTENANT])
    await o.query('set local role authenticated')
    return o
  }

  it('Sam et Léa répondent ensemble : Léa attend la réponse de Sam, puis voit la part changée', async () => {
    const lasagnes = await unePart({ foyer: s.householdId }, proprio)
    await uneCase(l, '2026-11-17', 'dejeuner', lasagnes.id, s.householdId, proprio)
    const noteDeLea = await ouvre(l)
    expect((await noteDeLea.query(`select public.note_un_repas($1, '2026-11-17', 'dejeuner', '2026-11-20', 'dejeuner',
      null, $2) as r`, [randomUUID(), kebab])).rows[0].r).toMatchObject({ status: 'ok' })
    await noteDeLea.query('commit')
    const { rows: [{ version }] } = await proprio.query('select version from public.portion where id = $1', [lasagnes.id])
    const reponse = (o: pg.Client, fate: string) => o.query('select public.repond_a_une_part($1, $2, $3, $4) as r',
      [randomUUID(), lasagnes.id, version, fate])

    const deSam = await ouvre(s.userId)
    expect((await reponse(deSam, 'trash')).rows[0].r).toMatchObject({ status: 'ok', outcome: 'done' })
    const deLea = await ouvre(l)
    const r = suivie(reponse(deLea, 'freezer'))
    await attends(300)
    expect(r.fini).toBe(false)

    await deSam.query('commit')

    expect((await r.p).rows[0].r).toMatchObject({ status: 'parts_changees' })
    await deLea.query('rollback')
    const { rows: [p] } = await proprio.query('select state from public.portion where id = $1', [lasagnes.id])
    expect(p.state).toBe('jetee')
  })
})
