/**
 * La porte du frigo et la chose à faire (plan Semaine et Frigo, W8a, MS4b1 ; spec § 4.4, § 4.6, § 8).
 *
 * `private.etat_du_frigo` compte la porte (et, en W17, la tuile Frigo d'« Aujourd'hui ») : les parts encore à manger,
 * leurs plats, les parts à jeter, les parts à sortir. `private.chose_a_faire_du_foyer` rend la chose la plus pressée du
 * foyer, un plat à la fois, dans un ordre total : « Tu l'as mangée ? », puis jeter, sortir, « Et ta part de… ? ».
 * Les fonctions reçoivent l'instant : aucun cas ne dépend de l'horloge. Chaque cas tourne dans une transaction annulée.
 *
 * « Maintenant » est le dimanche 15 novembre 2026 à 18 h (Paris = UTC+1) : « Sors… » est ouvert pour lundi.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const MAINTENANT = '2026-11-15T18:00:00+01:00'
const AUJOURDHUI = '2026-11-15'
const DEMAIN = '2026-11-16'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('frigo-sam')
  voisin = await makeActor('frigo-voisin')
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `frigo-lea-${Date.now()}@test.local`, password: 'test-password-12345', email_confirm: true })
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

type Etat = Record<string, any>

const porte = async (instant = MAINTENANT, foyer = sam.householdId) => (await c.query(
  'select private.etat_du_frigo($1, $2) as etat', [foyer, instant])).rows[0].etat as Etat
const chose = async (instant = MAINTENANT, foyer = sam.householdId) => (await c.query(
  'select private.chose_a_faire_du_foyer($1, $2) as chose', [foyer, instant])).rows[0].chose as Etat | null

/** Les identifiants de plat sont tirés dans l'ordre : le départage par plat se lit sans dépendre du hasard. */
const PLAT_1 = '00000000-0000-4000-8000-000000000001'
const PLAT_2 = '00000000-0000-4000-8000-000000000002'
const PLAT_3 = '00000000-0000-4000-8000-000000000003'

type Part = { plat?: string, label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string,
  cooked_on?: string, taken_out_on?: string | null, recette?: string | null, foyer?: string }
async function unePart({ plat = PLAT_1, label = 'Lasagnes', location = 'frigo', state = 'au_frais', due_on,
  cooked_on = '2026-11-14', taken_out_on = null, recette = null, foyer = sam.householdId }: Part) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       taken_out_on, recipe_id, dish_id)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, $6, $7, $8, $9)
    returning id`, [foyer, label, location, state, due_on, cooked_on, taken_out_on, recette, plat])
  return p.id as string
}

async function desParts(n: number, part: Part) {
  const ids: string[] = []
  for (let i = 0; i < n; i++) ids.push(await unePart(part))
  return ids.sort()
}

async function uneCase(portion: string | null, { day, meal = 'diner', state = 'prevu', personne = sam.userId }:
  { day: string, meal?: string, state?: string, personne?: string }) {
  const { rows: [s] } = await c.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)
    values ($1, $2, $3, $4, $5, case when $5 = 'mange' then timestamptz '2026-11-12T19:00Z' end, $6)
    returning id`, [sam.householdId, personne, day, meal, state, portion])
  return s.id as string
}

const enAttente = (portion: string, { day = '2026-11-14', meal = 'diner', personne = sam.userId } = {}) => c.query(
  `insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
   values ($1, $2, $3, $4, $5, '2026-11-15T09:00Z')`, [portion, sam.householdId, personne, day, meal])

async function uneRecette(freezable: boolean | null) {
  const { rows: [r] } = await c.query(
    `insert into public.recipe (title, freezable) values ('Lasagnes', $1) returning id`, [freezable])
  return r.id as string
}

const versionDeLaPart = async (id: string) =>
  (await c.query('select version from public.portion where id = $1', [id])).rows[0].version as number
const versionDeLaCase = async (id: string) =>
  (await c.query('select version from public.meal_slot where id = $1', [id])).rows[0].version as number

/** Règle la chose à faire comme la personne le ferait, et rend les choses dans l'ordre où elles sont venues. */
async function toutesLesChoses(instant = MAINTENANT) {
  const vues: Etat[] = []
  for (let suivante = await chose(instant); suivante; suivante = await chose(instant)) {
    vues.push(suivante)
    expect(vues.length, 'la chose à faire ne change pas une fois réglée').toBeLessThan(20)
    const ids = suivante.portion_ids as string[]
    switch (suivante.kind) {
      case 'ask_eaten':
      case 'discard':
        await c.query(`update public.portion set state = 'jetee' where id = any($1)`, [ids])
        break
      case 'take_out':
        await c.query(`update public.portion set location = 'frigo', state = 'decongelee' where id = any($1)`, [ids])
        break
      case 'ask_fate':
        await c.query('delete from public.part_fate_pending where portion_id = any($1)', [ids])
        break
      default:
        throw new Error(`chose inconnue : ${suivante.kind}`)
    }
  }
  return vues
}

describe('la porte du frigo (§ 8, plan W8 : le même calcul que la tuile)', () => {
  it('un foyer sans part : « Vide »', () => annule(async () => {
    expect(await porte()).toEqual({ state: 'empty', portions: 0, dishes: 0, to_take_out: 0, to_discard: 0,
      single_dish: null })
  }))

  it('un seul plat compte ses parts au frigo, sorties et au congélateur, avec son nom court', () => annule(async () => {
    await unePart({ due_on: '2026-11-18' })
    await unePart({ due_on: '2026-11-17', state: 'decongelee', taken_out_on: AUJOURDHUI })
    await unePart({ due_on: '2027-02-13', location: 'congelateur' })
    expect(await porte()).toEqual({ state: 'ok', portions: 3, dishes: 1, to_take_out: 0, to_discard: 0,
      single_dish: { short_name: 'Lasagnes', portions: 3 } })
  }))

  it('plusieurs plats : leur nombre, sans plat unique', () => annule(async () => {
    await unePart({ due_on: '2026-11-18' })
    await unePart({ due_on: '2026-11-18', plat: PLAT_2, label: 'Chili' })
    expect(await porte()).toMatchObject({ state: 'ok', portions: 2, dishes: 2, single_dish: null })
  }))

  it('une part passe « à jeter » à 0 h, heure de Paris : elle n’est plus comptée parmi les parts', () => annule(async () => {
    await unePart({ due_on: DEMAIN })
    expect(await porte('2026-11-15T23:59:59+01:00')).toMatchObject({ state: 'ok', portions: 1, to_discard: 0 })
    expect(await porte('2026-11-16T00:00:00+01:00')).toEqual({ state: 'to_discard', portions: 0, dishes: 0,
      to_take_out: 0, to_discard: 1, single_dish: null })
  }))

  it('« à jeter » compte toutes les parts à jeter, celle liée à un repas passé pas noté comprise', () => annule(async () => {
    await uneCase(await unePart({ due_on: '2026-11-13' }), { day: '2026-11-12' })
    await unePart({ due_on: '2026-11-14', plat: PLAT_2, label: 'Chili', location: 'congelateur' })
    await unePart({ due_on: '2026-11-15', plat: PLAT_3, label: 'Curry', state: 'decongelee', taken_out_on: '2026-11-13' })
    await unePart({ due_on: '2026-11-18' })
    expect(await porte()).toMatchObject({ state: 'to_discard', portions: 1, dishes: 1, to_discard: 3 })
  }))

  it('« à sortir » compte toutes les parts dues (curry 2 + chili 2 = 4), dès 17 h la veille', () => annule(async () => {
    for (const [plat, label, meal] of [[PLAT_1, 'Curry', 'dejeuner'], [PLAT_2, 'Chili', 'diner']]) {
      for (const personne of [sam.userId, lea]) {
        await uneCase(await unePart({ plat, label, location: 'congelateur', due_on: '2027-02-01' }),
          { day: DEMAIN, meal, personne })
      }
    }
    expect(await porte('2026-11-15T16:59:59+01:00')).toMatchObject({ state: 'ok', to_take_out: 0 })
    expect(await porte()).toEqual({ state: 'to_take_out', portions: 4, dishes: 2, to_take_out: 4, to_discard: 0,
      single_dish: null })
  }))

  it('« à jeter » passe avant « à sortir »', () => annule(async () => {
    await uneCase(await unePart({ location: 'congelateur', due_on: '2027-02-01' }), { day: DEMAIN })
    await unePart({ due_on: AUJOURDHUI, plat: PLAT_2 })
    expect(await porte()).toMatchObject({ state: 'to_discard', to_take_out: 1, to_discard: 1 })
  }))

  it('ni les parts mangées ou jetées, ni celles d’un autre foyer', () => annule(async () => {
    await unePart({ due_on: '2026-11-18', state: 'mangee' })
    await unePart({ due_on: '2026-11-13', state: 'jetee' })
    await unePart({ due_on: '2026-11-18', foyer: voisin.householdId })
    await unePart({ due_on: '2026-11-13', foyer: voisin.householdId })
    expect(await porte()).toMatchObject({ state: 'empty', portions: 0, to_discard: 0 })
  }))
})

describe('pourquoi une part ne va pas au congélateur (§ 4.2, D20 ; la recette avant la cuisson)', () => {
  it.each([
    ['une part bonne du frigo, cuite hier', {}, null],
    ['une recette sans avis', { recette: null }, null],
    ['une part mangée', { state: 'mangee' }, 'eaten'],
    ['une part jetée', { state: 'jetee' }, 'discarded'],
    ['une part à jeter (son dernier jour est passé)', { due_on: AUJOURDHUI }, 'to_discard'],
    ['une part déjà au congélateur', { location: 'congelateur' }, 'already_frozen'],
    ['une part sortie du congélateur', { state: 'decongelee' }, 'taken_out'],
    ['une recette qui ne se congèle pas', { recette: false }, 'not_freezable'],
    ['cuite il y a 2 jours tout juste', { cooked_on: '2026-11-13' }, null],
    ['cuite il y a 3 jours', { cooked_on: '2026-11-12' }, 'freeze_too_late'],
    ['une recette qui ne se congèle pas, cuite il y a 3 jours', { recette: false, cooked_on: '2026-11-12' },
      'not_freezable'],
  ] as const)('%s', (_cas, part, refus) => annule(async () => {
    const { location = 'frigo', state = 'au_frais', due_on = '2026-11-18', recette = true, cooked_on = '2026-11-14' } =
      part as { location?: string, state?: string, due_on?: string, recette?: boolean | null, cooked_on?: string }
    const { rows: [r] } = await c.query('select private.refus_de_congeler($1, $2, $3, $4, $5, $6) as refus',
      [location, state, due_on, recette === null ? null : await uneRecette(recette), cooked_on, AUJOURDHUI])
    expect(r.refus).toBe(refus)
  }))
})

describe('la chose à faire du foyer (§ 8, plan W8 : une chose = un plat, un ordre total)', () => {
  it('rien à faire : rien', () => annule(async () => {
    await unePart({ due_on: '2026-11-18' })
    expect(await chose()).toBeNull()
  }))

  it('« Tu l’as mangée mercredi soir ? » : la part à jeter liée à son repas, avec la case et sa version', () =>
    annule(async () => {
      const part = await unePart({ due_on: '2026-11-13' })
      const caseDuRepas = await uneCase(part, { day: '2026-11-11', personne: lea })
      expect(await chose()).toEqual({ kind: 'ask_eaten', dish_id: PLAT_1, dish_short_name: 'Lasagnes',
        portion_ids: [part], meal: { day: '2026-11-11', meal: 'dinner' }, person_id: lea,
        slot_version: await versionDeLaCase(caseDuRepas) })
    }))

  it('jeter : un plat et une origine à la fois, la date la plus ancienne d’abord', () => annule(async () => {
    const lasagnes = await desParts(2, { due_on: '2026-11-14' })
    const plusVieille = await unePart({ due_on: '2026-11-12' })
    const congelees = await desParts(1, { due_on: '2026-11-13', location: 'congelateur' })
    const chili = await desParts(1, { plat: PLAT_2, label: 'Chili', state: 'decongelee', taken_out_on: '2026-11-09',
      due_on: '2026-11-11' })
    expect(await toutesLesChoses()).toEqual([
      { kind: 'discard', dish_id: PLAT_2, dish_short_name: 'Chili', portion_ids: chili,
        origin: 'taken_out', due_on: '2026-11-11', taken_out_on: '2026-11-09' },
      { kind: 'discard', dish_id: PLAT_1, dish_short_name: 'Lasagnes', portion_ids: [plusVieille, ...lasagnes],
        origin: 'fridge', due_on: '2026-11-12', taken_out_on: null },
      { kind: 'discard', dish_id: PLAT_1, dish_short_name: 'Lasagnes', portion_ids: congelees,
        origin: 'freezer', due_on: '2026-11-13', taken_out_on: null },
    ])
  }))

  it('deux repas passés pas notés : le plus ancien d’abord, quel que soit le plat', () => annule(async () => {
    const recente = await unePart({ due_on: '2026-11-13' })
    await uneCase(recente, { day: '2026-11-13', meal: 'dejeuner' })
    const ancienne = await unePart({ plat: PLAT_2, label: 'Chili', due_on: '2026-11-14' })
    await uneCase(ancienne, { day: '2026-11-12', personne: lea })
    expect((await toutesLesChoses()).map(ch => [ch.kind, ch.portion_ids])).toEqual([
      ['ask_eaten', [ancienne]], ['ask_eaten', [recente]]])
  }))

  it('une part liée ne se jette pas avant sa question ; le lien tombe 7 jours après le repas', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-13' })
    await uneCase(part, { day: '2026-11-12' })
    expect(await chose('2026-11-19T23:59:59+01:00')).toMatchObject({ kind: 'ask_eaten', portion_ids: [part] })
    expect(await chose('2026-11-20T00:00:00+01:00')).toMatchObject({ kind: 'discard', portion_ids: [part],
      origin: 'fridge' })
  }))

  it('« Sors… » : toutes les parts dues, un plat et un repas à la fois, midi avant soir', () => annule(async () => {
    const curry: string[] = []
    const chili: string[] = []
    for (const personne of [sam.userId, lea]) {
      chili.push(await unePart({ plat: PLAT_1, label: 'Chili', location: 'congelateur', due_on: '2027-02-01' }))
      await uneCase(chili.at(-1)!, { day: DEMAIN, meal: 'diner', personne })
      curry.push(await unePart({ plat: PLAT_2, label: 'Curry', location: 'congelateur', due_on: '2027-02-01' }))
      await uneCase(curry.at(-1)!, { day: DEMAIN, meal: 'dejeuner', personne })
    }
    const sortir = (dish_id: string, dish_short_name: string, portion_ids: string[], meal: string) =>
      ({ kind: 'take_out', dish_id, dish_short_name, portion_ids: portion_ids.sort(), for: { day: DEMAIN, meal } })
    expect(await toutesLesChoses()).toEqual([sortir(PLAT_2, 'Curry', curry, 'lunch'),
      sortir(PLAT_1, 'Chili', chili, 'dinner')])
  }))

  it('deux plats à sortir pour le même repas : l’identifiant du plat les départage', () => annule(async () => {
    await uneCase(await unePart({ plat: PLAT_2, label: 'Curry', location: 'congelateur', due_on: '2027-02-01' }),
      { day: DEMAIN })
    await uneCase(await unePart({ plat: PLAT_1, label: 'Chili', location: 'congelateur', due_on: '2027-02-01' }),
      { day: DEMAIN, personne: lea })
    expect((await toutesLesChoses()).map(ch => ch.dish_id)).toEqual([PLAT_1, PLAT_2])
  }))

  it('« Et ta part de lasagnes ? » : la part, sa version, le repas, ce qui a été noté, et le congélateur permis',
    () => annule(async () => {
      const part = await unePart({ due_on: '2026-11-18', recette: await uneRecette(true) })
      await uneCase(null, { day: '2026-11-14', state: 'mange' })
      await enAttente(part)
      expect(await chose()).toEqual({ kind: 'ask_fate', dish_id: PLAT_1, dish_short_name: 'Lasagnes',
        portion_ids: [part], portion_version: await versionDeLaPart(part), meal: { day: '2026-11-14', meal: 'dinner' },
        person_id: sam.userId, noted: 'eaten_other', freeze: 'yes', freeze_refusal: null })
    }))

  it.each([
    ['une recette sans avis : à vérifier', { recette: null }, 'check', null],
    ['une part sortie du congélateur', { state: 'decongelee', taken_out_on: '2026-11-14' }, 'no', 'taken_out'],
    ['une recette qui ne se congèle pas', { recette: false }, 'no', 'not_freezable'],
  ] as const)('« Au congélateur » pour %s', (_cas, part, freeze, refusal) => annule(async () => {
    const recette = 'recette' in part && part.recette !== null ? await uneRecette(part.recette) : null
    const id = await unePart({ ...part, recette, due_on: '2026-11-17' })
    await uneCase(null, { day: '2026-11-14', state: 'saute' })
    await enAttente(id)
    expect(await chose()).toMatchObject({ kind: 'ask_fate', noted: 'nothing_eaten', freeze, freeze_refusal: refusal })
  }))

  it('une part en attente dont la date est passée est à jeter, sans question', () => annule(async () => {
    const part = await unePart({ due_on: AUJOURDHUI })
    await enAttente(part)
    expect(await toutesLesChoses()).toEqual([expect.objectContaining({ kind: 'discard', portion_ids: [part] })])
  }))

  it('l’ordre entier : « Tu l’as mangée ? », jeter, sortir, « Et ta part ? »', () => annule(async () => {
    const enDevenir = await unePart({ plat: PLAT_3, label: 'Gratin', due_on: '2026-11-18' })
    await enAttente(enDevenir)
    await uneCase(await unePart({ plat: PLAT_2, label: 'Curry', location: 'congelateur', due_on: '2027-02-01' }),
      { day: DEMAIN })
    await unePart({ due_on: '2026-11-10' })
    await uneCase(await unePart({ due_on: '2026-11-14' }), { day: '2026-11-13', personne: lea })
    expect((await toutesLesChoses()).map(ch => ch.kind)).toEqual(['ask_eaten', 'discard', 'take_out', 'ask_fate'])
  }))

  it('une chose porte 50 parts au plus, les plus anciennes', () => annule(async () => {
    const vieilles = await desParts(50, { due_on: '2026-11-12' })
    await unePart({ due_on: '2026-11-13' })
    expect((await chose())!.portion_ids).toEqual(vieilles)
  }))

  it('les parts d’un autre foyer ne donnent rien à faire', () => annule(async () => {
    await unePart({ due_on: '2026-11-13', foyer: voisin.householdId })
    expect(await chose()).toBeNull()
  }))
})
