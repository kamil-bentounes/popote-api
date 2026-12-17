/**
 * Les faits du placement : `public.placement_etat(p_dish)` et `private.donnees_de_placement` (plan Semaine et Frigo,
 * W11b, MS5a ; spec § 5.1, critère 56). Ce que la route donne à `domain.placement.place`, sans rien écrire : les repas
 * vides à remplir (du prochain repas pas encore passé à aujourd'hui + 6, selon le réglage de chacun, « les soirs » sans
 * réglage), les parts bonnes et libres, les membres et leur rang, le curseur des parts neuves.
 *
 * Chaque cas tourne dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée
 * (`popote.maintenant`). « Maintenant » est le dimanche 15 novembre 2026 à 17 h 30 (Paris) : le midi est passé, le
 * soir non.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const MAINTENANT = '2026-11-15T17:30:00+01:00'
const SEPT_SOIRS = ['2026-11-15', '2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20', '2026-11-21']

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('placement-sam')
  voisin = await makeActor('placement-voisin')
  orphelin = (await makeOrphan()).userId
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `placement-lea-${Date.now()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: sam.householdId, display_name: 'Léa' }))
    .error).toBeNull()
  lea = u!.user.id
})
afterAll(async () => { await c.end() })

type Faits = Record<string, any>

/** Les faits tels que la route les lit : `prepare` écrit en propriétaire, puis l'appelant lit, dans la même transaction. */
async function faits(prepare: () => Promise<void> = async () => {},
  { plat = () => null as string | null, appelant = sam.userId as string | null } = {}) {
  await c.query('begin')
  try {
    await prepare()
    await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [appelant === null ? '' : JSON.stringify({ sub: appelant, role: 'authenticated' }), MAINTENANT])
    await c.query('set local role authenticated')
    return (await c.query('select public.placement_etat($1) as faits', [plat()])).rows[0].faits as Faits | null
  } finally {
    await c.query('rollback')
  }
}

type Part = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string, cooked_on?: string,
  created_at?: string, recette?: string | null, pour?: string | null, foyer?: string, plat?: string | null }
async function unePart({ label = 'Lasagnes aux légumes', location = 'frigo', state = 'au_frais', due_on,
  cooked_on = '2026-11-14', created_at = '2026-11-14T19:00:00Z', recette = null, pour = null,
  foyer = sam.householdId, plat = null }: Part) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       created_at, recipe_id, for_user_id, dish_id)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, $6, $7, $8, $9, $10)
    returning id, dish_id, version`, [foyer, label, location, state, due_on, cooked_on, created_at, recette, pour, plat])
  return p as { id: string, dish_id: string, version: number }
}

async function uneRecette(freezable: boolean | null) {
  const { rows: [r] } = await c.query(
    `insert into public.recipe (title, freezable) values ('Lasagnes', $1) returning id`, [freezable])
  return r.id as string
}

async function uneCase(portion: string | null, { day, meal = 'diner', state = 'prevu', away = false,
  personne = sam.userId }: { day: string, meal?: string, state?: string, away?: boolean, personne?: string }) {
  const { rows: [s] } = await c.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, eaten_at, portion_id, away)
    values ($1, $2, $3, $4, $5, case when $5 = 'mange' then timestamptz '2026-11-15T12:00Z' end, $6, $7)
    returning id, version`, [sam.householdId, personne, day, meal, state, portion, away])
  return s as { id: string, version: number }
}

const reglage = (lunch: boolean, dinner: boolean, personne = sam.userId) => c.query(
  `insert into public.meal_fill_setting (person_id, household_id, lunch, dinner) values ($1, $2, $3, $4)`,
  [personne, sam.householdId, lunch, dinner])

const reponduAuPlacement = (at: string) => c.query(
  `insert into public.placement_state (household_id, answered_at) values ($1, $2)`, [sam.householdId, at])

const repasDe = (f: Faits, personne = sam.userId) =>
  f.meals.filter((m: Faits) => m.person_id === personne).map((m: Faits) => `${m.day} ${m.meal}`)
const soirs = (jours: string[]) => jours.map(j => `${j} dinner`)
const partDe = (f: Faits, id: string) => f.portions.find((p: Faits) => p.portion_id === id)

describe('le cadre', () => {
  it("rend le jour, la fin de l'horizon (aujourd'hui + 6) et les membres par rang d'arrivée", async () => {
    const f = (await faits(() => reglage(false, true, lea)))!
    expect(f).toMatchObject({ me: sam.userId, today: '2026-11-15', horizon_end: '2026-11-21' })
    expect(f.people).toEqual([
      { person_id: sam.userId, first_name: 'placement-sam', rank: 1, has_setting: false },
      { person_id: lea, first_name: 'Léa', rank: 2, has_setting: true },
    ])
  })

  it("est nulle sans personne ou sans foyer, et ne lit que le foyer de l'appelant", async () => {
    expect(await faits(async () => {}, { appelant: null })).toBeNull()
    expect(await faits(async () => {}, { appelant: orphelin })).toBeNull()
    const f = (await faits(async () => { await unePart({ due_on: '2026-11-18' }) }, { appelant: voisin.userId }))!
    expect(f.people.map((p: Faits) => p.person_id)).toEqual([voisin.userId])
    expect(f.portions).toEqual([])
    expect(f.meals.every((m: Faits) => m.person_id === voisin.userId)).toBe(true)
  })
})

describe('les repas à remplir', () => {
  it('sans réglage, les soirs de chacun, du soir de ce jour (pas passé) à aujourd’hui + 6, en version 0', async () => {
    const f = (await faits())!
    expect(repasDe(f)).toEqual(soirs(SEPT_SOIRS))
    expect(repasDe(f, lea)).toEqual(soirs(SEPT_SOIRS))
    expect(f.meals.every((m: Faits) => m.slot_version === 0)).toBe(true)
  })

  it('suit le réglage de chacun : les midis à venir (celui de ce jour est passé), ou rien', async () => {
    const f = (await faits(async () => { await reglage(true, true); await reglage(false, false, lea) }))!
    expect(repasDe(f)).toEqual(SEPT_SOIRS.flatMap(j => j === '2026-11-15' ? [`${j} dinner`] : [`${j} lunch`, `${j} dinner`]))
    expect(repasDe(f, lea)).toEqual([])
  })

  it("ne touche jamais un repas prévu, « pas là » ou noté ; une case vidée garde sa version", async () => {
    let videe = { id: '', version: 0 }
    const f = (await faits(async () => {
      const prevue = await unePart({ due_on: '2026-11-19' })
      await uneCase(prevue.id, { day: '2026-11-16' })
      await uneCase(null, { day: '2026-11-17', away: true })
      await uneCase(null, { day: '2026-11-15', state: 'saute' })
      const mangee = await unePart({ due_on: '2026-11-19', state: 'mangee' })
      videe = await uneCase(mangee.id, { day: '2026-11-18' })
    }))!
    expect(repasDe(f)).toEqual(soirs(['2026-11-18', '2026-11-19', '2026-11-20', '2026-11-21']))
    expect(f.meals.find((m: Faits) => m.person_id === sam.userId && m.day === '2026-11-18').slot_version)
      .toBe(videe.version)
  })
})

describe('les parts', () => {
  it('rend les parts bonnes et libres : leur version, leur plat, leur état, leur date, leur ancienneté', async () => {
    let frigo = { id: '', dish_id: '', version: 0 }
    let congelee = { id: '', dish_id: '', version: 0 }
    let sortie = { id: '', dish_id: '', version: 0 }
    const f = (await faits(async () => {
      frigo = await unePart({ due_on: '2026-11-18', pour: lea })
      congelee = await unePart({ label: 'Curry de pois chiches', location: 'congelateur', due_on: '2027-02-01' })
      sortie = await unePart({ label: 'Chili sin carne', state: 'decongelee', due_on: '2026-11-17' })
    }))!
    expect(f.portions).toHaveLength(3)
    expect(partDe(f, frigo.id)).toEqual({
      portion_id: frigo.id, version: frigo.version, dish_id: frigo.dish_id, dish_name: 'Lasagnes aux légumes',
      dish_short_name: 'Lasagnes aux légumes', state: 'fridge', due_on: '2026-11-18', for_person_id: lea,
      age_on: '2026-11-14', freezable: 'check' })
    expect(partDe(f, congelee.id)).toMatchObject({ state: 'freezer', age_on: '2026-11-01', freezable: 'no' })
    expect(partDe(f, sortie.id)).toMatchObject({ state: 'taken_out', for_person_id: null, freezable: 'no' })
  })

  it('dit si une part du frigo se congèle, ou s\'il est trop tard (critère 45)', async () => {
    let oui = '', non = '', tard = ''
    const f = (await faits(async () => {
      oui = (await unePart({ due_on: '2026-11-18', recette: await uneRecette(true) })).id
      non = (await unePart({ label: 'Gratin', due_on: '2026-11-18', recette: await uneRecette(false) })).id
      tard = (await unePart({ label: 'Curry', due_on: '2026-11-17', cooked_on: '2026-11-12',
        recette: await uneRecette(true) })).id
    }))!
    expect([partDe(f, oui).freezable, partDe(f, non).freezable, partDe(f, tard).freezable]).toEqual(['yes', 'no', 'too_late'])
  })

  it("n'entre jamais une part à jeter, réservée, mangée, jetée ou d'un autre foyer", async () => {
    let libre = ''
    const f = (await faits(async () => {
      libre = (await unePart({ due_on: '2026-11-18' })).id
      await unePart({ due_on: '2026-11-15' })
      await uneCase((await unePart({ due_on: '2026-11-18' })).id, { day: '2026-11-16', personne: lea })
      await unePart({ due_on: '2026-11-18', state: 'mangee' })
      await unePart({ due_on: '2026-11-18', state: 'jetee' })
      await unePart({ due_on: '2026-11-18', foyer: voisin.householdId })
    }))!
    expect(f.portions.map((p: Faits) => p.portion_id)).toEqual([libre])
  })

  it("un plat demandé : ses parts seules ; le nom d'un plat est celui de sa plus ancienne part libre", async () => {
    let plat = ''
    let gratin = ''
    const f = (await faits(async () => {
      plat = (await unePart({ label: 'Lasagnes', due_on: '2026-11-18', created_at: '2026-11-14T18:00:00Z' })).dish_id
      await unePart({ label: 'Lasagnes du dimanche', due_on: '2026-11-18', plat })
      gratin = (await unePart({ label: 'Gratin', due_on: '2026-11-18' })).id
    }, { plat: () => plat }))!
    expect(f.portions.map((p: Faits) => [p.dish_id, p.dish_name])).toEqual([[plat, 'Lasagnes'], [plat, 'Lasagnes']])
    expect(partDe(f, gratin)).toBeUndefined()
  })

  it("un plat inconnu ou d'un autre foyer n'a aucune part, sans rien dire de plus", async () => {
    let ailleurs = ''
    const f = (await faits(async () => {
      await unePart({ due_on: '2026-11-18' })
      ailleurs = (await unePart({ due_on: '2026-11-18', foyer: voisin.householdId })).dish_id
    }, { plat: () => ailleurs }))!
    expect(f.portions).toEqual([])
    expect(repasDe(f)).toEqual(soirs(SEPT_SOIRS))
  })
})

describe('le curseur des parts neuves', () => {
  it("est l'instant de la plus récente part neuve, bonne et vivante", async () => {
    const f = (await faits(async () => {
      await unePart({ due_on: '2026-11-18', created_at: '2026-11-14T19:00:00Z' })
      await unePart({ due_on: '2026-11-18', created_at: '2026-11-15T09:00:00Z' })
      await unePart({ due_on: '2026-11-18', created_at: '2026-11-15T10:00:00Z', state: 'mangee' })
      await unePart({ due_on: '2026-11-15', created_at: '2026-11-15T11:00:00Z' })
    }))!
    expect(new Date(f.cursor).toISOString()).toBe('2026-11-15T09:00:00.000Z')
  })

  it('est nul quand tout a eu sa réponse', async () => {
    expect((await faits(async () => {
      await unePart({ due_on: '2026-11-18', created_at: '2026-11-14T19:00:00Z' })
      await reponduAuPlacement('2026-11-15T12:00:00Z')
    }))!.cursor).toBeNull()
  })

  it("est nul quand on place un seul plat : sa réponse ne vaut pas pour les autres parts neuves", async () => {
    let plat = ''
    const f = (await faits(async () => { plat = (await unePart({ due_on: '2026-11-18' })).dish_id }, { plat: () => plat }))!
    expect(f.portions).toHaveLength(1)
    expect(f.cursor).toBeNull()
  })
})
