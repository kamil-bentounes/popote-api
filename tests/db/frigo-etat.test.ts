/**
 * Le frigo (plan Semaine et Frigo, W8a et W8b, MS4b1 et MS4b2 ; spec § 4.4, § 4.6, § 8, § 9).
 *
 * `private.etat_du_frigo` compte la porte (et, en W17, la tuile Frigo d'« Aujourd'hui ») : les parts encore à manger,
 * leurs plats, les parts à jeter, les parts à sortir. `private.chose_a_faire_du_foyer` rend la chose la plus pressée du
 * foyer, un plat à la fois, dans un ordre total : « Tu l'as mangée ? », puis jeter, sortir, « Et ta part de… ? ».
 * Ces helpers reçoivent l'instant : aucun cas ne dépend de l'horloge. Les points d'entrée de l'écran
 * (`public.frigo_etat`, `plat_detail`, `selection_de_parts`) lisent l'heure de la base (`popote.maintenant`) et
 * l'appelant (`auth.uid()`) : chaque cas les pose, en rôle `authenticated`. Chaque cas tourne dans une transaction
 * annulée.
 *
 * « Maintenant » est le dimanche 15 novembre 2026 à 18 h (Paris = UTC+1) : « Sors… » est ouvert pour lundi.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { connexion } from './helpers/pg'

const MAINTENANT = '2026-11-15T18:00:00+01:00'
const AUJOURDHUI = '2026-11-15'
const DEMAIN = '2026-11-16'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let orphelin: string
/** La photo d'une recette ne s'écrit que par le service (`tg_recipe_photo`) : elle naît hors des transactions. */
let recetteEnPhoto: string

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('frigo-sam')
  voisin = await makeActor('frigo-voisin')
  orphelin = (await makeOrphan()).userId
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `frigo-lea-${Date.now()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: sam.householdId, display_name: 'Léa' }))
    .error).toBeNull()
  lea = u!.user.id
  const { data: r, error: e } = await db.from('recipe')
    .insert({ title: 'Lasagnes', freezable: true, image_url: 'https://exemple.test/lasagnes.jpg' }).select('id').single()
  expect(e).toBeNull()
  recetteEnPhoto = r!.id
})
afterAll(async () => {
  await admin().from('recipe').delete().eq('id', recetteEnPhoto)
  await c.end()
})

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
  cooked_on?: string, taken_out_on?: string | null, recette?: string | null, foyer?: string, pour?: string | null,
  source?: 'session' | 'manuel' | 'achete', id?: string }
async function unePart({ plat = PLAT_1, label = 'Lasagnes', location = 'frigo', state = 'au_frais', due_on,
  cooked_on = '2026-11-14', taken_out_on = null, recette = null, foyer = sam.householdId, pour = null,
  source = 'session', id }: Part) {
  const { rows: [p] } = await c.query(`insert into public.portion
      (id, household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on,
       cooked_on, taken_out_on, recipe_id, dish_id, for_user_id, source)
    values (coalesce($12::uuid, gen_random_uuid()), $1, $2, 400, 480, 31, 4, 40, 20, $3, $4,
            case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end, $5, $6, $7, $8, $9, $10, $11)
    returning id`, [foyer, label, location, state, due_on, cooked_on, taken_out_on, recette, plat, pour, source, id ?? null])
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

  it('un seul plat à manger et des parts à jeter d’un autre plat : pas de plat unique, sinon on lirait ses parts à jeter',
    () => annule(async () => {
      await desParts(2, { due_on: '2026-11-19', label: 'Clafoutis' })
      await unePart({ due_on: '2026-11-14', plat: PLAT_2, label: 'Tarte aux pommes' })
      expect(await porte()).toEqual({ state: 'to_discard', portions: 2, dishes: 1, to_take_out: 0, to_discard: 1,
        single_dish: null })
    }))

  it('les parts à jeter du plat unique le gardent : « 2 parts de clafoutis, 1 à jeter »', () => annule(async () => {
    await desParts(2, { due_on: '2026-11-19', label: 'Clafoutis' })
    await unePart({ due_on: '2026-11-14', label: 'Clafoutis' })
    expect(await porte()).toEqual({ state: 'to_discard', portions: 2, dishes: 1, to_take_out: 0, to_discard: 1,
      single_dish: { short_name: 'Clafoutis', portions: 2 } })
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

/** L'écran tel que la route le lit, dans la transaction du cas : l'heure de la base, l'appelant, le rôle des clients. */
async function commeUnMembre(sql: string, params: unknown[],
  { instant = MAINTENANT, appelant = sam.userId as string | null } = {}) {
  await c.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [JSON.stringify(appelant ? { sub: appelant, role: 'authenticated' } : { role: 'authenticated' }), instant])
  await c.query('set local role authenticated')
  // une erreur laisse la transaction en échec : `annule` la défait, rôle compris
  const { rows: [r] } = await c.query(sql, params)
  await c.query('reset role')
  return r.r as Etat | null
}
type Lecture = { instant?: string, appelant?: string | null }
const frigo = (arrival: string | null = null, lecture: Lecture = {}) =>
  commeUnMembre('select public.frigo_etat($1) as r', [arrival], lecture)
const fiche = (plat: string, lecture: Lecture = {}) =>
  commeUnMembre('select public.plat_detail($1) as r', [plat], lecture)
const selection = (plat: string, geste: string, nombre: number, lecture: Lecture = {}) =>
  commeUnMembre('select public.selection_de_parts($1, $2, $3) as r', [plat, geste, nombre], lecture)

async function unProduit({ label, location = 'frigo', expires_at = null, quantity = null, unit = null,
  foyer = sam.householdId }: { label: string, location?: 'frigo' | 'congelateur' | 'placard',
  expires_at?: string | null, quantity?: number | null, unit?: string | null, foyer?: string }) {
  const { rows: [s] } = await c.query(`insert into public.stock_item
      (household_id, label, quantity, unit, location, expires_at, frozen_at)
    values ($1, $2, $3, $4, $5, $6, case when $5 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end)
    returning id`, [foyer, label, quantity, unit, location, expires_at])
  return s.id as string
}

describe('le frigo en une lecture : public.frigo_etat (§ 8)', () => {
  it('sans personne connectée, ou pour une personne sans foyer : rien', () => annule(async () => {
    await unePart({ due_on: '2026-11-18' })
    expect(await frigo(null, { appelant: null })).toBeNull()
    expect(await frigo(null, { appelant: orphelin })).toBeNull()
  }))

  it('la porte est `etat_du_frigo` au même instant ; `server_now` est l’heure de la base', () => annule(async () => {
    await uneCase(await unePart({ location: 'congelateur', due_on: '2027-02-01' }), { day: DEMAIN })
    await unePart({ due_on: AUJOURDHUI, plat: PLAT_2, label: 'Chili' })
    await desParts(3, { due_on: '2026-11-18', plat: PLAT_3, label: 'Gratin' })
    const e = (await frigo())!
    expect(e.door).toEqual(await porte())
    expect(e.door).toMatchObject({ state: 'to_discard', portions: 4, to_take_out: 1, to_discard: 1 })
    expect(new Date(e.server_now).toISOString()).toBe(new Date(MAINTENANT).toISOString())
  }))

  it('la bulle 1 est la chose à faire du foyer : « Tu l’as mangée mercredi soir ? » plutôt que « Jeté » seul',
    () => annule(async () => {
      await uneCase(await unePart({ due_on: '2026-11-13' }), { day: '2026-11-11', personne: lea })
      await unePart({ due_on: '2026-11-10', plat: PLAT_2, label: 'Chili' })
      const bulle = (await frigo())!.bubble
      expect(bulle).toEqual(await chose())
      expect(bulle).toMatchObject({ kind: 'ask_eaten', meal: { day: '2026-11-11', meal: 'dinner' } })
    }))

  it('la bulle 2 : « Sors… », un plat à la fois, quand on arrive par le rappel aussi', () => annule(async () => {
    await uneCase(await unePart({ location: 'congelateur', due_on: '2027-02-01' }), { day: DEMAIN })
    await uneCase(await unePart({ location: 'congelateur', due_on: '2027-02-01', plat: PLAT_2, label: 'Chili' }),
      { day: DEMAIN, personne: lea })
    expect((await frigo())!.bubble).toMatchObject({ kind: 'take_out', dish_id: PLAT_1 })
    expect((await frigo('take_out_reminder'))!.bubble).toMatchObject({ kind: 'take_out', dish_id: PLAT_1 })
  }))

  it('la bulle 3 : « Et ta part de lasagnes ? » reste tant qu’elle n’a pas de réponse', () => annule(async () => {
    const part = await unePart({ due_on: '2026-11-25' })
    await uneCase(null, { day: '2026-11-14', state: 'mange' })
    await enAttente(part)
    expect((await frigo())!.bubble).toMatchObject({ kind: 'ask_fate', portion_ids: [part], noted: 'eaten_other' })
    expect((await frigo(null, { instant: '2026-11-20T12:00:00+01:00' }))!.bubble)
      .toMatchObject({ kind: 'ask_fate', portion_ids: [part] })
    await unePart({ due_on: DEMAIN, plat: PLAT_2, label: 'Gratin' })
    expect((await frigo())!.bubble).toMatchObject({ kind: 'ask_fate', portion_ids: [part] })
    await c.query('delete from public.part_fate_pending where portion_id = $1', [part])
    expect((await frigo())!.bubble).toMatchObject({ kind: 'eat_today', dish_id: PLAT_2 })
  }))

  it('la bulle 4 : les parts du frigo à manger aujourd’hui, d’un plat, que rien ne prévoit ce soir', () =>
    annule(async () => {
      await uneCase(await unePart({ due_on: DEMAIN }), { day: AUJOURDHUI })
      const gratin = await desParts(2, { due_on: DEMAIN, plat: PLAT_2, label: 'Gratin' })
      await unePart({ due_on: DEMAIN, plat: PLAT_3, label: 'Curry' })
      await unePart({ due_on: DEMAIN, plat: PLAT_1, location: 'congelateur' })
      expect((await frigo())!.bubble).toEqual({ kind: 'eat_today', dish_id: PLAT_2, dish_short_name: 'Gratin',
        portion_ids: gratin })
    }))

  it('la bulle 4 se tait quand le repas du moment de l’appelant est déjà noté : « Je la mange ce soir » serait refusé',
    () => annule(async () => {
      await desParts(2, { due_on: DEMAIN, plat: PLAT_2, label: 'Gratin' })
      const soir = await uneCase(null, { day: AUJOURDHUI, state: 'mange' })
      expect((await frigo())!.bubble).toEqual({ kind: 'all_fresh' })
      expect((await frigo(null, { appelant: lea }))!.bubble).toMatchObject({ kind: 'eat_today', dish_id: PLAT_2 })
      expect((await frigo(null, { instant: '2026-11-15T12:00:00+01:00' }))!.bubble)
        .toMatchObject({ kind: 'eat_today', dish_id: PLAT_2 })
      await c.query(`update public.meal_slot set state = 'saute', eaten_at = null where id = $1`, [soir])
      expect((await frigo())!.bubble).toEqual({ kind: 'all_fresh' })
    }))

  it('la bulle 5 : « Rien à jeter ! », ou « Rien à sortir. » quand on arrive par le rappel', () => annule(async () => {
    await unePart({ due_on: '2026-11-18' })
    expect((await frigo())!.bubble).toEqual({ kind: 'all_fresh' })
    expect((await frigo('take_out_reminder'))!.bubble).toEqual({ kind: 'nothing_to_take_out' })
    await unePart({ due_on: DEMAIN, plat: PLAT_2, label: 'Gratin' })
    expect((await frigo('take_out_reminder'))!.bubble).toMatchObject({ kind: 'eat_today' })
  }))

  it('une arrivée inconnue est refusée', () => annule(async () => {
    await expect(frigo('ailleurs')).rejects.toMatchObject({ code: '22023' })
  }))

  it('une carte par plat et par lieu : une part sortie est au frigo, une part à jeter compte à part', () =>
    annule(async () => {
      await desParts(2, { due_on: '2026-11-18', recette: recetteEnPhoto })
      await unePart({ due_on: '2026-11-17', state: 'decongelee', taken_out_on: AUJOURDHUI })
      await unePart({ due_on: AUJOURDHUI })
      await desParts(3, { due_on: '2027-02-01', location: 'congelateur' })
      const { fridge, freezer, pantry } = (await frigo())!.places
      expect(fridge.dishes).toEqual([{ dish_id: PLAT_1, short_name: 'Lasagnes', image_id: recetteEnPhoto, portions: 3,
        to_discard: 1, urgency: { code: 'taken_out_today' }, take_out: null, cooked_on: '2026-11-14' }])
      expect(freezer.dishes).toEqual([{ dish_id: PLAT_1, short_name: 'Lasagnes', image_id: null, portions: 3,
        to_discard: 0, urgency: { code: 'freezer_until', until: '2027-02-01' }, take_out: null,
        cooked_on: '2026-11-14' }])
      expect(pantry).toEqual({ products: [] })
    }))

  it('le mot d’urgence est celui des parts bonnes que la carte compte : « 1 à jeter » le dit déjà ; « à jeter » quand toutes le sont',
    () => annule(async () => {
      await desParts(2, { due_on: '2026-11-19' })
      await unePart({ due_on: AUJOURDHUI })
      await unePart({ due_on: '2026-11-14', plat: PLAT_2, label: 'Chili' })
      expect((await frigo())!.places.fridge.dishes.map((d: Etat) => [d.dish_id, d.portions, d.to_discard, d.urgency]))
        .toEqual([
          [PLAT_2, 0, 1, { code: 'to_discard', since: '2026-11-14' }],
          [PLAT_1, 2, 1, { code: 'days_left', days: 4 }],
        ])
    }))

  it('les plats les plus pressés d’abord, chacun avec le mot de sa part la plus pressée', () => annule(async () => {
    await unePart({ due_on: '2026-11-19' })
    await unePart({ due_on: '2026-11-18' })
    await unePart({ due_on: '2026-11-17', plat: PLAT_2, label: 'Chili', recette: await uneRecette(true) })
    await unePart({ due_on: '2026-11-19', plat: PLAT_3, label: 'Curry' })
    await unePart({ due_on: DEMAIN, plat: PLAT_3, label: 'Curry' })
    expect((await frigo())!.places.fridge.dishes.map((d: Etat) => [d.dish_id, d.portions, d.urgency, d.image_id]))
      .toEqual([
        [PLAT_3, 2, { code: 'eat_today' }, null],
        [PLAT_2, 1, { code: 'last_day_tomorrow' }, null],
        [PLAT_1, 2, { code: 'days_left', days: 3 }, null],
      ])
  }))

  it('« 2 à sortir mardi soir » : les parts congelées du premier repas à venir qui peut encore les attendre', () =>
    annule(async () => {
      for (const personne of [sam.userId, lea]) {
        await uneCase(await unePart({ location: 'congelateur', due_on: '2027-02-01' }), { day: '2026-11-18', personne })
      }
      await uneCase(await unePart({ location: 'congelateur', due_on: '2027-02-01' }), { day: '2026-11-19' })
      await uneCase(await unePart({ location: 'congelateur', due_on: '2027-02-01' }), { day: AUJOURDHUI })
      await uneCase(await unePart({ location: 'congelateur', due_on: '2026-11-17' }), { day: '2026-11-17' })
      const [carte] = (await frigo())!.places.freezer.dishes
      expect(carte).toMatchObject({ portions: 5, take_out: { count: 2, day: '2026-11-17' } })
    }))

  it('les produits de chaque lieu, la date la plus proche d’abord, « à vérifier » une fois la date passée', () =>
    annule(async () => {
      const oeufs = await unProduit({ label: 'Œufs', quantity: 6 })
      const skyr = await unProduit({ label: 'Skyr', quantity: 3, unit: 'pots', expires_at: '2026-11-20T22:59:59Z' })
      const lait = await unProduit({ label: 'Lait', quantity: 1, unit: 'L', expires_at: '2026-11-14T22:59:59Z' })
      const epinards = await unProduit({ label: 'Épinards', quantity: 800, unit: 'g',
        expires_at: '2026-11-15T22:59:59Z' })
      const pois = await unProduit({ label: 'Petits pois', location: 'congelateur',
        expires_at: '2027-01-30T12:00:00Z' })
      const riz = await unProduit({ label: 'Riz', location: 'placard', quantity: 1, unit: 'kg' })
      const huile = await unProduit({ label: 'Huile d’olive', location: 'placard' })
      const { fridge, freezer, pantry } = (await frigo())!.places
      expect(fridge).toEqual({ dishes: [], products: [
        { product_id: lait, version: 1, label: 'Lait', quantity: 1, unit: 'L', due_on: AUJOURDHUI,
          to_check: true },
        { product_id: epinards, version: 1, label: 'Épinards', quantity: 800, unit: 'g', due_on: DEMAIN,
          to_check: false },
        { product_id: skyr, version: 1, label: 'Skyr', quantity: 3, unit: 'pots', due_on: '2026-11-21',
          to_check: false },
        { product_id: oeufs, version: 1, label: 'Œufs', quantity: 6, unit: null, due_on: null, to_check: false },
      ] })
      expect(freezer.products).toEqual([{ product_id: pois, version: 1, label: 'Petits pois', quantity: null,
        unit: null, due_on: '2027-01-31', to_check: false }])
      expect(pantry.products.map((p: Etat) => p.product_id)).toEqual([huile, riz])
    }))

  it('un foyer vide : trois onglets vides ; rien d’un autre foyer', () => annule(async () => {
    await unePart({ due_on: '2026-11-18', foyer: voisin.householdId })
    await unProduit({ label: 'Skyr', foyer: voisin.householdId })
    expect((await frigo())!.places).toEqual({ fridge: { dishes: [], products: [] },
      freezer: { dishes: [], products: [] }, pantry: { products: [] } })
  }))
})

describe('la fiche d’un plat : public.plat_detail (§ 9)', () => {
  it('le même rien pour un plat inconnu, d’un autre foyer, sans part vivante, ou sans personne connectée', () =>
    annule(async () => {
      await unePart({ due_on: '2026-11-18', foyer: voisin.householdId, plat: PLAT_2 })
      await unePart({ due_on: '2026-11-18', state: 'mangee', plat: PLAT_3 })
      await unePart({ due_on: '2026-11-18' })
      expect(await fiche(PLAT_2)).toBeNull()
      expect(await fiche(PLAT_3)).toBeNull()
      expect(await fiche('00000000-0000-4000-8000-0000000000ff')).toBeNull()
      expect(await fiche(PLAT_1, { appelant: null })).toBeNull()
      expect(await fiche(PLAT_1, { appelant: orphelin })).toBeNull()
      expect(await fiche(PLAT_1, { appelant: voisin.userId })).toBeNull()
    }))

  it('le plat, puis chaque part vivante, la plus pressée d’abord, avec son repas prévu et ses gestes', () =>
    annule(async () => {
      const prevue = await unePart({ due_on: '2026-11-18', recette: recetteEnPhoto, pour: lea })
      const caseDuRepas = await uneCase(prevue, { day: '2026-11-17', personne: lea })
      const congelee = await unePart({ due_on: '2027-02-01', location: 'congelateur', cooked_on: '2026-11-13' })
      await unePart({ due_on: '2026-11-18', state: 'mangee' })
      await unePart({ due_on: '2026-11-13', state: 'jetee' })
      expect(await fiche(PLAT_1)).toEqual({
        dish: { dish_id: PLAT_1, label: 'Lasagnes', short_name: 'Lasagnes', image_id: recetteEnPhoto,
          recipe_id: recetteEnPhoto, bought: false, cooked_on: '2026-11-13' },
        portions: [
          { portion_id: prevue, version: await versionDeLaPart(prevue), for_person_id: lea, grams: 400, kcal: 480,
            protein_g: 31, values_unknown: false, values_estimated: false, place: 'fridge', state: 'fridge', due_on: '2026-11-18',
            urgency: { code: 'days_left', days: 3 },
            planned_on: { day: '2026-11-17', meal: 'dinner', person_id: lea,
              slot_version: await versionDeLaCase(caseDuRepas) },
            cooked_on: '2026-11-14',
            allowed: { eat: true, freeze: 'yes', take_out: false, discard: true, correct: true, remove: true,
              ate_expired: false },
            take_out_releases_meal: false },
          { portion_id: congelee, version: await versionDeLaPart(congelee), for_person_id: null, grams: 400, kcal: 480,
            protein_g: 31, values_unknown: false, values_estimated: false, place: 'freezer', state: 'freezer', due_on: '2027-02-01',
            urgency: { code: 'freezer_until', until: '2027-02-01' }, planned_on: null, cooked_on: '2026-11-13',
            allowed: { eat: true, freeze: 'no', take_out: true, discard: true, correct: true, remove: true,
              ate_expired: false },
            take_out_releases_meal: false },
        ] })
    }))

  it('chaque part dit si « Sortir » lui retirerait son repas : seule une part congelée prévue le jour où, sortie, elle serait à jeter, ou après',
    () => annule(async () => {
      // Sortie ce dimanche, une part est à jeter mardi (`durees_de_garde().sortie`) : elle tient jusqu'à lundi soir.
      const congelee = () => unePart({ due_on: '2027-02-01', location: 'congelateur' })
      const lundiSoir = await congelee()
      await uneCase(lundiSoir, { day: DEMAIN })
      const mardiMidi = await congelee()
      await uneCase(mardiMidi, { day: '2026-11-17', meal: 'dejeuner', personne: lea })
      const libre = await congelee()
      const auFrigo = await unePart({ due_on: '2026-11-20' })
      await uneCase(auFrigo, { day: '2026-11-19' })
      const { portions } = (await fiche(PLAT_1))!
      const perd = new Map(portions.map((p: Etat) => [p.portion_id, p.take_out_releases_meal]))
      expect(perd).toEqual(new Map([[lundiSoir, false], [mardiMidi, true], [libre, false], [auFrigo, false]]))
    }))

  it('les parts vont de la plus pressée à la moins pressée ; une part sur deux repas montre le premier', () =>
    annule(async () => {
      const dates = ['2026-11-19', '2026-11-16', '2027-02-01', '2026-11-18', '2026-11-17']
      for (const due_on of dates) await unePart({ due_on })
      const surDeuxRepas = await unePart({ due_on: '2026-11-20' })
      await uneCase(surDeuxRepas, { day: '2026-11-18', meal: 'dejeuner' })
      await uneCase(surDeuxRepas, { day: '2026-11-17', personne: lea })
      const { portions } = (await fiche(PLAT_1))!
      expect(portions.map((p: Etat) => p.due_on)).toEqual([...dates, '2026-11-20'].sort())
      expect(portions.at(-2).planned_on).toMatchObject({ day: '2026-11-17', meal: 'dinner', person_id: lea })
    }))

  it('à date égale, les parts libres d’abord, puis les prévues dans l’ordre de leur repas', () => annule(async () => {
    // les identifiants vont à rebours des repas : sans la règle, le départage par identifiant les mélangerait
    const part = (id: string) => unePart({ due_on: '2026-11-19', id: `00000000-0000-4000-8000-00000000000${id}` })
    const samediMidiDeSam = await part('a')
    await uneCase(samediMidiDeSam, { day: '2026-11-19', meal: 'dejeuner' })
    const samediMidiDeLea = await part('b')
    await uneCase(samediMidiDeLea, { day: '2026-11-19', meal: 'dejeuner', personne: lea })
    const demainSoir = await part('c')
    await uneCase(demainSoir, { day: DEMAIN })
    const ceSoir = await part('d')
    await uneCase(ceSoir, { day: AUJOURDHUI })
    const libre = await part('e')
    const { portions } = (await fiche(PLAT_1))!
    expect(portions.map((p: Etat) => p.portion_id))
      .toEqual([libre, ceSoir, demainSoir, samediMidiDeSam, samediMidiDeLea])
  }))

  it('un plat acheté le dit', () => annule(async () => {
    await unePart({ due_on: '2026-11-17', source: 'achete', cooked_on: AUJOURDHUI })
    expect((await fiche(PLAT_1))!.dish).toMatchObject({ bought: true, cooked_on: AUJOURDHUI, recipe_id: null,
      image_id: null })
  }))

  it('une recette sans photo : le lien vers la recette, sans image', () => annule(async () => {
    const recette = await uneRecette(true)
    await unePart({ due_on: '2026-11-17', recette })
    expect((await fiche(PLAT_1))!.dish).toMatchObject({ recipe_id: recette, image_id: null })
  }))

  it('une part à jeter liée à un repas passé pas noté montre ce repas (« Tu l’as mangée mercredi soir ? »)', () =>
    annule(async () => {
      const part = await unePart({ due_on: '2026-11-13' })
      const caseDuRepas = await uneCase(part, { day: '2026-11-11' })
      const [p] = (await fiche(PLAT_1))!.portions
      expect(p).toMatchObject({ state: 'to_discard', urgency: { code: 'to_discard', since: '2026-11-13' },
        planned_on: { day: '2026-11-11', meal: 'dinner', person_id: sam.userId,
          slot_version: await versionDeLaCase(caseDuRepas) } })
    }))

  it('une part en attente de son devenir n’est prévue sur aucun repas', () => annule(async () => {
    await enAttente(await unePart({ due_on: '2026-11-18' }))
    expect((await fiche(PLAT_1))!.portions[0].planned_on).toBeNull()
  }))

  const tous = { eat: true, freeze: 'no', take_out: false, discard: true, correct: true, remove: true,
    ate_expired: false }
  it.each([
    ['au frigo, cuite hier, recette qui se congèle', { recette: true }, { freeze: 'yes' }],
    ['au frigo, recette sans avis : « à vérifier »', {}, { freeze: 'check' }],
    ['au frigo, recette qui ne se congèle pas', { recette: false }, {}],
    ['au frigo, cuite il y a 3 jours', { recette: true, cooked_on: '2026-11-12' }, {}],
    ['sortie du congélateur', { state: 'decongelee', taken_out_on: '2026-11-14', due_on: '2026-11-16' }, {}],
    ['au congélateur', { location: 'congelateur', due_on: '2027-02-01' }, { take_out: true }],
    ['au congélateur, à 2 jours de sa date', { location: 'congelateur', due_on: '2026-11-17' }, { take_out: true }],
    ['au congélateur, à son dernier jour : trop tard pour la sortir', { location: 'congelateur', due_on: DEMAIN }, {}],
    ['à jeter : seuls « Jeter » et « Je l’ai mangée »', { due_on: AUJOURDHUI },
      { eat: false, correct: false, remove: false, ate_expired: true }],
  ] as const)('les gestes d’une part %s', (_cas, part, ecart) => annule(async () => {
    const recette = 'recette' in part ? await uneRecette(part.recette) : null
    await unePart({ due_on: '2026-11-18', ...part, recette })
    expect((await fiche(PLAT_1))!.portions[0].allowed).toEqual({ ...tous, ...ecart })
  }))
})

describe('les parts que le serveur choisit : public.selection_de_parts (§ 9)', () => {
  const ids = (r: Etat | null) => r!.portions.map((p: Etat) => p.portion_id)

  it('« Jeter » : la part à jeter d’abord, puis les plus pressées', () => annule(async () => {
    const bonnes = [await unePart({ due_on: '2026-11-17' }), await unePart({ due_on: '2026-11-18' }),
      await unePart({ due_on: '2026-11-19' })]
    const perimee = await unePart({ due_on: AUJOURDHUI })
    expect(await selection(PLAT_1, 'discard', 1)).toEqual({ portions: [
      { portion_id: perimee, version: await versionDeLaPart(perimee) }] })
    expect(ids(await selection(PLAT_1, 'discard', 2))).toEqual([perimee, bonnes[0]])
  }))

  it('« En manger » : les libres d’abord, les miennes d’abord, puis les prévues, le repas le plus lointain d’abord',
    () => annule(async () => {
      const deLea = await unePart({ due_on: '2026-11-16', pour: lea })
      const aPersonne = await unePart({ due_on: '2026-11-17' })
      const aMoi = await unePart({ due_on: '2026-11-18', pour: sam.userId })
      const mardi = await unePart({ due_on: '2026-11-18' })
      await uneCase(mardi, { day: '2026-11-17' })
      const mercrediMidi = await unePart({ due_on: '2026-11-19' })
      await uneCase(mercrediMidi, { day: '2026-11-18', meal: 'dejeuner', personne: lea })
      await unePart({ due_on: AUJOURDHUI, pour: sam.userId })
      expect(ids(await selection(PLAT_1, 'eat', 50))).toEqual([aMoi, aPersonne, deLea, mercrediMidi, mardi])
    }))

  it('« Jeter », « Congeler », « Il y en a moins » : à date égale, la part libre avant celle qui viderait un repas',
    () => annule(async () => {
      // la libre a le plus grand identifiant : sans la règle, le départage par identifiant la prendrait en dernier
      const recette = await uneRecette(true)
      const vendredi = await unePart({ due_on: '2026-11-18', recette, id: '00000000-0000-4000-8000-00000000000a' })
      await uneCase(vendredi, { day: '2026-11-17' })
      const samedi = await unePart({ due_on: '2026-11-18', recette, id: '00000000-0000-4000-8000-00000000000b' })
      await uneCase(samedi, { day: '2026-11-17', meal: 'dejeuner', personne: lea })
      const libre = await unePart({ due_on: '2026-11-18', recette, id: '00000000-0000-4000-8000-00000000000c' })
      for (const geste of ['discard', 'freeze', 'remove']) {
        expect(ids(await selection(PLAT_1, geste, 1)), geste).toEqual([libre])
      }
    }))

  it('« Sortir » : à date égale, les parts libres du congélateur avant celles qui videraient un repas', () =>
    annule(async () => {
      // les libres ont les plus grands identifiants : sans la règle, le départage par identifiant prendrait les prévues
      const congelee = (id: string) =>
        unePart({ due_on: '2027-02-01', location: 'congelateur', id: `00000000-0000-4000-8000-00000000000${id}` })
      await uneCase(await congelee('a'), { day: '2026-11-17' })
      await uneCase(await congelee('b'), { day: '2026-11-17', personne: lea })
      const libres = [await congelee('c'), await congelee('d')]
      expect(ids(await selection(PLAT_1, 'take_out', 2))).toEqual(libres)
    }))

  it('« Jeter », « Congeler », « Il y en a moins » : à date égale, la part du repas le plus lointain avant celles des repas plus proches',
    () => annule(async () => {
      // les identifiants vont à rebours : sans la règle, le départage par identifiant viderait le repas de ce soir
      const recette = await uneRecette(true)
      const part = (rang: number) => unePart({ due_on: '2026-11-19', recette,
        id: `00000000-0000-4000-8000-00000000001${rang}` })
      const ceSoir = await part(1)
      await uneCase(ceSoir, { day: AUJOURDHUI })
      const demainSoir = await part(2)
      await uneCase(demainSoir, { day: DEMAIN, personne: lea })
      const mercrediMidi = await part(3)
      await uneCase(mercrediMidi, { day: '2026-11-18', meal: 'dejeuner' })
      for (const geste of ['discard', 'freeze', 'remove']) {
        expect(ids(await selection(PLAT_1, geste, 3)), geste).toEqual([mercrediMidi, demainSoir, ceSoir])
      }
    }))

  it('« Sortir » : les libres, puis les parts des repas qu’elles tiendront, le plus proche d’abord, puis celles qui perdraient le leur, le plus lointain d’abord',
    () => annule(async () => {
      // Sortie ce dimanche, une part est à jeter mardi : elle garde un repas d'ici lundi soir et perd ceux d'après.
      // Les identifiants vont à rebours de l'ordre attendu : seul l'ordre du serveur le donne.
      const congelee = (rang: number) => unePart({ due_on: '2027-02-01', location: 'congelateur',
        id: `00000000-0000-4000-8000-00000000000${rang}` })
      const mercredi = await congelee(1)
      await uneCase(mercredi, { day: '2026-11-18' })
      const mardi = await congelee(2)
      await uneCase(mardi, { day: '2026-11-17', meal: 'dejeuner' })
      const demainSoir = await congelee(3)
      await uneCase(demainSoir, { day: DEMAIN, personne: lea })
      const demainMidi = await congelee(4)
      await uneCase(demainMidi, { day: DEMAIN, meal: 'dejeuner' })
      const libre = await congelee(5)
      expect(ids(await selection(PLAT_1, 'take_out', 50))).toEqual([libre, demainMidi, demainSoir, mercredi, mardi])
      expect(ids(await selection(PLAT_1, 'take_out', 2))).toEqual([libre, demainMidi])
    }))

  it('« En manger » : deux parts prévues sur des repas qui finissent ensemble, celle de mon repas d’abord', () =>
    annule(async () => {
      // la part de Léa est la plus pressée : sans la règle, la date la prendrait d'abord
      const deLea = await unePart({ due_on: '2026-11-20' })
      await uneCase(deLea, { day: '2026-11-19', meal: 'dejeuner', personne: lea })
      const deSam = await unePart({ due_on: '2026-11-21' })
      await uneCase(deSam, { day: '2026-11-19', meal: 'dejeuner' })
      expect(ids(await selection(PLAT_1, 'eat', 2))).toEqual([deSam, deLea])
    }))

  it('les autres gestes : les parts qui le permettent, les miennes d’abord, puis les plus pressées', () =>
    annule(async () => {
      const recette = await uneRecette(true)
      const deLea = await unePart({ due_on: '2026-11-17', pour: lea, recette })
      const aMoi = await unePart({ due_on: '2026-11-18', pour: sam.userId, recette })
      const aPersonne = await unePart({ due_on: DEMAIN, recette })
      const congelee = await unePart({ due_on: '2027-02-01', location: 'congelateur', pour: sam.userId, recette })
      const derniereCongelee = await unePart({ due_on: '2026-11-17', location: 'congelateur', recette })
      await unePart({ due_on: AUJOURDHUI, pour: sam.userId, recette })
      expect(ids(await selection(PLAT_1, 'freeze', 50))).toEqual([aMoi, aPersonne, deLea])
      expect(ids(await selection(PLAT_1, 'take_out', 50))).toEqual([congelee, derniereCongelee])
      expect(ids(await selection(PLAT_1, 'correct', 3))).toEqual([aMoi, congelee, aPersonne])
      expect(ids(await selection(PLAT_1, 'remove', 50)))
        .toEqual([aMoi, congelee, aPersonne, derniereCongelee, deLea])
    }))

  it('aucune part ne permet le geste : une sélection vide, pas un plat inconnu', () => annule(async () => {
    await unePart({ due_on: '2026-11-18' })
    expect(await selection(PLAT_1, 'take_out', 1)).toEqual({ portions: [] })
  }))

  it('le même rien pour un plat inconnu, d’un autre foyer, ou sans personne connectée', () => annule(async () => {
    await unePart({ due_on: '2026-11-18', foyer: voisin.householdId, plat: PLAT_2 })
    await unePart({ due_on: '2026-11-18' })
    expect(await selection(PLAT_2, 'discard', 1)).toBeNull()
    expect(await selection(PLAT_3, 'discard', 1)).toBeNull()
    expect(await selection(PLAT_1, 'discard', 1, { appelant: null })).toBeNull()
    expect(await selection(PLAT_1, 'discard', 1, { appelant: orphelin })).toBeNull()
  }))

  it.each([
    ['un geste inconnu', 'cook', 1], ['aucune part', 'discard', 0], ['plus de 50 parts', 'discard', 51],
  ] as const)('%s est refusé', (_cas, geste, nombre) => annule(async () => {
    await unePart({ due_on: '2026-11-18' })
    await expect(selection(PLAT_1, geste, nombre)).rejects.toMatchObject({ code: '22023' })
  }))
})
