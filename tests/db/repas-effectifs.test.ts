/**
 * Les repas tels que la semaine les montre (plan Semaine et Frigo, W7a, MS4a1 ; spec § 4.4, § 4.5, § 5.1 à § 5.3).
 *
 * Une ligne par personne, jour et repas (midi, soir), la case existât-elle ou non ; l'état d'après le cycle de vie
 * d'une part prévue ; « à noter » quand le repas est passé (midi à 15 h, soir à minuit, Paris) sans être noté. Le
 * rattrapage et les repas à remplir s'en déduisent. Les fonctions reçoivent l'instant : aucun cas ne dépend de l'horloge.
 *
 * Chaque cas tourne dans une transaction annulée. « Maintenant » est le mercredi 18 novembre 2026 à 20 h (Paris).
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion, reculeLArrivee } from './helpers/pg'

const MAINTENANT = '2026-11-18T20:00:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('effectifs-sam')
  voisin = await makeActor('effectifs-voisin')
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `effectifs-lea-${Date.now()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: sam.householdId, display_name: 'Léa' }))
    .error).toBeNull()
  lea = u!.user.id
  await reculeLArrivee(c, sam.userId, voisin.userId, lea)
})
afterAll(async () => { await c.end() })

async function annule(f: () => Promise<void>) {
  await c.query('begin')
  try { await f() } finally { await c.query('rollback') }
}

type Part = { location?: 'frigo' | 'congelateur', state?: string, due_on: string }
async function unePart({ location = 'frigo', state = 'au_frais', due_on }: Part) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on)
    values ($1, 'Lasagnes', 400, 480, 31, 4, 40, 20, $2, $3, case when $2 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $4)
    returning id`, [sam.householdId, location, state, due_on])
  return p.id as string
}

type Case = { day: string, meal?: string, state?: string, away?: boolean, catchup_skipped?: boolean, personne?: string,
  set_by?: string }
async function uneCase(portion: string | null, { day, meal = 'diner', state = 'prevu', away = false,
  catchup_skipped = false, personne, set_by }: Case) {
  const { rows: [s] } = await c.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, eaten_at, portion_id, away, catchup_skipped, set_by)
    values ($1, $2, $3, $4, $5, case when $5 = 'mange' then timestamptz '2026-11-16T19:00Z' end, $6, $7, $8, $9)
    returning id`, [sam.householdId, personne ?? sam.userId, day, meal, state, portion, away, catchup_skipped, set_by ?? null])
  return s.id as string
}

async function unExtra(slot: string, label: string, planifie: boolean) {
  await c.query(`insert into public.meal_extra (household_id, meal_slot_id, label, kcal, planifie)
    values ($1, $2, $3, 0, $4)`, [sam.householdId, slot, label, planifie])
}

type Repas = { person_id: string, day: string, meal: string, slot_id: string | null, version: number, state: string,
  plan_kind: string | null, portion_id: string | null, other_label: string | null, set_by: string | null,
  skipped: boolean, passed: boolean, needs_noting: boolean }
const effectifs = async (from: string, to: string, instant = MAINTENANT, foyer = sam.householdId) => (await c.query(
  `select person_id, day::text, meal, slot_id, version, state, plan_kind, portion_id, other_label, set_by, skipped, passed,
          needs_noting
     from private.repas_effectifs($1, $2, $3, $4) order by day, meal, person_id`,
  [foyer, from, to, instant])).rows as Repas[]
const leRepas = async (day: string, meal = 'diner', instant = MAINTENANT, personne = sam.userId) =>
  (await effectifs(day, day, instant)).find(r => r.meal === meal && r.person_id === personne)!

const aRattraper = async (instant = MAINTENANT, personne = sam.userId) => (await c.query(
  `select day::text, meal, slot_id, version, state, plan_kind, portion_id, other_label
     from private.repas_a_rattraper($1, $2)`, [personne, instant])).rows
const vides = async (from: string, days: number, instant = MAINTENANT, personne = sam.userId) => (await c.query(
  'select day::text, meal, slot_id, version from private.repas_vides($1, $2, $3, $4)', [personne, from, days, instant]))
  .rows.map(r => `${r.day} ${r.meal}`)

describe('une ligne par personne, jour et repas', () => {
  it('sans aucune case : deux personnes × trois jours × (midi, soir), rien de prévu, version 0', async () => {
    const lignes = await effectifs('2026-11-20', '2026-11-22')
    expect(lignes).toHaveLength(12)
    expect(new Set(lignes.map(r => r.person_id))).toEqual(new Set([sam.userId, lea]))
    expect(new Set(lignes.map(r => r.meal))).toEqual(new Set(['dejeuner', 'diner']))
    expect(new Set(lignes.map(r => r.day))).toEqual(new Set(['2026-11-20', '2026-11-21', '2026-11-22']))
    for (const r of lignes) {
      expect(r).toMatchObject({ slot_id: null, version: 0, state: 'nothing_planned', plan_kind: null, portion_id: null,
        other_label: null, set_by: null, skipped: false, passed: false, needs_noting: false })
    }
  })

  it('la case existante donne son identifiant, sa version et qui l’a remplie', () => annule(async () => {
    const slot = await uneCase(await unePart({ due_on: '2026-11-22' }), { day: '2026-11-20', set_by: lea })
    await unExtra(slot, 'Pain', false)
    expect(await leRepas('2026-11-20')).toMatchObject({ slot_id: slot, version: 2, set_by: lea, state: 'planned' })
  }))

  it('ni le petit-déjeuner, ni la collation, ni les personnes d’un autre foyer', () => annule(async () => {
    await uneCase(null, { day: '2026-11-20', meal: 'petit_dejeuner', state: 'saute' })
    await uneCase(null, { day: '2026-11-20', meal: 'collation', state: 'saute' })
    const lignes = await effectifs('2026-11-20', '2026-11-20')
    expect(lignes.map(r => r.meal).sort()).toEqual(['dejeuner', 'dejeuner', 'diner', 'diner'])
    expect(lignes.every(r => r.state === 'nothing_planned')).toBe(true)
    expect((await effectifs('2026-11-20', '2026-11-20', MAINTENANT, voisin.householdId)).map(r => r.person_id))
      .toEqual([voisin.userId, voisin.userId])
  }))

  it('un foyer d’une personne : deux lignes par jour', async () => {
    expect(await effectifs('2026-11-20', '2026-11-21', MAINTENANT, voisin.householdId)).toHaveLength(4)
  })

  it('une période vide (du après le au) ne rend rien', async () => {
    expect(await effectifs('2026-11-21', '2026-11-20')).toEqual([])
  })
})

describe('le cycle de vie d’une part prévue (spec § 4.4, le tableau du plan)', () => {
  type Ligne = [string, Part | null, Omit<Case, 'personne' | 'set_by'>,
    { state: string, plan_kind: string | null, portion: boolean, needs_noting: boolean }]
  // Aujourd'hui : le 18/11. Une part qui vaut jusqu'au 18 est à jeter depuis 0 h.
  const LIGNES: Ligne[] = [
    ['une case prévue vide, à venir', null, { day: '2026-11-20' },
      { state: 'nothing_planned', plan_kind: null, portion: false, needs_noting: false }],
    ['une part bonne, à venir', { due_on: '2026-11-21' }, { day: '2026-11-20' },
      { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: false }],
    ['une part congelée, à venir', { location: 'congelateur', due_on: '2027-02-01' }, { day: '2026-11-20' },
      { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: false }],
    ['une part sortie, à venir', { state: 'decongelee', due_on: '2026-11-20' }, { day: '2026-11-19' },
      { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: false }],
    ['une part à jeter, à venir : elle a quitté le repas (scénario 24)', { due_on: '2026-11-18' }, { day: '2026-11-19' },
      { state: 'nothing_planned', plan_kind: null, portion: false, needs_noting: false }],
    ['une part à jeter, ce soir encore à venir', { due_on: '2026-11-18' },
      { day: '2026-11-18', meal: 'diner' },
      { state: 'nothing_planned', plan_kind: null, portion: false, needs_noting: false }],
    ['une part bonne, passée hier soir, pas notée', { due_on: '2026-11-21' }, { day: '2026-11-17' },
      { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: true }],
    ['une part bonne, passée il y a 5 jours (libre, le plat reste montré)', { due_on: '2026-11-21' },
      { day: '2026-11-13' }, { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: true }],
    ['une part bonne, passée il y a 8 jours : plus à noter', { due_on: '2026-11-21' }, { day: '2026-11-10' },
      { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: false }],
    ['une part à jeter, passée ce midi : liée', { due_on: '2026-11-18' }, { day: '2026-11-18', meal: 'dejeuner' },
      { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: true }],
    ['une part à jeter, passée il y a 7 jours : encore liée (B2)', { due_on: '2026-11-12' }, { day: '2026-11-11' },
      { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: true }],
    ['une part à jeter, passée il y a 8 jours : le lien est tombé', { due_on: '2026-11-12' }, { day: '2026-11-10' },
      { state: 'nothing_planned', plan_kind: null, portion: false, needs_noting: false }],
    ['une part mangée par un autre repas, à venir', { state: 'mangee', due_on: '2026-11-21' }, { day: '2026-11-20' },
      { state: 'nothing_planned', plan_kind: null, portion: false, needs_noting: false }],
    ['une part jetée, passée hier', { state: 'jetee', due_on: '2026-11-21' }, { day: '2026-11-17' },
      { state: 'nothing_planned', plan_kind: null, portion: false, needs_noting: true }],
    ['« pas là », à venir', null, { day: '2026-11-20', away: true },
      { state: 'away', plan_kind: null, portion: false, needs_noting: false }],
    ['« pas là », passé : pas une note', null, { day: '2026-11-17', away: true },
      { state: 'away', plan_kind: null, portion: false, needs_noting: true }],
    ['mangé avec une part', { due_on: '2026-11-21' }, { day: '2026-11-17', state: 'mange' },
      { state: 'eaten', plan_kind: null, portion: true, needs_noting: false }],
    ['mangé autre chose', null, { day: '2026-11-17', state: 'mange' },
      { state: 'eaten_other', plan_kind: null, portion: false, needs_noting: false }],
    ['rien mangé : une note', null, { day: '2026-11-17', state: 'saute' },
      { state: 'nothing_eaten', plan_kind: null, portion: false, needs_noting: false }],
    ['« Je ne sais plus » : plus à noter', { due_on: '2026-11-21' }, { day: '2026-11-17', catchup_skipped: true },
      { state: 'planned', plan_kind: 'portion', portion: true, needs_noting: false }],
  ]

  it.each(LIGNES)('%s', (_, part, slot, attendu) => annule(async () => {
    const portion = part && await unePart(part)
    const id = await uneCase(portion, slot)
    const r = await leRepas(slot.day, slot.meal)
    expect(r).toMatchObject({ slot_id: id, state: attendu.state, plan_kind: attendu.plan_kind,
      portion_id: attendu.portion ? portion : null, other_label: null, needs_noting: attendu.needs_noting })
  }))

  it('mangé autre chose, la part prévue en attente de devenir (D20) : eaten_other', () => annule(async () => {
    const portion = await unePart({ due_on: '2026-11-21' })
    await uneCase(null, { day: '2026-11-17', state: 'mange' })
    await c.query(`insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
      values ($1, $2, $3, '2026-11-17', 'diner', $4)`, [portion, sam.householdId, sam.userId, MAINTENANT])
    expect(await leRepas('2026-11-17')).toMatchObject({ state: 'eaten_other', portion_id: null, needs_noting: false })
  }))

  it('un extra planifié (« Resto ») prévoit le repas : planned, other, son libellé', () => annule(async () => {
    const slot = await uneCase(null, { day: '2026-11-20' })
    await unExtra(slot, 'Resto', true)
    expect(await leRepas('2026-11-20')).toMatchObject({ state: 'planned', plan_kind: 'other', other_label: 'Resto',
      portion_id: null })
  }))

  it('plusieurs extras planifiés : le premier posé donne le libellé', () => annule(async () => {
    const slot = await uneCase(null, { day: '2026-11-20' })
    await c.query(`insert into public.meal_extra (household_id, meal_slot_id, label, kcal, planifie, created_at)
      values ($1, $2, 'Cantine', 0, true, '2026-11-15T10:00Z'), ($1, $2, 'Resto', 0, true, '2026-11-14T10:00Z')`,
    [sam.householdId, slot])
    expect((await leRepas('2026-11-20')).other_label).toBe('Resto')
  }))

  it('un extra non planifié (noté après coup) ne prévoit rien', () => annule(async () => {
    const slot = await uneCase(null, { day: '2026-11-20' })
    await unExtra(slot, 'Yaourt', false)
    expect(await leRepas('2026-11-20')).toMatchObject({ state: 'nothing_planned', plan_kind: null, other_label: null })
  }))

  it('une part bonne et un extra planifié : la part l’emporte', () => annule(async () => {
    const portion = await unePart({ due_on: '2026-11-21' })
    const slot = await uneCase(portion, { day: '2026-11-20' })
    await unExtra(slot, 'Resto', true)
    expect(await leRepas('2026-11-20')).toMatchObject({ state: 'planned', plan_kind: 'portion', portion_id: portion,
      other_label: null })
  }))

  it('une part à jeter à venir et un extra planifié : l’extra prévoit le repas', () => annule(async () => {
    const slot = await uneCase(await unePart({ due_on: '2026-11-18' }), { day: '2026-11-20' })
    await unExtra(slot, 'Resto', true)
    expect(await leRepas('2026-11-20')).toMatchObject({ state: 'planned', plan_kind: 'other', other_label: 'Resto',
      portion_id: null })
  }))

  it('« pas là » et un extra planifié : « pas là » l’emporte', () => annule(async () => {
    const slot = await uneCase(null, { day: '2026-11-20', away: true })
    await unExtra(slot, 'Resto', true)
    expect(await leRepas('2026-11-20')).toMatchObject({ state: 'away', plan_kind: null, other_label: null })
  }))

  it('un extra planifié sur un repas noté ne le prévoit plus', () => annule(async () => {
    const slot = await uneCase(null, { day: '2026-11-17', state: 'saute' })
    await unExtra(slot, 'Resto', true)
    expect(await leRepas('2026-11-17')).toMatchObject({ state: 'nothing_eaten', plan_kind: null, other_label: null })
  }))

  it('une case sans rien, passée hier : rien de prévu, à noter', async () => {
    expect(await leRepas('2026-11-17', 'dejeuner')).toMatchObject({ state: 'nothing_planned', passed: true,
      needs_noting: true })
  })

  it('« Je ne sais plus » se lit dans `skipped`', () => annule(async () => {
    await uneCase(null, { day: '2026-11-17', catchup_skipped: true })
    expect(await leRepas('2026-11-17')).toMatchObject({ skipped: true, needs_noting: false })
  }))

  it('chaque personne a ses repas : la case de Léa ne change pas celui de Sam', () => annule(async () => {
    await uneCase(null, { day: '2026-11-20', state: 'prevu', away: true, personne: lea })
    expect((await leRepas('2026-11-20', 'diner', MAINTENANT, lea)).state).toBe('away')
    expect((await leRepas('2026-11-20')).state).toBe('nothing_planned')
  }))
})

describe('« passé » et « à noter » (D17 : le midi à 15 h, le soir à minuit, Paris)', () => {
  it.each([
    ['2026-11-18', 'dejeuner', '2026-11-18T12:30:00+01:00', false],
    ['2026-11-18', 'dejeuner', '2026-11-18T14:59:59+01:00', false],
    ['2026-11-18', 'dejeuner', '2026-11-18T15:00:00+01:00', true],
    ['2026-11-18', 'dejeuner', '2026-11-18T15:00:01+01:00', true],
    ['2026-11-18', 'diner', '2026-11-18T23:59:00+01:00', false],
    ['2026-11-18', 'diner', '2026-11-19T00:05:00+01:00', true],
    // le jour de 25 h : minuit d'après est en heure d'hiver
    ['2026-10-25', 'diner', '2026-10-25T23:59:00+01:00', false],
    ['2026-10-25', 'diner', '2026-10-26T00:05:00+01:00', true],
    // le jour de 23 h : le midi passe à 15 h d'été
    ['2026-03-29', 'dejeuner', '2026-03-29T14:59:59+02:00', false],
    ['2026-03-29', 'dejeuner', '2026-03-29T15:00:00+02:00', true],
  ])('le %s, %s, à %s : passé et à noter = %s', async (day, meal, instant, passe) => {
    expect(await leRepas(day, meal, instant)).toMatchObject({ passed: passe, needs_noting: passe })
  })

  it('le repas d’il y a 7 jours est encore à noter, celui d’il y a 8 ne l’est plus', async () => {
    expect((await leRepas('2026-11-11')).needs_noting).toBe(true)
    expect(await leRepas('2026-11-10')).toMatchObject({ passed: true, needs_noting: false })
  })

  it('un repas fini avant l’arrivée de la personne n’est pas à noter : seuls ceux qui finissent après', () =>
    annule(async () => {
      await c.query(`update public.user_profile set created_at = '2026-11-17T15:00:00+01:00' where id = $1`, [lea])
      const deLea = (await effectifs('2026-11-16', '2026-11-18')).filter(r => r.person_id === lea)
      expect(deLea.map(r => `${r.day} ${r.meal} ${r.passed} ${r.needs_noting}`)).toEqual([
        '2026-11-16 dejeuner true false', '2026-11-16 diner true false',
        '2026-11-17 dejeuner true false', '2026-11-17 diner true true',
        '2026-11-18 dejeuner true true', '2026-11-18 diner false false',
      ])
      expect((await aRattraper(MAINTENANT, lea)).map(r => `${r.day} ${r.meal}`))
        .toEqual(['2026-11-17 diner', '2026-11-18 dejeuner'])
    }))

  it('arrivé le jour même après le midi : rien à rattraper, et non quatorze repas', () => annule(async () => {
    await c.query(`update public.user_profile set created_at = '2026-11-18T19:00:00+01:00' where id = $1`, [lea])
    expect(await aRattraper(MAINTENANT, lea)).toEqual([])
  }))

  it('un jour que je marque « je ne note pas ce jour » n’a plus rien à noter, pour moi seulement', () =>
    annule(async () => {
      await c.query(`insert into public.day_not_noted (person_id, day, created_at) values ($1, '2026-11-17', $2)`,
        [sam.userId, MAINTENANT])
      const aNoter = (await effectifs('2026-11-16', '2026-11-17')).filter(r => r.needs_noting)
      expect(aNoter.map(r => `${r.person_id === lea ? 'Léa' : 'Sam'} ${r.day} ${r.meal}`).sort()).toEqual([
        'Léa 2026-11-16 dejeuner', 'Léa 2026-11-16 diner', 'Léa 2026-11-17 dejeuner', 'Léa 2026-11-17 diner',
        'Sam 2026-11-16 dejeuner', 'Sam 2026-11-16 diner',
      ])
    }))
})

describe('le rattrapage : `repas_a_rattraper` (bulle 4 et S4, D22)', () => {
  it('mes repas passés pas notés des 7 derniers jours, du plus ancien au plus récent', () => annule(async () => {
    await uneCase(null, { day: '2026-11-11', meal: 'dejeuner', state: 'saute' })
    await uneCase(null, { day: '2026-11-11', state: 'mange' })
    for (const day of ['2026-11-12', '2026-11-13', '2026-11-14', '2026-11-15', '2026-11-16']) {
      await uneCase(null, { day, meal: 'dejeuner', state: 'saute' })
      await uneCase(null, { day, state: 'saute' })
    }
    const portion = await unePart({ due_on: '2026-11-21' })
    const prevu = await uneCase(portion, { day: '2026-11-17' })
    const loin = await uneCase(null, { day: '2026-11-17', meal: 'dejeuner', away: true })
    expect(await aRattraper()).toEqual([
      { day: '2026-11-17', meal: 'dejeuner', slot_id: loin, version: 1, state: 'away', plan_kind: null,
        portion_id: null, other_label: null },
      { day: '2026-11-17', meal: 'diner', slot_id: prevu, version: 1, state: 'planned', plan_kind: 'portion',
        portion_id: portion, other_label: null },
      { day: '2026-11-18', meal: 'dejeuner', slot_id: null, version: 0, state: 'nothing_planned', plan_kind: null,
        portion_id: null, other_label: null },
    ])
  }))

  it('à 12 h 30, le midi du jour n’est pas encore réclamé (critère 29) ; à 15 h il l’est', () => annule(async () => {
    const jours = ['2026-11-11', '2026-11-12', '2026-11-13', '2026-11-14', '2026-11-15', '2026-11-16', '2026-11-17']
    for (const day of jours) {
      await uneCase(null, { day, meal: 'dejeuner', state: 'saute' })
      await uneCase(null, { day, state: 'saute' })
    }
    expect(await aRattraper('2026-11-18T12:30:00+01:00')).toEqual([])
    expect((await aRattraper('2026-11-18T15:00:00+01:00')).map(r => `${r.day} ${r.meal}`))
      .toEqual(['2026-11-18 dejeuner'])
  }))

  it('un jour marqué « je ne note pas ce jour » n’a plus de carte ; les autres restent', () => annule(async () => {
    await c.query(`insert into public.day_not_noted (person_id, day, created_at) values ($1, '2026-11-17', $2)`,
      [sam.userId, MAINTENANT])
    const jours = (await aRattraper()).map(r => r.day)
    expect(jours).not.toContain('2026-11-17')
    expect(jours).toContain('2026-11-16')
    expect(jours).toContain('2026-11-11')
  }))

  it('le jour marqué par Léa ne retire rien à Sam', () => annule(async () => {
    await c.query(`insert into public.day_not_noted (person_id, day, created_at) values ($1, '2026-11-17', $2)`,
      [lea, MAINTENANT])
    expect((await aRattraper()).map(r => r.day)).toContain('2026-11-17')
    expect((await aRattraper(MAINTENANT, lea)).map(r => r.day)).not.toContain('2026-11-17')
  }))

  it('« Je ne sais plus » éteint la carte', () => annule(async () => {
    await uneCase(null, { day: '2026-11-17', catchup_skipped: true })
    const cartes = (await aRattraper()).map(r => `${r.day} ${r.meal}`)
    expect(cartes).not.toContain('2026-11-17 diner')
    expect(cartes).toContain('2026-11-17 dejeuner')
  }))

  it('seulement les miens : les repas de Léa ne sont pas les miens', () => annule(async () => {
    await uneCase(null, { day: '2026-11-17', state: 'saute', personne: lea })
    expect((await aRattraper()).map(r => `${r.day} ${r.meal}`)).toContain('2026-11-17 diner')
    expect((await aRattraper(MAINTENANT, lea)).map(r => `${r.day} ${r.meal}`)).not.toContain('2026-11-17 diner')
  }))

  it('sans réglage, les midis passés sont aussi à rattraper : le réglage ne touche que les repas à remplir', async () => {
    expect((await aRattraper()).filter(r => r.meal === 'dejeuner')).toHaveLength(8)
  })

  it('une personne inconnue n’a rien à rattraper', async () => {
    expect(await aRattraper(MAINTENANT, '00000000-0000-4000-8000-000000000000')).toEqual([])
  })
})

describe('les repas à remplir encore vides : `repas_vides` (bulle 5, placement, Cuisiner K14)', () => {
  async function regle(personne: string, lunch: boolean, dinner: boolean) {
    await c.query(`insert into public.meal_fill_setting (person_id, household_id, lunch, dinner) values ($1, $2, $3, $4)`,
      [personne, sam.householdId, lunch, dinner])
  }

  it('sans réglage : les soirs seulement, à partir du prochain repas pas encore passé', async () => {
    expect(await vides('2026-11-18', 3)).toEqual(['2026-11-18 diner', '2026-11-19 diner', '2026-11-20 diner'])
    expect(await vides('2026-11-18', 2, '2026-11-19T00:05:00+01:00')).toEqual(['2026-11-19 diner'])
  })

  it('« Les midis » seulement : jamais un soir', () => annule(async () => {
    await regle(sam.userId, true, false)
    expect(await vides('2026-11-18', 3, '2026-11-18T10:00:00+01:00'))
      .toEqual(['2026-11-18 dejeuner', '2026-11-19 dejeuner', '2026-11-20 dejeuner'])
  }))

  it('les deux, du midi encore à venir au soir du dernier jour', () => annule(async () => {
    await regle(sam.userId, true, true)
    expect(await vides('2026-11-18', 2, '2026-11-18T14:59:59+01:00'))
      .toEqual(['2026-11-18 dejeuner', '2026-11-18 diner', '2026-11-19 dejeuner', '2026-11-19 diner'])
    expect(await vides('2026-11-18', 2, '2026-11-18T15:00:00+01:00'))
      .toEqual(['2026-11-18 diner', '2026-11-19 dejeuner', '2026-11-19 diner'])
  }))

  it('« Resto », « pas là » et une part bonne remplissent le repas ; une part à jeter ne le remplit plus', () =>
    annule(async () => {
      const resto = await uneCase(null, { day: '2026-11-19' })
      await unExtra(resto, 'Resto', true)
      await uneCase(null, { day: '2026-11-20', away: true })
      await uneCase(await unePart({ due_on: '2026-11-25' }), { day: '2026-11-21' })
      const aJeter = await uneCase(await unePart({ due_on: '2026-11-18' }), { day: '2026-11-22' })
      expect(await vides('2026-11-19', 4)).toEqual(['2026-11-22 diner'])
      expect((await c.query('select slot_id, version from private.repas_vides($1, $2, 1, $3)',
        [sam.userId, '2026-11-22', MAINTENANT])).rows).toEqual([{ slot_id: aJeter, version: 1 }])
    }))

  it('une case vide existante rend son identifiant et sa version ; une absente, null et 0', () => annule(async () => {
    const slot = await uneCase(null, { day: '2026-11-19' })
    expect((await c.query('select day::text, slot_id, version from private.repas_vides($1, $2, 2, $3)',
      [sam.userId, '2026-11-19', MAINTENANT])).rows).toEqual([
      { day: '2026-11-19', slot_id: slot, version: 1 },
      { day: '2026-11-20', slot_id: null, version: 0 },
    ])
  }))

  it('chacun son réglage : celui de Léa ne change pas les repas de Sam', () => annule(async () => {
    await regle(lea, true, false)
    expect(await vides('2026-11-19', 1)).toEqual(['2026-11-19 diner'])
    expect(await vides('2026-11-19', 1, MAINTENANT, lea)).toEqual(['2026-11-19 dejeuner'])
  }))

  it('zéro jour ne rend rien', async () => {
    expect(await vides('2026-11-19', 0)).toEqual([])
  })
})
