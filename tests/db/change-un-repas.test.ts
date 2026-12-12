/**
 * Changer un repas de la semaine (plan Semaine et Frigo, W12 ; spec § 5.2). D'abord la liste « Un autre plat » :
 * `public.plats_pour_un_repas` rend les plats qui ont une part libre et bonne pour ce repas, le frigo d'abord, avec la
 * part que le serveur poserait, comme au placement.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le dimanche 15 novembre 2026 à 17 h 30 (Paris) sauf mention. Le midi est donc passé, le soir ne l'est pas.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const MAINTENANT = '2026-11-15T17:30:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('change-un-repas-sam')
  voisin = await makeActor('change-un-repas-voisin')
  orphelin = (await makeOrphan()).userId
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `change-un-repas-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: sam.householdId, display_name: 'Léa' }))
    .error).toBeNull()
  lea = u!.user.id
})
afterAll(async () => {
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string | null }

/** Le cas entier dans une transaction annulée : les lignes s'écrivent en propriétaire, les appels en `authenticated`. */
async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {}) {
  await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [qui === null ? '' : JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await c.query('set local role authenticated')
  const { rows: [{ r }] } = await c.query(sql, valeurs)
  await c.query('reset role')
  return r as T
}

const plats = (day: string, meal: string, personne: string | null = sam.userId, appel: Appel = {}) =>
  comme('select public.plats_pour_un_repas($1, $2, $3) as r', [day, meal, personne], appel)

type Part = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string, for?: string,
  foyer?: string, recipe?: string }
async function unePart({ label = 'Lasagnes aux légumes', location = 'frigo', state = 'au_frais', due_on, for: pour,
  foyer = sam.householdId, recipe }: Part) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       for_user_id, recipe_id)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, '2026-11-14', $6, $7)
    returning id, dish_id`, [foyer, label, location, state, due_on, pour ?? null, recipe ?? null])
  return p as { id: string, dish_id: string }
}

async function prevue(portion: string, day: string, meal = 'diner', personne = sam.userId) {
  await c.query(`insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
    values ($1, $2, $3, $4, 'prevu', $5)`, [sam.householdId, personne, day, meal, portion])
}

const noms = (r: R) => r.choices.map((p: R) => p.dish.short_name)

describe('les plats pour un repas', () => {
  it('rend chaque plat qui a une part libre et bonne, le frigo d’abord, puis le plus pressé, puis par nom', () =>
    dans(async () => {
      const chili = await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })
      const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
      const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-18' })
      const dal = await unePart({ label: 'Dal de lentilles', due_on: '2026-11-19' })
      await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })

      const r = await plats('2026-11-17', 'dinner')

      expect(r.status).toBe('ok')
      expect(noms(r)).toEqual(['Curry de pois chiches', 'Dal de lentilles', 'Gratin dauphinois', 'Chili sin carne'])
      expect(r.choices[0]).toEqual({
        dish: { dish_id: curry.dish_id, short_name: 'Curry de pois chiches', image_id: null }, place: 'fridge',
        portions: 1, urgency: { code: 'days_left', days: 3 }, portion_id: curry.id, due_on: '2026-11-18',
        take_out_on: null, still_frozen: false })
      expect(r.choices[1].portion_id).toBe(dal.id)
      expect(r.choices[2]).toMatchObject({ dish: { dish_id: gratin.dish_id }, portions: 2 })
      expect(r.choices[3]).toMatchObject({ dish: { dish_id: chili.dish_id }, place: 'freezer', portions: 1,
        urgency: { code: 'freezer_until', until: '2027-01-30' }, portion_id: chili.id, take_out_on: '2026-11-16',
        still_frozen: false })
    }))

  it('n’offre ni une part réservée, ni une part à jeter, ni une part qui ne sera plus bonne ce jour-là, ni celle d’un autre foyer', () =>
    dans(async () => {
      const prise = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-19' })
      await prevue(prise.id, '2026-11-16')
      const attente = await unePart({ label: 'Hachis parmentier', due_on: '2026-11-19' })
      await c.query(`insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
        values ($1, $2, $3, '2026-11-14', 'diner', now())`, [attente.id, sam.householdId, sam.userId])
      await unePart({ label: 'Lasagnes aux légumes', due_on: '2026-11-15' })
      await unePart({ label: 'Lasagnes aux légumes', state: 'mangee', due_on: '2026-11-19' })
      await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-17' })
      await unePart({ label: 'Dal de lentilles', due_on: '2026-11-19', foyer: voisin.householdId })
      const bonne = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-18' })

      const r = await plats('2026-11-17', 'lunch')

      expect(r.choices.map((p: R) => p.portion_id)).toEqual([bonne.id])
      expect(r.choices[0].portions).toBe(1)
    }))

  it('choisit la part comme au placement : la sienne, puis celle de personne, puis celle de l’autre ; sortie, frigo, congélateur', () =>
    dans(async () => {
      const deLea = await unePart({ due_on: '2026-11-18', for: lea })
      const dePersonne = await unePart({ due_on: '2026-11-18' })
      const deSam = await unePart({ due_on: '2026-11-19', for: sam.userId })
      const sortie = await unePart({ label: 'Chili sin carne', state: 'decongelee', due_on: '2026-11-17' })
      await unePart({ label: 'Chili sin carne', due_on: '2026-11-17' })
      await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })

      const pourSam = await plats('2026-11-16', 'dinner')
      const pourLea = await plats('2026-11-16', 'dinner', lea)

      expect(pourSam.choices.find((p: R) => p.dish.short_name === 'Lasagnes légumes'))
        .toMatchObject({ portion_id: deSam.id, portions: 3 })
      expect(pourLea.choices.find((p: R) => p.dish.short_name === 'Lasagnes légumes').portion_id).toBe(deLea.id)
      await c.query('delete from public.portion where id = $1', [deLea.id])
      expect((await plats('2026-11-16', 'dinner', lea)).choices
        .find((p: R) => p.dish.short_name === 'Lasagnes légumes').portion_id).toBe(dePersonne.id)
      expect(pourSam.choices.find((p: R) => p.dish.short_name === 'Chili sin carne'))
        .toMatchObject({ portion_id: sortie.id, place: 'fridge', portions: 3, urgency: { code: 'taken_out_today' } })
    }))

  it('une part congelée se sort la veille ; sur le repas de ce soir, elle reste offerte, encore congelée, après une part du frigo', () =>
    dans(async () => {
      const congelee = await unePart({ location: 'congelateur', due_on: '2027-01-30', for: sam.userId })
      const auFrais = await unePart({ due_on: '2026-11-18', for: lea })
      const chili = await unePart({ label: 'Chili sin carne', location: 'congelateur', due_on: '2027-01-30' })

      const ceSoir = await plats('2026-11-15', 'dinner')
      const demainMidi = await plats('2026-11-16', 'lunch')

      expect(ceSoir.choices.map((p: R) => [p.portion_id, p.take_out_on, p.still_frozen])).toEqual([
        [auFrais.id, null, false], [chili.id, null, true]])
      expect(demainMidi.choices.find((p: R) => p.dish.short_name === 'Lasagnes légumes'))
        .toMatchObject({ portion_id: congelee.id, place: 'freezer', take_out_on: '2026-11-15', still_frozen: false })
    }))

  it('montre la photo de la recette de la part choisie', () => dans(async () => {
    // La photo vient d'ordinaire de la page de la recette ; ici, posée telle quelle, sans son déclencheur.
    await c.query('set local session_replication_role = replica')
    const { rows: [{ id: recette }] } = await c.query(`insert into public.recipe (title, freezable, image_url)
      values ('Lasagnes', true, 'https://exemple.test/lasagnes.jpg') returning id`)
    await c.query('set local session_replication_role = origin')
    await unePart({ due_on: '2026-11-18', recipe: recette })

    expect((await plats('2026-11-16', 'dinner')).choices[0].dish.image_id).toBe(recette)
  }))

  it('vaut pour un membre du foyer, et pour soi sans personne donnée', () => dans(async () => {
    const part = await unePart({ due_on: '2026-11-18', for: lea })

    expect((await plats('2026-11-16', 'dinner', null, { qui: lea })).choices[0].portion_id).toBe(part.id)
    expect((await plats('2026-11-16', 'dinner', lea)).choices[0].portion_id).toBe(part.id)
    expect((await plats('2026-11-16', 'dinner', null)).choices).toHaveLength(1)
  }))

  it('rend une liste vide quand rien ne se pose', () => dans(async () => {
    expect(await plats('2026-11-16', 'dinner')).toEqual({ status: 'ok', choices: [] })
  }))

  it.each([
    ['un repas passé', '2026-11-15', 'lunch'],
    ['un jour passé', '2026-11-14', 'dinner'],
    ['au-delà de la semaine', '2026-11-22', 'lunch'],
    ['un repas qui n’est ni le midi ni le soir', '2026-11-16', 'diner'],
  ])('refuse %s : cible_impossible', (_cas, day, meal) => dans(async () => {
    await unePart({ due_on: '2026-11-19' })

    expect(await plats(day, meal)).toEqual({ status: 'cible_impossible' })
  }))

  it('ouvre le dernier jour de la semaine et le soir jusqu’à minuit', () => dans(async () => {
    await unePart({ location: 'congelateur', due_on: '2027-01-30' })

    expect((await plats('2026-11-21', 'dinner')).choices).toHaveLength(1)
    expect((await plats('2026-11-15', 'dinner', sam.userId, { at: '2026-11-15T23:59:00+01:00' })).status).toBe('ok')
  }))

  it('rend introuvable une personne d’un autre foyer ou inconnue, sans rien dire de ses plats', () => dans(async () => {
    await unePart({ due_on: '2026-11-19', foyer: voisin.householdId })

    expect(await plats('2026-11-16', 'dinner', voisin.userId)).toEqual({ status: 'introuvable' })
    expect(await plats('2026-11-16', 'dinner', randomUUID())).toEqual({ status: 'introuvable' })
  }))

  it('rend aucun_foyer sans foyer ou sans personne connectée', () => dans(async () => {
    expect(await plats('2026-11-16', 'dinner', null, { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
    expect(await plats('2026-11-16', 'dinner', null, { qui: null })).toEqual({ status: 'aucun_foyer' })
  }))

  it('est fermée à anon et la fonction privée à tout rôle applicatif', async () => {
    const { rows } = await c.query(`select r.rolname,
        has_function_privilege(r.rolname, 'public.plats_pour_un_repas(date, text, uuid)', 'execute') as publique,
        has_function_privilege(r.rolname,
          'private.plats_pour_un_repas(uuid, uuid, date, text, timestamptz)', 'execute') as privee
      from pg_roles r where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
      order by r.rolname`)
    expect(rows).toEqual([
      { rolname: 'anon', publique: false, privee: false },
      { rolname: 'authenticated', publique: true, privee: false },
      { rolname: 'popote_api', publique: false, privee: false },
      { rolname: 'popote_internal', publique: false, privee: false },
      { rolname: 'service_role', publique: false, privee: false },
    ])
  })
})
