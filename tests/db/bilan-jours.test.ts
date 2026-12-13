/**
 * Le bilan des derniers jours (migration 0455, plan Semaine et Frigo W9 ; spec § 4.5 et § 7).
 *
 * `public.bilan_jours` ne prend pas d'instant : chaque lecture se fait dans une transaction annulée où
 * `popote.maintenant` fige l'heure de la base (`set_config(…, true)`, local à la transaction, sans toucher les
 * autres bancs). Les repas se posent en propriétaire et restent : chaque cas a ses propres acteurs, un foyer
 * chacun, et ne remet jamais la base à zéro.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { randomUUID } from 'node:crypto'
import pg from 'pg'
import { makeActor, type Actor } from './helpers/db'
import { membre } from './helpers/budget'
import { connexion } from './helpers/pg'

let proprietaire: pg.Client

beforeAll(async () => {
  proprietaire = await connexion()
})
afterAll(async () => {
  await proprietaire.end()
})

type Goal = { energy_kcal: number; protein_g: number }
type Day = { day: string; complete: boolean; marked: boolean; energy_kcal: number; protein_g: number; goal: Goal | null }
type Bilan = {
  person_id: string
  period: string
  days: Day[]
  streak: { days: number; counts_today: boolean }
  discarded: number
  server_now: string
}

/** Lundi 8 h : la semaine d'avant est finie, aujourd'hui commence à peine. */
const LUNDI_8H = '2027-03-08T08:00:00+01:00'
const SEMAINE_D_AVANT = ['2027-03-01', '2027-03-02', '2027-03-03', '2027-03-04', '2027-03-05', '2027-03-06', '2027-03-07']

async function enTransaction<T>(f: () => Promise<T>): Promise<T> {
  await proprietaire.query('begin')
  try {
    return await f()
  } finally {
    await proprietaire.query('rollback')
  }
}

async function aLHeure(iso: string) {
  await proprietaire.query(`select set_config('popote.maintenant', $1, true)`, [iso])
}

async function commeMembre(personne: Actor) {
  await proprietaire.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: personne.userId, role: 'authenticated' })])
}

/** Le bilan comme le lit le client : rôle `authenticated`, à l'heure dite, dans la transaction ouverte. */
async function litDansLaTransaction(appelant: Actor, personneId: string, periode: string, iso: string) {
  await commeMembre(appelant)
  await aLHeure(iso)
  await proprietaire.query('set local role authenticated')
  // Une erreur laisse le rôle posé : la transaction est perdue et `enTransaction` l'annule.
  const { rows: [{ bilan }] } = await proprietaire.query(
    'select public.bilan_jours($1, $2) as bilan', [personneId, periode])
  await proprietaire.query('reset role')
  return bilan as Bilan | null
}

const bilan = (appelant: Actor, personne: Actor, periode = 'last_7_days', iso = LUNDI_8H) =>
  enTransaction(() => litDansLaTransaction(appelant, personne.userId, periode, iso))

async function part(personne: Actor, kcal: number, protein: number) {
  const { rows: [{ id }] } = await proprietaire.query(
    `insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g)
     values ($1, 'barquette', 340, $2, $3, 5, 40, 15) returning id`,
    [personne.householdId, kcal, protein])
  return id as string
}

type Repas = {
  state?: 'prevu' | 'mange' | 'saute'
  portion?: string | null
  away?: boolean
  catchupSkipped?: boolean
}

async function repas(personne: Actor, day: string, meal: string, o: Repas = {}) {
  const state = o.state ?? 'mange'
  await proprietaire.query(
    `insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, eaten_at, away,
                                   catchup_skipped)
     values ($1, $2, $3, $4, $5, $6, case when $5 = 'mange' then now() end, $7, $8)`,
    [personne.householdId, personne.userId, day, meal, state, o.portion ?? null, o.away ?? false,
      o.catchupSkipped ?? false])
}

/** Midi et soir mangés, chacun une part : le jour est complet. */
async function jourComplet(personne: Actor, day: string, kcal = 900, protein = 60) {
  await repas(personne, day, 'dejeuner', { portion: await part(personne, kcal, protein) })
  await repas(personne, day, 'diner', { portion: await part(personne, kcal, protein) })
}

async function marque(personne: Actor, day: string) {
  await proprietaire.query(
    'insert into public.day_not_noted (person_id, day, created_at) values ($1, $2, now())', [personne.userId, day])
}

async function objectifDepuis(personne: Actor, kcal: number, protein: number, validFrom: string) {
  await proprietaire.query(
    `insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g, carb_g, fat_g,
                                          valid_from)
     values ($1, $2, $3, $4, 30, 250, 70, $5)`,
    [personne.userId, personne.householdId, kcal, protein, validFrom])
}

/** Règle ses objectifs par la fonction de « Foyer et réglages », à l'heure dite, dans la transaction ouverte. */
async function regleSesObjectifs(personne: Actor, energy: number, protein: number, iso: string, effectiveOn: string) {
  await commeMembre(personne)
  await aLHeure(iso)
  await proprietaire.query('set local role authenticated')
  const { rows: [r] } = await proprietaire.query(
    'select * from public.regle_mes_objectifs($1, $2, $3, $4)', [randomUUID(), energy, protein, effectiveOn])
  await proprietaire.query('reset role')
  expect(r).toEqual({ outcome: 'ok', effective_from: expect.any(Date) })
}

/** Une part jetée à l'heure dite : le déclencheur des jours de la part pose `discarded_at` à `public.maintenant()`. */
async function jeteeA(personne: Actor, iso: string) {
  const id = await part(personne, 400, 20)
  await aLHeure(iso)
  await proprietaire.query(`update public.portion set state = 'jetee' where id = $1`, [id])
}

const jours = (b: Bilan | null) => b!.days.map(d => d.day)
const leJour = (b: Bilan | null, day: string) => b!.days.find(d => d.day === day)!

describe('la période : les 7 ou 28 jours jusqu’à hier', () => {
  it('lundi 8 h : les 7 jours de la semaine d’avant, du plus ancien à hier ; aujourd’hui n’est pas jugé', async () => {
    const sam = await makeActor('bilan-periode')
    await jourComplet(sam, '2027-03-08')
    const b = await bilan(sam, sam)
    expect(b).toEqual({
      person_id: sam.userId,
      period: 'last_7_days',
      days: SEMAINE_D_AVANT.map(day => ({
        day, complete: false, marked: false, energy_kcal: 0, protein_g: 0, goal: null,
      })),
      streak: { days: 1, counts_today: true },
      discarded: 0,
      server_now: expect.any(String),
    })
    expect(new Date(b!.server_now).toISOString()).toBe('2027-03-08T07:00:00.000Z')
  })

  it('4 semaines : les 28 jours jusqu’à hier', async () => {
    const sam = await makeActor('bilan-28')
    const b = await bilan(sam, sam, 'last_28_days')
    expect(b!.period).toBe('last_28_days')
    expect(b!.days).toHaveLength(28)
    expect(jours(b)[0]).toBe('2027-02-08')
    expect(jours(b)[27]).toBe('2027-03-07')
  })

  it('le jour de 23 h (28 mars) et celui de 25 h (31 octobre) sont « hier » dès minuit et quart, à Paris', async () => {
    const sam = await makeActor('bilan-heure')
    await jourComplet(sam, '2027-03-28', 700, 40)
    await jourComplet(sam, '2027-10-31', 800, 50)

    // 00 h 15 à Paris, encore la veille en temps universel : une période en UTC s'arrêterait un jour trop tôt.
    const printemps = await bilan(sam, sam, 'last_7_days', '2027-03-29T00:15:00+02:00')
    expect(jours(printemps)).toEqual(
      ['2027-03-22', '2027-03-23', '2027-03-24', '2027-03-25', '2027-03-26', '2027-03-27', '2027-03-28'])
    expect(leJour(printemps, '2027-03-28')).toMatchObject({ complete: true, energy_kcal: 1400, protein_g: 80 })

    const automne = await bilan(sam, sam, 'last_7_days', '2027-11-01T00:15:00+01:00')
    expect(jours(automne)[6]).toBe('2027-10-31')
    expect(leJour(automne, '2027-10-31')).toMatchObject({ complete: true, energy_kcal: 1600, protein_g: 100 })
  })

  it('une période inconnue est une erreur de l’appelant', async () => {
    const sam = await makeActor('bilan-periode-inconnue')
    await expect(bilan(sam, sam, 'last_3_days')).rejects.toMatchObject({ code: '22023' })
  })
})

describe('un jour complet : midi et soir notés, mangé ou « rien » (critère 9, spec § 4.5)', () => {
  it('un yaourt seul ne fait pas un jour complet ; « rien », « rien » et un yaourt, si : 60 kcal, tel quel', async () => {
    const sam = await makeActor('bilan-yaourt')
    await repas(sam, '2027-03-01', 'collation', { portion: await part(sam, 60, 4) })
    await repas(sam, '2027-03-02', 'dejeuner', { state: 'saute' })
    await repas(sam, '2027-03-02', 'diner', { state: 'saute' })
    await repas(sam, '2027-03-02', 'collation', { portion: await part(sam, 60, 4) })
    const b = await bilan(sam, sam)
    expect(leJour(b, '2027-03-01')).toMatchObject({ complete: false, energy_kcal: 60, protein_g: 4 })
    expect(leJour(b, '2027-03-02')).toMatchObject({ complete: true, energy_kcal: 60, protein_g: 4 })
  })

  it('« pas là » et « je ne sais plus » ne sont pas des notes : le jour reste incomplet', async () => {
    const sam = await makeActor('bilan-pas-la')
    await repas(sam, '2027-03-03', 'dejeuner', { portion: await part(sam, 700, 40) })
    await repas(sam, '2027-03-03', 'diner', { state: 'prevu', away: true })
    await repas(sam, '2027-03-04', 'dejeuner', { portion: await part(sam, 700, 40) })
    await repas(sam, '2027-03-04', 'diner', { state: 'prevu', catchupSkipped: true })
    await repas(sam, '2027-03-05', 'dejeuner', { portion: await part(sam, 700, 40) })
    await repas(sam, '2027-03-05', 'diner', { state: 'prevu', portion: await part(sam, 600, 30) })
    const b = await bilan(sam, sam)
    for (const day of ['2027-03-03', '2027-03-04', '2027-03-05']) {
      expect(leJour(b, day), day).toMatchObject({ complete: false, energy_kcal: 700, protein_g: 40 })
    }
  })

  it('un jour marqué « Je ne note pas ce jour » reste incomplet, même noté ensuite', async () => {
    const sam = await makeActor('bilan-marque')
    await marque(sam, '2027-03-02')
    await jourComplet(sam, '2027-03-03')
    await marque(sam, '2027-03-03')
    const b = await bilan(sam, sam)
    expect(leJour(b, '2027-03-02')).toMatchObject({ complete: false, marked: true })
    expect(leJour(b, '2027-03-03')).toMatchObject({ complete: false, marked: true, energy_kcal: 1800 })
    expect(leJour(b, '2027-03-04')).toMatchObject({ marked: false })
  })
})

describe('l’objectif valable ce jour-là (critères 10 et 54, spec § 4.5)', () => {
  it('changé mercredi à 15 h : lundi, mardi et mercredi gardent l’ancien, jeudi prend le nouveau', async () => {
    const sam = await makeActor('bilan-objectif-change')
    await objectifDepuis(sam, 2000, 120, '2027-02-01T00:00:00+01:00')
    const b = await enTransaction(async () => {
      await regleSesObjectifs(sam, 2400, 160, '2027-03-03T15:00:00+01:00', '2027-03-04')
      return litDansLaTransaction(sam, sam.userId, 'last_7_days', LUNDI_8H)
    })
    expect(b!.days.map(d => [d.day, d.goal])).toEqual([
      ['2027-03-01', { energy_kcal: 2000, protein_g: 120 }],
      ['2027-03-02', { energy_kcal: 2000, protein_g: 120 }],
      ['2027-03-03', { energy_kcal: 2000, protein_g: 120 }],
      ['2027-03-04', { energy_kcal: 2400, protein_g: 160 }],
      ['2027-03-05', { energy_kcal: 2400, protein_g: 160 }],
      ['2027-03-06', { energy_kcal: 2400, protein_g: 160 }],
      ['2027-03-07', { energy_kcal: 2400, protein_g: 160 }],
    ])
  })

  it('le tout premier, réglé mercredi : lundi et mardi n’ont pas d’objectif', async () => {
    const sam = await makeActor('bilan-premier-objectif')
    const b = await enTransaction(async () => {
      await regleSesObjectifs(sam, 2400, 160, '2027-03-03T10:00:00+01:00', '2027-03-03')
      return litDansLaTransaction(sam, sam.userId, 'last_7_days', LUNDI_8H)
    })
    expect(b!.days.map(d => d.goal)).toEqual([
      null, null, ...Array(5).fill({ energy_kcal: 2400, protein_g: 160 }),
    ])
  })
})

describe('le bilan de l’autre membre, en lecture seule (critère 55, D13)', () => {
  it('Sam lit le bilan de Léa tel qu’elle le lit ; Eve, d’un autre foyer, ne lit rien', async () => {
    const sam = await makeActor('bilan-sam')
    const lea = await membre(sam, 'bilan-lea')
    const eve = await makeActor('bilan-eve')
    await objectifDepuis(lea, 1800, 90, '2027-02-01T00:00:00+01:00')
    await jourComplet(lea, '2027-03-06', 800, 45)
    await jourComplet(lea, '2027-03-07', 700, 40)
    await repas(lea, '2027-03-08', 'dejeuner', { state: 'saute' })
    await jourComplet(sam, '2027-03-07', 1200, 70)

    const deLea = await bilan(lea, lea)
    expect(leJour(deLea, '2027-03-07')).toEqual({
      day: '2027-03-07', complete: true, marked: false, energy_kcal: 1400, protein_g: 80,
      goal: { energy_kcal: 1800, protein_g: 90 },
    })
    expect(deLea!.streak).toEqual({ days: 3, counts_today: true })
    expect(await bilan(sam, lea)).toEqual({ ...deLea, server_now: expect.any(String) })

    expect(await bilan(eve, lea)).toBeNull()
    expect(await bilan(lea, eve)).toBeNull()
    expect(await enTransaction(() => litDansLaTransaction(sam, randomUUID(), 'last_7_days', LUNDI_8H))).toBeNull()
  })

  it('un jour de Léa dans son ancien foyer ne compte pas dans celui-ci', async () => {
    const sam = await makeActor('bilan-ancien-sam')
    const lea = await makeActor('bilan-ancien-lea')
    await jourComplet(lea, '2027-03-05')
    await proprietaire.query('update public.user_profile set household_id = $1 where id = $2',
      [sam.householdId, lea.userId])
    const b = await bilan(sam, lea)
    expect(leJour(b, '2027-03-05')).toMatchObject({ complete: false, energy_kcal: 0 })
  })
})

describe('la série compte les repas notés « rien » (A-9)', () => {
  it('un jour où l’on n’a noté que « rien » garde la série', async () => {
    const sam = await makeActor('bilan-serie')
    await repas(sam, '2027-03-05', 'dejeuner')
    await repas(sam, '2027-03-06', 'diner', { state: 'saute' })
    await repas(sam, '2027-03-07', 'dejeuner')
    await repas(sam, '2027-03-07', 'diner', { state: 'prevu', away: true })
    expect((await bilan(sam, sam))!.streak).toEqual({ days: 3, counts_today: false })
  })
})

describe('ce qu’on a jeté : les parts du foyer jetées dans la période (spec § 7)', () => {
  it('compte les jets de la période, de tout le foyer ; ni ceux d’aujourd’hui, ni d’avant, ni d’un autre foyer', async () => {
    const sam = await makeActor('bilan-jete-sam')
    const lea = await membre(sam, 'bilan-jete-lea')
    const eve = await makeActor('bilan-jete-eve')
    const lu = await enTransaction(async () => {
      await jeteeA(sam, '2027-03-01T00:05:00+01:00')
      await jeteeA(lea, '2027-03-07T23:55:00+01:00')
      await jeteeA(sam, '2027-02-28T23:55:00+01:00')
      await jeteeA(sam, '2027-03-08T07:30:00+01:00')
      await jeteeA(eve, '2027-03-04T12:00:00+01:00')
      return {
        semaine: await litDansLaTransaction(sam, sam.userId, 'last_7_days', LUNDI_8H),
        deLea: await litDansLaTransaction(sam, lea.userId, 'last_7_days', LUNDI_8H),
        mois: await litDansLaTransaction(sam, sam.userId, 'last_28_days', LUNDI_8H),
      }
    })
    expect(lu.semaine!.discarded).toBe(2)
    expect(lu.deLea!.discarded).toBe(2)
    expect(lu.mois!.discarded).toBe(3)
  })

  it('une part rendue au frigo par « Annuler » n’est plus jetée', async () => {
    const sam = await makeActor('bilan-jete-annule')
    const b = await enTransaction(async () => {
      await jeteeA(sam, '2027-03-04T12:00:00+01:00')
      await proprietaire.query(
        `update public.portion set state = 'au_frais' where household_id = $1`, [sam.householdId])
      return litDansLaTransaction(sam, sam.userId, 'last_7_days', LUNDI_8H)
    })
    expect(b!.discarded).toBe(0)
  })
})
