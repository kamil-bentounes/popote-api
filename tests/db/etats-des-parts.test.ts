/**
 * Les états d'une part, ses réservations et « Sors… » (plan Semaine et Frigo, W5, MS2 ; spec § 4.3 à § 4.6).
 *
 * Une seule définition de chaque règle, en jours et en heures de Paris : le mot d'urgence, le repas passé (midi à
 * 15 h, soir à minuit), la part réservée, la part à jeter encore liée à son repas, la part à sortir la veille dès
 * 17 h, la part du dernier jour. Les fonctions reçoivent l'instant : aucun cas ne dépend de l'horloge.
 *
 * Chaque cas tourne dans une transaction annulée.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('etats-sam')
  voisin = await makeActor('etats-voisin')
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `etats-lea-${Date.now()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: sam.householdId, display_name: 'Léa' }))
    .error).toBeNull()
  lea = u!.user.id
})
afterAll(async () => { await c.end() })

async function annule(f: () => Promise<void>) {
  await c.query('begin')
  try { await f() } finally { await c.query('rollback') }
}

const valeur = async (sql: string, params: unknown[] = []) => Object.values((await c.query(sql, params)).rows[0])[0]

type Part = { location?: 'frigo' | 'congelateur', state?: string, due_on: string, label?: string, foyer?: string }
async function unePart({ location = 'frigo', state = 'au_frais', due_on, label = 'Lasagnes', foyer }: Part) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end, $5)
    returning id, dish_id`, [foyer ?? sam.householdId, label, location, state, due_on])
  return p as { id: string, dish_id: string }
}

type Case = { day: string, meal?: string, state?: string, away?: boolean, catchup_skipped?: boolean, personne?: string,
  foyer?: string }
async function uneCase(portion: string | null, { day, meal = 'diner', state = 'prevu', away = false,
  catchup_skipped = false, personne, foyer }: Case) {
  const { rows: [s] } = await c.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, eaten_at, portion_id, away, catchup_skipped)
    values ($1, $2, $3, $4, $5, case when $5 = 'mange' then timestamptz '2026-11-16T19:00Z' end, $6, $7, $8)
    returning id`, [foyer ?? sam.householdId, personne ?? sam.userId, day, meal, state, portion, away, catchup_skipped])
  return s.id as string
}

const reservees = async (instant: string, foyer = sam.householdId) => (await c.query(
  'select portion_id, slot_id, person_id, day::text, meal from private.parts_reservees($1, $2) order by day, meal',
  [foyer, instant])).rows
const liees = async (instant: string) => (await c.query(
  'select portion_id, slot_id, day::text, meal from private.parts_a_jeter_liees($1, $2) order by day, meal',
  [sam.householdId, instant])).rows
const aSortir = async (instant: string) => (await c.query(
  'select portion_id, dish_id, day::text, meal from private.parts_a_sortir($1, $2) order by day, meal',
  [sam.householdId, instant])).rows
const aMangerAujourdhui = async (instant: string) => (await c.query(
  'select portion_id from private.parts_a_manger_aujourdhui($1, $2)', [sam.householdId, instant]))
  .rows.map(r => r.portion_id)

describe('le mot d’urgence (§ 4.3, mot pour mot)', () => {
  const urgence = (location: string, state: string, dueOn: string, today: string) =>
    valeur('select private.urgence_de_la_part($1, $2, $3, $4)', [location, state, dueOn, today])
  const etat = (location: string, state: string, dueOn: string, today: string) =>
    valeur('select private.etat_de_la_part($1, $2, $3, $4)', [location, state, dueOn, today])

  it.each([
    ['frigo', 'au_frais', '2026-11-19', '2026-11-15', { code: 'days_left', days: 4 }],
    ['frigo', 'au_frais', '2026-11-19', '2026-11-16', { code: 'days_left', days: 3 }],
    ['frigo', 'au_frais', '2026-11-19', '2026-11-17', { code: 'last_day_tomorrow' }],
    ['frigo', 'au_frais', '2026-11-19', '2026-11-18', { code: 'eat_today' }],
    ['frigo', 'au_frais', '2026-11-19', '2026-11-19', { code: 'to_discard', since: '2026-11-19' }],
    ['frigo', 'au_frais', '2026-11-19', '2026-11-25', { code: 'to_discard', since: '2026-11-19' }],
    ['congelateur', 'au_frais', '2027-02-13', '2026-11-15', { code: 'freezer_until', until: '2027-02-13' }],
    ['congelateur', 'au_frais', '2026-11-23', '2026-11-15', { code: 'freezer_until', until: '2026-11-23' }],
    ['congelateur', 'au_frais', '2026-11-22', '2026-11-15', { code: 'finish_within', days: 7 }],
    ['congelateur', 'au_frais', '2026-11-17', '2026-11-15', { code: 'finish_within', days: 2 }],
    ['congelateur', 'au_frais', '2026-11-16', '2026-11-15', { code: 'finish_within', days: 1 }],
    ['congelateur', 'au_frais', '2026-11-15', '2026-11-15', { code: 'to_discard', since: '2026-11-15' }],
    ['frigo', 'decongelee', '2026-11-18', '2026-11-16', { code: 'taken_out_today' }],
    ['frigo', 'decongelee', '2026-11-18', '2026-11-17', { code: 'taken_out_yesterday' }],
    ['frigo', 'decongelee', '2026-11-18', '2026-11-18', { code: 'to_discard', since: '2026-11-18' }],
  ])('%s, %s, avant le %s, le %s : %o', async (location, state, dueOn, today, mot) => {
    expect(await urgence(location, state, dueOn, today)).toEqual(mot)
  })

  it('une part mangée ou jetée n’a plus de mot', async () => {
    expect(await urgence('frigo', 'mangee', '2026-11-19', '2026-11-25')).toBeNull()
    expect(await urgence('frigo', 'jetee', '2026-11-19', '2026-11-15')).toBeNull()
  })

  it.each([
    ['frigo', 'mangee', '2026-11-10', 'eaten'],
    ['frigo', 'jetee', '2026-11-30', 'discarded'],
    ['frigo', 'au_frais', '2026-11-18', 'to_discard'],
    ['congelateur', 'au_frais', '2026-11-18', 'to_discard'],
    ['frigo', 'decongelee', '2026-11-18', 'to_discard'],
    ['frigo', 'decongelee', '2026-11-19', 'taken_out'],
    ['congelateur', 'au_frais', '2026-11-19', 'freezer'],
    ['frigo', 'au_frais', '2026-11-19', 'fridge'],
  ])('l’état : %s, %s, avant le %s, le 18/11 : %s', async (location, state, dueOn, code) => {
    expect(await etat(location, state, dueOn, '2026-11-18')).toBe(code)
  })

  it('« à jeter » à 0 h de Paris : 23 h 59 min 59 s, à manger aujourd’hui ; 0 h, à jeter', async () => {
    const aLInstant = (instant: string) => valeur(
      `select private.urgence_de_la_part('frigo', 'au_frais', '2026-11-19', private.jour_de_paris($1))->>'code'`,
      [instant])
    expect(await aLInstant('2026-11-18T23:59:59+01:00')).toBe('eat_today')
    expect(await aLInstant('2026-11-19T00:00:00+01:00')).toBe('to_discard')
  })
})

describe('la fin d’un repas (D17 : le midi à 15 h, le soir à minuit, heure de Paris)', () => {
  const fin = async (day: string, meal: string) => {
    const t = await valeur('select private.fin_du_repas($1, $2)', [day, meal]) as Date | null
    return t && t.toISOString()
  }
  const CAS: [string, string, string][] = [
    ['2026-11-18', 'dejeuner', '2026-11-18T14:00:00.000Z'],
    ['2026-11-18', 'diner', '2026-11-18T23:00:00.000Z'],
    ['2026-07-01', 'dejeuner', '2026-07-01T13:00:00.000Z'],
    ['2026-07-01', 'diner', '2026-07-01T22:00:00.000Z'],
    // le jour de 25 h : minuit d'avant est en heure d'été, celui d'après en heure d'hiver
    ['2026-10-24', 'diner', '2026-10-24T22:00:00.000Z'],
    ['2026-10-25', 'dejeuner', '2026-10-25T14:00:00.000Z'],
    ['2026-10-25', 'diner', '2026-10-25T23:00:00.000Z'],
    // le jour de 23 h
    ['2027-03-27', 'diner', '2027-03-27T23:00:00.000Z'],
    ['2027-03-28', 'dejeuner', '2027-03-28T13:00:00.000Z'],
    ['2027-03-28', 'diner', '2027-03-28T22:00:00.000Z'],
  ]

  it.each(['UTC', 'Europe/Paris', 'America/New_York', 'Pacific/Kiritimati'])(
    'ne dépend pas du fuseau de la session (%s)', fuseau => annule(async () => {
      await c.query(`select set_config('timezone', $1, true)`, [fuseau])
      for (const [day, meal, attendu] of CAS) expect(await fin(day, meal), `${day} ${meal}`).toBe(attendu)
    }))

  it('un repas hors du midi et du soir n’a pas de fin', async () => {
    expect(await fin('2026-11-18', 'petit_dejeuner')).toBeNull()
  })
})

describe('le verrou d’un repas', () => {
  it('est celui de `note_un_repas` d’« Aujourd’hui », quel que soit le `DateStyle`', () => annule(async () => {
    await c.query(`set local datestyle = 'German, DMY'`)
    await c.query(`select private.verrouille_le_repas($1, '2026-11-18', 'diner')`, [sam.userId])
    const autre = await connexion()
    try {
      // la clé de `note_un_repas`, écrite comme « Aujourd'hui » l'écrit
      const libre = (jour: string, repas: string) => autre.query(
        `select pg_try_advisory_xact_lock(hashtext('repas'), hashtext($1::text || to_char($2::date, 'YYYY-MM-DD') || $3))
           as libre`, [sam.userId, jour, repas]).then(r => r.rows[0].libre)
      await autre.query('begin')
      expect(await libre('2026-11-18', 'diner')).toBe(false)
      expect(await libre('2026-11-18', 'dejeuner')).toBe(true)
      expect(await libre('2026-11-19', 'diner')).toBe(true)
    } finally {
      await autre.query('rollback')
      await autre.end()
    }
  }))
})

describe('qui peut voir les valeurs de qui (D13)', () => {
  const peutVoir = async (moi: string | null, personne: string) => {
    await c.query(`select set_config('request.jwt.claims', $1, true)`,
      [moi ? JSON.stringify({ sub: moi, role: 'authenticated' }) : ''])
    return valeur('select private.peut_voir_les_valeurs_de($1)', [personne])
  }

  it('moi et l’autre membre du foyer, jamais un autre foyer ni personne sans connexion', () => annule(async () => {
    expect(await peutVoir(sam.userId, sam.userId)).toBe(true)
    expect(await peutVoir(sam.userId, lea)).toBe(true)
    expect(await peutVoir(lea, sam.userId)).toBe(true)
    expect(await peutVoir(sam.userId, voisin.userId)).toBe(false)
    expect(await peutVoir(voisin.userId, lea)).toBe(false)
    expect(await peutVoir(sam.userId, crypto.randomUUID())).toBe(false)
    expect(await peutVoir(null, sam.userId)).toBe(false)
  }))
})

describe('le cycle de vie d’une part prévue (§ 4.4)', () => {
  it('critère 23 : réservée jusqu’à minuit, puis « à jeter » et toujours liée à son repas', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-19' })
    const repas = await uneCase(part.id, { day: '2026-11-18' })
    expect(await reservees('2026-11-18T23:59:59+01:00')).toEqual(
      [{ portion_id: part.id, slot_id: repas, person_id: sam.userId, day: '2026-11-18', meal: 'diner' }])
    expect(await liees('2026-11-18T23:59:59+01:00')).toEqual([])
    expect(await reservees('2026-11-19T00:01:00+01:00')).toEqual([])
    expect(await liees('2026-11-19T00:01:00+01:00')).toEqual(
      [{ portion_id: part.id, slot_id: repas, day: '2026-11-18', meal: 'diner' }])
  }))

  it('critère 24 : un repas passé pas noté garde sa part jusqu’à la fin du lendemain, puis la libère', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-19' })
    await uneCase(part.id, { day: '2026-11-16' })
    expect((await reservees('2026-11-17T23:59:59+01:00')).map(r => r.portion_id)).toEqual([part.id])
    expect(await reservees('2026-11-18T00:01:00+01:00')).toEqual([])
    expect(await liees('2026-11-18T00:01:00+01:00')).toEqual([])
  }))

  it('une part « à jeter » quitte un repas à venir : ni réservée, ni liée', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-14' })
    await uneCase(part.id, { day: '2026-11-17' })
    expect(await reservees('2026-11-16T12:00:00+01:00')).toEqual([])
    expect(await liees('2026-11-16T12:00:00+01:00')).toEqual([])
  }))

  it('le midi est passé à 15 h : la part « à jeter » y reste liée à partir de là, pas avant', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-19' })
    await uneCase(part.id, { day: '2026-11-19', meal: 'dejeuner' })
    expect(await liees('2026-11-19T14:59:59+01:00')).toEqual([])
    expect((await liees('2026-11-19T15:00:00+01:00')).map(r => r.portion_id)).toEqual([part.id])
  }))

  it('B2 : ni la règle 2 ni « Je ne sais plus » ne délient ; le lien tombe 7 jours après le repas (critère 44)',
    () => annule(async () => {
      const part = await unePart({ due_on: '2026-11-19' })
      await uneCase(part.id, { day: '2026-11-18', catchup_skipped: true })
      for (const instant of ['2026-11-20T00:01:00+01:00', '2026-11-25T23:59:59+01:00']) {
        expect((await liees(instant)).map(r => r.portion_id), instant).toEqual([part.id])
      }
      expect(await liees('2026-11-26T00:00:00+01:00')).toEqual([])
    }))

  it('ne réserve ni ne lie : un repas noté, un petit déjeuner, une part mangée ou jetée, un autre foyer',
    () => annule(async () => {
      const cases: [Part, Case][] = [
        [{ due_on: '2026-11-25' }, { day: '2026-11-18', meal: 'dejeuner', state: 'saute' }],
        [{ due_on: '2026-11-25' }, { day: '2026-11-18', meal: 'petit_dejeuner' }],
        [{ due_on: '2026-11-25', state: 'jetee' }, { day: '2026-11-19' }],
        [{ due_on: '2026-11-25', foyer: voisin.householdId }, { day: '2026-11-18', personne: voisin.userId,
          foyer: voisin.householdId }],
      ]
      for (const [part, repas] of cases) await uneCase((await unePart(part)).id, repas)
      const mangee = await unePart({ due_on: '2026-11-25' })
      await uneCase(mangee.id, { day: '2026-11-17', state: 'mange' })
      expect(await valeur('select state from public.portion where id = $1', [mangee.id])).toBe('mangee')
      expect(await reservees('2026-11-18T10:00:00+01:00')).toEqual([])
      expect(await liees('2026-11-18T10:00:00+01:00')).toEqual([])
    }))

  it('les repas de Léa réservent pour le foyer, pas pour un autre', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-25' })
    await uneCase(part.id, { day: '2026-11-19', personne: lea })
    expect((await reservees('2026-11-18T10:00:00+01:00')).map(r => [r.portion_id, r.person_id])).toEqual([[part.id, lea]])
    expect(await reservees('2026-11-18T10:00:00+01:00', voisin.householdId)).toEqual([])
  }))
})

describe('une part en attente de son devenir (D20)', () => {
  const enAttente = (portion: string, foyer = sam.householdId, personne = sam.userId) => c.query(
    `insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
     values ($1, $2, $3, '2026-11-16', 'diner', '2026-11-16T21:00Z')`, [portion, foyer, personne])

  it('reste réservée bien après la fin du lendemain, puis devient « à jeter » simple quand sa date passe',
    () => annule(async () => {
      const part = await unePart({ due_on: '2026-11-21' })
      await enAttente(part.id)
      expect(await reservees('2026-11-20T23:59:59+01:00')).toEqual(
        [{ portion_id: part.id, slot_id: null, person_id: sam.userId, day: '2026-11-16', meal: 'diner' }])
      expect(await reservees('2026-11-21T00:00:00+01:00')).toEqual([])
      expect(await liees('2026-11-21T00:00:00+01:00')).toEqual([])
    }))

  it('posée depuis sur un repas (l’ancienne appli), elle n’est réservée qu’une fois, par ce repas', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-25' })
    await enAttente(part.id)
    const repas = await uneCase(part.id, { day: '2026-11-19' })
    expect((await reservees('2026-11-18T10:00:00+01:00')).map(r => r.slot_id)).toEqual([repas])
  }))

  it('mangée par l’ancienne appli, elle n’est plus réservée', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-25' })
    await enAttente(part.id)
    await c.query(`update public.portion set state = 'mangee', etat_avant_mangee = 'au_frais' where id = $1`, [part.id])
    expect(await reservees('2026-11-18T10:00:00+01:00')).toEqual([])
  }))
})

describe('« Sors… » : une part congelée prévue demain, la veille dès 17 h (§ 4.6)', () => {
  // [veille, jour du repas, décalage de Paris de 17 h à minuit] : un jour ordinaire, puis les veilles et lendemains des
  // jours de 25 h (25/10/2026) et de 23 h (28/03/2027), où l'heure change à 3 h et à 2 h
  it.each([
    ['2026-11-18', '2026-11-19', '+01:00'],
    ['2026-10-24', '2026-10-25', '+02:00'],
    ['2026-10-25', '2026-10-26', '+01:00'],
    ['2027-03-27', '2027-03-28', '+01:00'],
    ['2027-03-28', '2027-03-29', '+02:00'],
  ])('veille %s, repas %s : rien à 16 h 59, la chose de 17 h à minuit', (veille, jour, decalage) =>
    annule(async () => {
      const part = await unePart({ location: 'congelateur', due_on: '2027-06-01', label: 'Curry' })
      await uneCase(part.id, { day: jour, meal: 'dejeuner' })
      expect(await aSortir(`${veille}T16:59:59${decalage}`)).toEqual([])
      expect(await aSortir(`${veille}T17:00:00${decalage}`)).toEqual(
        [{ portion_id: part.id, dish_id: part.dish_id, day: jour, meal: 'dejeuner' }])
      expect((await aSortir(`${veille}T23:59:59${decalage}`)).map(r => r.portion_id)).toEqual([part.id])
      expect(await aSortir(`${jour}T00:00:00${decalage}`)).toEqual([])
    }))

  it('jamais une part du frigo, une part congelée non prévue, ni un repas d’aujourd’hui', () => annule(async () => {
    await uneCase((await unePart({ due_on: '2026-11-21' })).id, { day: '2026-11-19' })
    await unePart({ location: 'congelateur', due_on: '2027-01-01' })
    await uneCase((await unePart({ location: 'congelateur', due_on: '2027-01-01' })).id, { day: '2026-11-18' })
    expect(await aSortir('2026-11-18T18:00:00+01:00')).toEqual([])
  }))

  it('critère 60 : à N = 1, la part n’est plus à sortir ; à N = 2, si', () => annule(async () => {
    const dernierJour = await unePart({ location: 'congelateur', due_on: '2026-11-19' })
    const avantDernier = await unePart({ location: 'congelateur', due_on: '2026-11-20' })
    await uneCase(dernierJour.id, { day: '2026-11-19', meal: 'dejeuner' })
    await uneCase(avantDernier.id, { day: '2026-11-19' })
    expect((await aSortir('2026-11-18T18:00:00+01:00')).map(r => r.portion_id)).toEqual([avantDernier.id])
  }))

  it('toutes les parts dues, chacune une fois, même posée sur deux repas par l’ancienne appli', () => annule(async () => {
    const curry = await unePart({ location: 'congelateur', due_on: '2027-01-01', label: 'Curry' })
    const chili = await unePart({ location: 'congelateur', due_on: '2027-01-01', label: 'Chili' })
    await uneCase(curry.id, { day: '2026-11-19', meal: 'dejeuner' })
    await uneCase(curry.id, { day: '2026-11-19', meal: 'diner' })
    await uneCase(chili.id, { day: '2026-11-19', personne: lea })
    expect((await aSortir('2026-11-18T18:00:00+01:00')).map(r => [r.portion_id, r.meal])).toEqual(
      [[curry.id, 'dejeuner'], [chili.id, 'diner']])
  }))
})

describe('à manger aujourd’hui, et prévue sur aucun repas d’aujourd’hui à venir', () => {
  it('le dernier jour d’une part du frigo, sortie ou non, sauf si un repas d’aujourd’hui à venir la porte',
    () => annule(async () => {
      const libre = await unePart({ due_on: '2026-11-19' })
      const sortie = await unePart({ state: 'decongelee', due_on: '2026-11-19' })
      const ceSoir = await unePart({ due_on: '2026-11-19' })
      const ceMidi = await unePart({ due_on: '2026-11-19' })
      const demain = await unePart({ due_on: '2026-11-19' })
      await uneCase(ceSoir.id, { day: '2026-11-18' })
      await uneCase(ceMidi.id, { day: '2026-11-18', meal: 'dejeuner', personne: lea })
      await uneCase(demain.id, { day: '2026-11-19' })
      await unePart({ due_on: '2026-11-20' })
      await unePart({ due_on: '2026-11-18' })
      await unePart({ location: 'congelateur', due_on: '2026-11-19' })
      await unePart({ state: 'jetee', due_on: '2026-11-19' })

      const attendues = [libre.id, sortie.id, demain.id]
      expect((await aMangerAujourdhui('2026-11-18T09:00:00+01:00')).sort()).toEqual(attendues.sort())
      expect((await aMangerAujourdhui('2026-11-18T15:00:00+01:00')).sort()).toEqual([...attendues, ceMidi.id].sort())
    }))
})
