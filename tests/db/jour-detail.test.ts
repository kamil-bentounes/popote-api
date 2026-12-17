/**
 * Le détail d'un jour (migration 0456, plan Semaine et Frigo W10 ; spec § 6 ; A-7, D13).
 *
 * `public.jour_detail(personne, jour)` rend, pour soi ou pour l'autre membre du foyer, les trois blocs du jour (midi,
 * soir, le reste), chaque ligne avec sa provenance, sa saisie et ce qui s'y change, et les jauges contre l'objectif
 * valable ce jour-là. A-7 : chaque ligne d'une saisie garde la quantité dite et une version.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée
 * (`popote.maintenant`) : le vendredi 20 novembre 2026 à 21 h (Paris).
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion, reculeLArrivee } from './helpers/pg'

const MAINTENANT = '2026-11-20T21:00:00+01:00'
const AUJOURDHUI = '2026-11-20'
const HIER = '2026-11-19'
const DEMAIN = '2026-11-21'

let c: pg.Client
let sam: Actor
let voisine: Actor
let lea: string

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `jour-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  const profil = { id: u!.user.id, household_id: foyer.householdId, display_name: prenom }
  expect((await db.from('user_profile').insert(profil)).error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('jour-sam')
  voisine = await makeActor('jour-voisine')
  lea = await unMembre(sam, 'Léa')
  await reculeLArrivee(c, sam.userId, voisine.userId, lea)
})
afterAll(async () => {
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string }

async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {}) {
  await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await c.query('set local role authenticated')
  const { rows: [{ r }] } = await c.query(sql, valeurs)
  await c.query('reset role')
  return r as T
}

const jour = (personne: string, day: string, appel: Appel = {}) =>
  comme('select public.jour_detail($1, $2) as r', [personne, day], appel)

type Part = { id: string, version: number }
async function unePart(label: string, kcal: number, protein: number, foyer = sam.householdId) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, due_on, cooked_on)
    values ($1, $2, 300, $3, $4, 3, 40, 22, '2026-11-23', '2026-11-19')
    returning id, version`, [foyer, label, kcal, protein])
  return p as Part
}

async function uneCase(personne: string, day: string, meal: string,
  { state = 'prevu', part = null as Part | null, away = false } = {}) {
  const { rows: [s] } = await c.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, portion_id, away, eaten_at)
    values ($1, $2, $3, $4, $5, $6, $7, case when $5 = 'mange' then $3::date + time '12:00' end)
    returning id`, [sam.householdId, personne, day, meal, state, part?.id ?? null, away])
  if (part) {
    part.version = (await c.query('select version from public.portion where id = $1', [part.id])).rows[0].version
  }
  return s.id as string
}

/** Un extra écrit par l'ancienne appli : sans saisie. */
async function unExtra(slot: string, label: string, kcal: number, protein: number,
  { grams = null as number | null, aliment = null as string | null, at = MAINTENANT } = {}) {
  const { rows: [x] } = await c.query(`insert into public.meal_extra
      (household_id, meal_slot_id, label, grams, kcal, protein_g, aliment_id, created_at)
    values ($1, $2, $3, $4, $5, $6, $7, $8) returning id`,
  [sam.householdId, slot, label, grams, kcal, protein, aliment, at])
  return x.id as string
}

/**
 * Une saisie de plusieurs aliments dits d'un coup, écrite à la main : leurs extras naissent dans la même transaction
 * (même `created_at`), leurs identifiants à rebours de l'ordre dit, ce que le hasard des uuid donne une fois sur deux.
 */
async function uneSaisie(slot: string, day: string, meal: string, labels: string[]) {
  const entry = randomUUID()
  await c.query(`insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)
    values ($1, $2, $3, $4, $5, 'meal', true, $6)`,
  [entry, sam.householdId, sam.userId, day, meal, '\\x' + 'ab'.repeat(32)])
  for (const [rang, label] of labels.entries()) {
    const extra = `${String(labels.length - rang).padStart(8, '0')}-0000-4000-8000-000000000000`
    await c.query(`insert into public.meal_extra (id, household_id, meal_slot_id, label, kcal, created_at)
      values ($1, $2, $3, $4, 0, $5)`, [extra, sam.householdId, slot, label, MAINTENANT])
    await c.query('insert into public.meal_entry_line (entry_id, extra_id, item_index) values ($1, $2, $3)',
      [entry, extra, rang])
  }
}

async function unAliment(label: string, unite = 'pot', uniteG = 150) {
  const { rows: [a] } = await c.query(`insert into public.aliment (household_id, label, kcal_100g, protein_100g,
      unite, unite_g) values ($1, $2, 80, 10, $3, $4) returning id`, [sam.householdId, label, unite, uniteG])
  return a.id as string
}

async function objectifDepuis(personne: string, kcal: number, protein: number, validFrom: string) {
  await c.query(`insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g, carb_g,
      fat_g, valid_from) values ($1, $2, $3, $4, 30, 250, 70, $5)`,
  [personne, sam.householdId, kcal, protein, validFrom])
}

/** Note un repas comme « Aujourd'hui » le note, pour `personne` (soi par défaut). */
async function note(day: string, meal: string, items: unknown[], { personne = sam.userId, ...appel }:
  Appel & { personne?: string } = {}) {
  const r = await comme(`select public.note_un_repas_pour($1, $2, $3, $4, $3, $4, null, $5, null) as r`,
    [personne, randomUUID(), day, meal, JSON.stringify(items)], { qui: personne, ...appel })
  expect(r.status).toBe('ok')
  return r.entry as { id: string, version: number }
}

const prevue = (p: Part) => ({ type: 'planned_dish', portion_id: p.id })
const choisie = (p: Part) => ({ type: 'chosen_portion', portion_id: p.id, portion_version: p.version })
const mange = (aliment: string, amount: number, unit: string) =>
  ({ type: 'food', food_id: aliment, quantity: { amount, unit } })
const libre = (label: string, kcal: number, protein: number, grams: number | null, estimated = true) =>
  ({ type: 'free', label, kcal, protein_g: protein, grams, estimated })

const ligne = (faits: R) => ({ quantity: null, estimated: false, values_unknown: false, entry_id: null,
  line_version: null, editable: false, ...faits })

describe('le détail d\'un jour', () => {
  it('range les lignes en trois blocs, chacune avec sa provenance, et les jauges en font la somme',
    () => dans(async () => {
    const gratin = await unePart('Gratin dauphinois', 600, 40)
    const curry = await unePart('Curry de lentilles', 420, 12)
    const skyr = await unAliment('Skyr')
    await uneCase(sam.userId, AUJOURDHUI, 'dejeuner', { part: gratin })
    const midi = await note(AUJOURDHUI, 'dejeuner', [prevue(gratin)])
    const dessert = await note(AUJOURDHUI, 'dejeuner', [mange(skyr, 2, 'pot')])
    const soir = await note(AUJOURDHUI, 'diner',
      [libre('Soupe', 300, 12, 400), libre('Pain', 150, 5, null, false), choisie(curry)])
    const cafe = await unExtra(await uneCase(sam.userId, AUJOURDHUI, 'petit_dejeuner'), '<b>Café</b> & lait', 40, 2,
      { grams: 250 })
    const collation = await uneCase(sam.userId, AUJOURDHUI, 'collation')
    const yaourt = await unExtra(collation, 'Skyr, 125 g', 100, 12.5,
      { grams: 125, aliment: skyr, at: '2026-11-20T16:30:00+01:00' })
    const pomme = await unExtra(collation, 'Pomme', 52, 0.3, { at: '2026-11-20T16:00:00+01:00' })

    const j = await jour(sam.userId, AUJOURDHUI)

    expect(j).toMatchObject({ person_id: sam.userId, day: AUJOURDHUI, future: false, editable: true, marked: false,
      complete: true, gauges: { energy_kcal: 1902, protein_g: 114, goal: null } })
    expect(j.blocks.lunch.meal).toMatchObject({ person_id: sam.userId, state: 'eaten', needs_noting: false,
      plan: { kind: 'portion', portion_id: gratin.id, label: 'Gratin dauphinois' } })
    const extrasDe = async (entry: string) => (await c.query(
      'select extra_id from public.meal_entry_line where entry_id = $1 order by item_index', [entry])).rows
      .map(r => r.extra_id)
    const [skyrLigne] = await extrasDe(dessert.id)
    expect(j.blocks.lunch.lines).toEqual([
      ligne({ line_id: gratin.id, kind: 'portion', provenance: 'portion', label: 'Gratin dauphinois', kcal: 600,
        protein_g: 40, entry_id: midi.id, line_version: 1, editable: true }),
      ligne({ line_id: skyrLigne, kind: 'food', provenance: 'known_food', label: 'Skyr × 2 pots',
        quantity: { amount: 2, unit: 'pot' }, kcal: 240, protein_g: 30, entry_id: dessert.id, line_version: 1,
        editable: true }),
    ])
    const [soupe, pain, currySoir] = await extrasDe(soir.id)
    expect(j.blocks.dinner.meal).toMatchObject({ state: 'eaten_other', plan: { kind: 'other' } })
    expect(j.blocks.dinner.lines).toEqual([
      ligne({ line_id: soupe, kind: 'free', provenance: 'estimate', label: 'Soupe',
        quantity: { amount: 400, unit: 'g' }, kcal: 300, protein_g: 12, estimated: true, entry_id: soir.id,
        line_version: 1, editable: true }),
      ligne({ line_id: pain, kind: 'free', provenance: 'estimate', label: 'Pain', kcal: 150, protein_g: 5,
        entry_id: soir.id, line_version: 1, editable: true }),
      ligne({ line_id: currySoir, kind: 'portion', provenance: 'portion', label: 'Curry de lentilles', kcal: 420,
        protein_g: 12, entry_id: soir.id, line_version: 1, editable: true }),
    ])
    // Le petit-déjeuner, puis la collation dans l'ordre où elle a été notée ; le libellé tel qu'il a été écrit.
    expect(j.blocks.rest).toEqual({ lines: [
      ligne({ line_id: cafe, kind: 'free', provenance: 'estimate', label: '<b>Café</b> & lait',
        quantity: { amount: 250, unit: 'g' }, kcal: 40, protein_g: 2 }),
      ligne({ line_id: pomme, kind: 'free', provenance: 'estimate', label: 'Pomme', kcal: 52, protein_g: 0.3 }),
      ligne({ line_id: yaourt, kind: 'food', provenance: 'known_food', label: 'Skyr, 125 g',
        quantity: { amount: 125, unit: 'g' }, kcal: 100, protein_g: 12.5 }),
    ] })
  }))

  it('dit l\'état de chaque repas en codes ; un jour à venir n\'a pas de jauges', () => dans(async () => {
    const gratin = await unePart('Gratin dauphinois', 600, 40)
    await uneCase(sam.userId, HIER, 'dejeuner', { part: gratin })
    await uneCase(sam.userId, HIER, 'diner', { away: true })
    await uneCase(sam.userId, DEMAIN, 'diner', { part: gratin })

    const hier = await jour(sam.userId, HIER)
    expect(hier).toMatchObject({ future: false, editable: true, complete: false,
      gauges: { energy_kcal: 0, protein_g: 0, goal: null } })
    expect(hier.blocks.lunch).toEqual({ lines: [], nothing_entry: null,
      meal: expect.objectContaining({ state: 'planned', needs_noting: true, version: 1,
                                      plan: expect.objectContaining({ kind: 'portion', portion_id: gratin.id }) }) })
    expect(hier.blocks.dinner.meal).toMatchObject({ state: 'away', needs_noting: true, plan: null })

    const avantHier = await jour(sam.userId, '2026-11-18')
    expect(avantHier.blocks.lunch.meal).toMatchObject({ state: 'nothing_planned', needs_noting: true, version: 0,
      plan: null })

    const demain = await jour(sam.userId, DEMAIN)
    expect(demain).toMatchObject({ future: true, editable: true, complete: false, marked: false, gauges: null })
    expect(demain.blocks.dinner.meal).toMatchObject({ state: 'planned', needs_noting: false })
    expect(demain.blocks.lunch.meal).toMatchObject({ state: 'nothing_planned', needs_noting: false })
  }))

  it('un repas noté en plusieurs aliments d\'un coup porte le premier dit, quel que soit son identifiant',
    () => dans(async () => {
    const diner = await uneCase(sam.userId, HIER, 'diner', { state: 'mange' })
    await uneSaisie(diner, HIER, 'diner', ['Omelette', 'Yaourt'])

    const hier = await jour(sam.userId, HIER)

    expect(hier.blocks.dinner.meal).toMatchObject({ state: 'eaten_other',
      plan: { kind: 'other', label: 'Omelette' } })
  }))

  it('un jour marqué n\'est pas complet, même noté', () => dans(async () => {
    await uneCase(sam.userId, HIER, 'dejeuner', { state: 'saute' })
    await uneCase(sam.userId, HIER, 'diner', { state: 'saute' })
    expect(await jour(sam.userId, HIER)).toMatchObject({ complete: true, marked: false })
    await c.query('insert into public.day_not_noted (person_id, day, created_at) values ($1, $2, now())',
      [sam.userId, HIER])
    expect(await jour(sam.userId, HIER)).toMatchObject({ complete: false, marked: true })
  }))

  it('au-delà de 7 jours, tout se lit et rien ne se change', () => dans(async () => {
    const skyr = await unAliment('Skyr')
    const loin = '2026-10-31'
    const entree = await note(loin, 'diner', [mange(skyr, 120, 'g')], { at: '2026-10-31T21:00:00+01:00' })

    const j = await jour(sam.userId, loin)

    expect(j).toMatchObject({ future: false, editable: false, gauges: { energy_kcal: 96, protein_g: 12 } })
    expect(j.blocks.dinner.lines).toEqual([expect.objectContaining({ kind: 'food', label: 'Skyr, 120 g',
      quantity: { amount: 120, unit: 'g' }, entry_id: entree.id, line_version: 1, editable: false })])
    expect(j.blocks.dinner.meal).toMatchObject({ state: 'eaten_other', needs_noting: false })
  }))

  it('l\'autre membre : ses repas, ses lignes, ses jauges et son objectif, sans lire ses saisies en direct',
    () => dans(async () => {
      const skyr = await unAliment('Skyr')
      await objectifDepuis(lea, 1900, 110, '2026-11-01T00:00:00+01:00')
      const entree = await note(AUJOURDHUI, 'dejeuner', [mange(skyr, 1, 'pot')], { personne: lea })

      const j = await jour(lea, AUJOURDHUI)

      expect(j).toMatchObject({ person_id: lea, gauges: { energy_kcal: 120, protein_g: 15,
        goal: { energy_kcal: 1900, protein_g: 110 } } })
      expect(j.blocks.lunch.meal).toMatchObject({ person_id: lea, state: 'eaten_other' })
      expect(j.blocks.lunch.lines).toEqual([expect.objectContaining({ kind: 'food', entry_id: entree.id,
        line_version: 1, editable: true })])
      // Ses saisies restent à elle en RLS : seule la fonction les lit pour Sam.
      expect(await comme('select count(*)::int as r from public.meal_entry_line where entry_id = $1', [entree.id]))
        .toBe(0)
    }))

  it('les jauges suivent l\'objectif valable ce jour-là ; un jour d\'avant le premier n\'en a aucun',
    () => dans(async () => {
    await objectifDepuis(sam.userId, 1800, 100, '2026-11-10T00:00:00+01:00')
    await objectifDepuis(sam.userId, 2200, 140, '2026-11-18T00:00:00+01:00')

    expect((await jour(sam.userId, '2026-11-09')).gauges.goal).toBeNull()
    expect((await jour(sam.userId, '2026-11-15')).gauges.goal).toEqual({ energy_kcal: 1800, protein_g: 100 })
    expect((await jour(sam.userId, HIER)).gauges.goal).toEqual({ energy_kcal: 2200, protein_g: 140 })
  }))

  it('rien pour une personne d\'un autre foyer ou inconnue', () => dans(async () => {
    expect(await jour(voisine.userId, AUJOURDHUI)).toBeNull()
    expect(await jour(sam.userId, AUJOURDHUI, { qui: voisine.userId })).toBeNull()
    expect(await jour(randomUUID(), AUJOURDHUI)).toBeNull()
  }))
})

describe('A-7 : la ligne d\'une saisie garde sa quantité et sa version', () => {
  it('chaque ligne écrite les porte, et l\'export de la personne aussi', () => dans(async () => {
    const curry = await unePart('Curry de lentilles', 420, 12)
    const skyr = await unAliment('Skyr')
    const entree = await note(AUJOURDHUI, 'diner',
      [mange(skyr, 2, 'pot'), libre('Soupe', 300, 12, 400), libre('Pain', 150, 5, null), choisie(curry)])

    const { rows } = await c.query(`select extra_id, item_index, estimated, version, amount::float, unit, unit_g::float,
        portion_id
      from public.meal_entry_line where entry_id = $1 order by item_index`, [entree.id])
    expect(rows.map(({ extra_id: _, estimated: __, ...l }) => l)).toEqual([
      { item_index: 0, version: 1, amount: 2, unit: 'pot', unit_g: 150, portion_id: null },
      { item_index: 1, version: 1, amount: 400, unit: 'g', unit_g: 1, portion_id: null },
      { item_index: 2, version: 1, amount: null, unit: null, unit_g: null, portion_id: null },
      { item_index: 3, version: 1, amount: null, unit: null, unit_g: null, portion_id: curry.id },
    ])

    const exportees = rows.map(({ item_index: _, ...l }) => l)
      .sort((a, b) => (a.extra_id < b.extra_id ? -1 : 1))
    const lignesDe = (saisies: R[]) => saisies.find(e => e.id === entree.id)!.lines
    expect(lignesDe((await comme('select public.export_my_data() as r', [])).meal_entries)).toEqual(exportees)
    const { rows: copie } = await c.query(`select x.payload as r from private.export_de_la_personne($1) x
      where x.section = 'meal_entry'`, [sam.userId])
    expect(lignesDe(copie.map(l => l.r))).toEqual(exportees)
  }))
})
