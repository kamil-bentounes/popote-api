/**
 * Les amendements d'« Aujourd'hui » (plan Semaine et Frigo, W17, A-4 à A-6) : l'écran lit les règles de la semaine et
 * du frigo au lieu des siennes.
 *  - P1 (`public.aujourdhui_etat`) : « pas là » et « Resto » comptent comme prévus, dans `meal_row`, la tuile Semaine
 *    et Cuisiner (critères 51 et 59) ; une part à jeter ne prévoit plus un repas à venir ; la tuile Frigo et la chose à
 *    faire sont celles du frigo (`etat_du_frigo`, `chose_a_faire_du_foyer`).
 *  - P2 (`public.regle_une_chose`, cinq paramètres) : « Jeté » jette toute part à jeter, sauf une part encore liée à
 *    son repas tant que la personne n'a pas dit qu'elle ne l'a pas mangée ; « Jeté » et « Je les sors » passent par les
 *    gestes du frigo et s'annulent tous deux par P2 bis (`public.annule_un_reglement`).
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée : le dimanche
 * 15 novembre 2026 à 17 h 30 (Paris). Les courses se prouvent entre deux connexions, sur un foyer neuf validé.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-15T17:30:00+01:00'
const TRENTE_SECONDES_APRES = '2026-11-15T17:30:30+01:00'
const TRENTE_ET_UNE_SECONDES_APRES = '2026-11-15T17:30:31+01:00'
const AUJOURDHUI = '2026-11-15'
const HIER = '2026-11-14'
const DEMAIN = '2026-11-16'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
let noe: string
let orphelin: string

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `amendements-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('amendements-sam')
  voisin = await makeActor('amendements-voisin')
  orphelin = (await makeOrphan()).userId
  lea = await unMembre(sam, 'Léa')
  noe = await unMembre(sam, 'Noé')
})
afterAll(async () => {
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string | null }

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

type Part = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string, foyer?: string,
  dish?: string }
async function unePart({ label = 'Gratin dauphinois', location = 'frigo', state = 'au_frais', due_on,
  foyer = sam.householdId, dish }: Part, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       dish_id)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, '2026-11-10', $6)
    returning id, dish_id`, [foyer, label, location, state, due_on, dish ?? null])
  return p as { id: string, dish_id: string }
}

async function uneCase(day: string, meal: string, { personne = sam.userId, portion = null as string | null,
  away = false, state = 'prevu' } = {}, client: pg.Client = c) {
  const { rows: [s] } = await client.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, portion_id, away)
    values ($1, $2, $3, $4, $5, $6, $7) returning id`, [sam.householdId, personne, day, meal, state, portion, away])
  return s.id as string
}

async function resto(day: string, meal: string, personne = sam.userId) {
  const slot = await uneCase(day, meal, { personne })
  await c.query(`insert into public.meal_extra (household_id, meal_slot_id, label, planifie) values ($1, $2, 'Resto', true)`,
    [sam.householdId, slot])
}

const aujourdhui = (appel: Appel = {}) =>
  comme(`select public.aujourdhui_etat($1, 'diner') as r`, [AUJOURDHUI], appel)
const regle = (kind: string, ids: string[], confirmed: boolean | null = false, appel: Appel = {}, client: pg.Client = c) =>
  comme(`select public.regle_une_chose($1, $2::uuid[], $3, $4, 'diner') as r`, [kind, ids, confirmed, AUJOURDHUI], appel,
    client)
const annule = (resolution: string, appel: Appel = {}) =>
  comme(`select public.annule_un_reglement($1, $2, 'diner') as r`, [resolution, AUJOURDHUI], appel)

async function partsLues(ids: string[]) {
  const { rows } = await c.query(`select id, location, state, due_on::text from public.portion
    where id = any($1::uuid[]) order by array_position($1::uuid[], id)`, [ids])
  return rows
}
async function enProprietaire(sql: string, valeurs: unknown[]) {
  const { rows: [{ r }] } = await c.query(sql, valeurs)
  return r
}

describe('P1 : « pas là » et « Resto » comptent comme prévus (A-5, A-6)', () => {
  it('meal_row rend away, sans plat ni libellé', () => dans(async () => {
    await uneCase(AUJOURDHUI, 'diner', { away: true })
    expect((await aujourdhui()).meal_row).toMatchObject({ state: 'away', dish: null, label: null })
  }))

  it('meal_row rend other_planned et son libellé, sans plat', () => dans(async () => {
    await resto(AUJOURDHUI, 'diner')
    expect((await aujourdhui()).meal_row).toMatchObject({ state: 'other_planned', dish: null, label: 'Resto' })
  }))

  it('une part prévue garde planned et son plat, sans libellé', () => dans(async () => {
    const p = await unePart({ due_on: '2026-11-18', label: 'Lasagnes aux légumes' })
    await uneCase(AUJOURDHUI, 'diner', { portion: p.id })
    expect((await aujourdhui()).meal_row).toMatchObject({
      state: 'planned', label: null, dish: { name: 'Lasagnes aux légumes', portion_id: p.id } })
  }))

  it('une part à jeter ne prévoit plus le repas à venir qui la porte', () => dans(async () => {
    const p = await unePart({ due_on: AUJOURDHUI })
    const autre = await unePart({ due_on: AUJOURDHUI, dish: p.dish_id })
    await uneCase(AUJOURDHUI, 'diner', { portion: p.id })
    await uneCase(DEMAIN, 'dejeuner', { portion: autre.id, personne: lea })
    const etat = await aujourdhui()
    expect(etat.meal_row).toMatchObject({ state: 'nothing_planned', dish: null })
    expect(etat.worlds.week).toEqual({ state: 'nothing_planned' })
  }))

  it('« Resto » demain midi et « pas là » demain soir : la tuile Semaine les montre, Cuisiner ne propose rien (59)',
    () => dans(async () => {
      await resto(DEMAIN, 'dejeuner')
      await uneCase(DEMAIN, 'diner', { away: true })
      await uneCase(AUJOURDHUI, 'diner', { away: true })
      const etat = await aujourdhui()
      expect(etat.worlds.week).toEqual({ state: 'upcoming', next: [
        { day: DEMAIN, meal: 'lunch', kind: 'other', short_name: 'Resto' },
        { day: DEMAIN, meal: 'dinner', kind: 'away', short_name: null },
      ] })
      expect(etat.worlds.kitchen).toMatchObject({ state: 'new_session', highlight: false })
    }))

  it('sans rien de prévu, la tuile Semaine dit nothing_planned et Cuisiner se met en avant', () => dans(async () => {
    const etat = await aujourdhui()
    expect(etat.worlds.week).toEqual({ state: 'nothing_planned' })
    expect(etat.worlds.kitchen).toMatchObject({ state: 'new_session', highlight: true })
  }))

  it('à un repas, le plat que le plus de membres mangent ; à égalité, un plat passe devant « Resto » et « pas là »',
    () => dans(async () => {
      const lasagnes = await unePart({ due_on: '2026-11-19', label: 'Lasagnes aux légumes' })
      const autre = await unePart({ due_on: '2026-11-19', label: 'Lasagnes aux légumes', dish: lasagnes.dish_id })
      const curry = await unePart({ due_on: '2026-11-19', label: 'Curry de pois chiches' })
      const encore = await unePart({ due_on: '2026-11-19', label: 'Curry de pois chiches', dish: curry.dish_id })
      await uneCase(DEMAIN, 'dejeuner', { away: true })
      await resto(DEMAIN, 'dejeuner', noe)
      await uneCase(DEMAIN, 'dejeuner', { personne: lea, portion: encore.id })
      await uneCase(DEMAIN, 'diner', { portion: curry.id })
      await uneCase(DEMAIN, 'diner', { personne: lea, portion: lasagnes.id })
      await uneCase(DEMAIN, 'diner', { personne: noe, portion: autre.id })
      expect((await aujourdhui()).worlds.week.next).toEqual([
        { day: DEMAIN, meal: 'lunch', kind: 'portion', short_name: 'Curry de pois chiches' },
        { day: DEMAIN, meal: 'dinner', kind: 'portion', short_name: 'Lasagnes aux légumes' },
      ])
    }))

  // Vérification du monde Semaine (tour 8) : Sam seul « pas là » demain midi, Léa rien de prévu ; sa tuile disait
  // « Demain : poulet basquaise, puis pas là ». Un plat est celui du foyer ; « pas là » et « Resto » sont à une personne.
  it('« pas là » et « Resto » d’un autre membre ne font pas un repas de ma tuile ; un plat, si', () => dans(async () => {
    const poulet = await unePart({ due_on: '2026-11-19', label: 'Poulet basquaise' })
    await uneCase(DEMAIN, 'dejeuner', { away: true })
    await uneCase(DEMAIN, 'diner', { personne: lea, portion: poulet.id })
    await resto('2026-11-17', 'dejeuner')
    await uneCase('2026-11-17', 'diner', { away: true })
    await uneCase('2026-11-17', 'diner', { personne: noe, away: true })
    await resto('2026-11-18', 'dejeuner', lea)
    const diner = { day: DEMAIN, meal: 'dinner', kind: 'portion', short_name: 'Poulet basquaise' }
    expect((await aujourdhui({ qui: lea })).worlds.week.next).toEqual([
      diner, { day: '2026-11-18', meal: 'lunch', kind: 'other', short_name: 'Resto' },
    ])
    expect((await aujourdhui({ qui: noe })).worlds.week.next).toEqual([
      diner, { day: '2026-11-17', meal: 'dinner', kind: 'away', short_name: null },
    ])
    expect((await aujourdhui()).worlds.week.next).toEqual([
      { day: DEMAIN, meal: 'lunch', kind: 'away', short_name: null }, diner,
    ])
  }))

  it('la tuile lit jusqu’à la dernière case du foyer, quatre semaines au plus', () => dans(async () => {
    await resto('2026-12-13', 'dejeuner')
    expect((await aujourdhui()).worlds.week).toEqual({ state: 'nothing_planned' })
    await resto('2026-12-12', 'diner')
    await resto('2026-11-25', 'dejeuner')
    expect((await aujourdhui()).worlds.week.next).toEqual([
      { day: '2026-11-25', meal: 'lunch', kind: 'other', short_name: 'Resto' },
      { day: '2026-12-12', meal: 'dinner', kind: 'other', short_name: 'Resto' },
    ])
  }))
})

describe('P1 : la tuile Frigo et la chose à faire sont celles du frigo (A-4, A-5)', () => {
  it('la tuile égale la porte du frigo ; une part du frigo périmée est à jeter ; to_take_out compte tous les plats',
    () => dans(async () => {
      await unePart({ due_on: AUJOURDHUI })
      for (const label of ['Chili con carne', 'Curry de pois chiches']) {
        const p = await unePart({ label, location: 'congelateur', due_on: '2027-02-01' })
        await uneCase(DEMAIN, 'dejeuner', { portion: p.id, personne: label === 'Chili con carne' ? sam.userId : lea })
      }
      const tuile = (await aujourdhui()).worlds.fridge
      expect(tuile).toEqual(await enProprietaire('select private.etat_du_frigo($1, $2) as r',
        [sam.householdId, MAINTENANT]))
      expect(tuile).toMatchObject({ state: 'to_discard', to_discard: 1, to_take_out: 2, portions: 2, dishes: 2 })
    }))

  it('la chose à faire est celle du frigo : discard pour une part du frigo, avec son origine', () => dans(async () => {
    const p = await unePart({ due_on: HIER })
    const etat = await aujourdhui()
    expect(etat.chore).toEqual(await enProprietaire('select private.chose_a_faire_du_foyer($1, $2) as r',
      [sam.householdId, MAINTENANT]))
    expect(etat.chore).toMatchObject({ kind: 'discard', origin: 'fridge', due_on: HIER, portion_ids: [p.id] })
  }))

  it('« Et ta part de lasagnes ? » vient en priorité 3, après « Sors… »', () => dans(async () => {
    const lasagnes = await unePart({ due_on: '2026-11-18', label: 'Lasagnes aux légumes' })
    await c.query(`insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
      values ($1, $2, $3, $4, 'dejeuner', $5)`, [lasagnes.id, sam.householdId, sam.userId, AUJOURDHUI, MAINTENANT])
    expect((await aujourdhui()).chore).toMatchObject({ kind: 'ask_fate', portion_ids: [lasagnes.id] })
    const chili = await unePart({ label: 'Chili con carne', location: 'congelateur', due_on: '2027-02-01' })
    await uneCase(DEMAIN, 'diner', { portion: chili.id })
    expect((await aujourdhui()).chore).toMatchObject({ kind: 'take_out', portion_ids: [chili.id] })
  }))
})

describe('P2 : « Jeté » (discard)', () => {
  it('jette une part du frigo périmée, rend un règlement annulable 30 s ; la chose et la tuile suivent',
    () => dans(async () => {
      const p = await unePart({ due_on: AUJOURDHUI })
      const r = await regle('discard', [p.id])
      expect(r).toMatchObject({ status: 'ok', resolved: 1, skipped: 0, outcome: 'done' })
      expect(r.resolution_id).toEqual(expect.any(String))
      expect(new Date(r.undo_until).toISOString()).toBe(new Date(TRENTE_SECONDES_APRES).toISOString())
      expect(r.today).toMatchObject({ chore: null, worlds: { fridge: { state: 'empty', to_discard: 0 } } })
      expect(await partsLues([p.id])).toMatchObject([{ state: 'jetee' }])
    }))

  it('une part encore liée à son repas passé est sautée sans confirmed_not_eaten, jetée avec', () => dans(async () => {
    const p = await unePart({ due_on: AUJOURDHUI })
    await uneCase(HIER, 'diner', { portion: p.id })
    expect(await regle('discard', [p.id])).toMatchObject({
      status: 'ok', resolved: 0, skipped: 1, outcome: 'already_done', resolution_id: null, undo_until: null })
    expect(await partsLues([p.id])).toMatchObject([{ state: 'au_frais' }])

    expect(await regle('discard', [p.id], true)).toMatchObject({ status: 'ok', resolved: 1, outcome: 'done' })
    expect(await partsLues([p.id])).toMatchObject([{ state: 'jetee' }])
    const { rows: [s] } = await c.query(`select portion_id from public.meal_slot where user_profile_id = $1 and day = $2`,
      [sam.userId, HIER])
    expect(s.portion_id).toBeNull()
  }))

  it('ne jette ni une part encore bonne, ni une part mangée ; une part inconnue ou d’un autre foyer : skipped, intacte',
    () => dans(async () => {
      const aJeter = await unePart({ due_on: AUJOURDHUI })
      const bonne = await unePart({ due_on: DEMAIN, dish: aJeter.dish_id })
      const mangee = await unePart({ due_on: HIER, state: 'mangee', dish: aJeter.dish_id })
      const ailleurs = await unePart({ due_on: HIER, foyer: voisin.householdId })
      const r = await regle('discard', [aJeter.id, bonne.id, mangee.id, ailleurs.id, randomUUID()])
      expect(r).toMatchObject({ status: 'ok', resolved: 1, skipped: 4, outcome: 'partly_done' })
      expect(await partsLues([bonne.id, mangee.id, ailleurs.id])).toMatchObject([
        { state: 'au_frais' }, { state: 'mangee' }, { state: 'au_frais' }])
    }))

  it('l’autre membre l’a déjà jetée : already_done, sans règlement', () => dans(async () => {
    const p = await unePart({ due_on: AUJOURDHUI })
    await regle('discard', [p.id], false, { qui: lea })
    expect(await regle('discard', [p.id])).toMatchObject({
      status: 'ok', resolved: 0, skipped: 1, outcome: 'already_done', resolution_id: null })
  }))

  it('des parts de deux plats : plusieurs_plats, rien n’est jeté', () => dans(async () => {
    const a = await unePart({ due_on: AUJOURDHUI })
    const b = await unePart({ due_on: AUJOURDHUI, label: 'Chili con carne' })
    expect(await regle('discard', [a.id, b.id])).toEqual({ status: 'plusieurs_plats' })
    expect(await partsLues([a.id, b.id])).toMatchObject([{ state: 'au_frais' }, { state: 'au_frais' }])
  }))
})

describe('P2 : « Je les sors » (take_out)', () => {
  it('sort les parts au frigo pour deux jours et rend, lui aussi, un règlement annulable', () => dans(async () => {
    const p = await unePart({ label: 'Chili con carne', location: 'congelateur', due_on: '2027-02-01' })
    const r = await regle('take_out', [p.id])
    expect(r).toMatchObject({ status: 'ok', resolved: 1, skipped: 0, outcome: 'done' })
    expect(r.resolution_id).toEqual(expect.any(String))
    expect(await partsLues([p.id])).toMatchObject([{ location: 'frigo', state: 'decongelee', due_on: '2026-11-17' }])
  }))

  it('ne sort ni une part du frigo, ni une part qui n’aurait plus ses deux jours une fois sortie', () => dans(async () => {
    const auFrigo = await unePart({ due_on: '2026-11-19' })
    const tropTard = await unePart({ location: 'congelateur', due_on: DEMAIN, dish: auFrigo.dish_id })
    expect(await regle('take_out', [auFrigo.id, tropTard.id])).toMatchObject({
      status: 'ok', resolved: 0, skipped: 2, outcome: 'already_done', resolution_id: null })
  }))
})

describe('P2 : ce que la base refuse', () => {
  it.each([
    ['un genre d’avant', 'discard_thawed', 1, false],
    ['un genre inconnu', 'freeze', 1, false],
    ['aucune part', 'discard', 0, false],
    ['51 parts', 'discard', 51, false],
    ['une confirmation nulle', 'discard', 1, null],
  ])('%s : 22023', (_cas, kind, n, confirmed) => dans(async () => {
    const ids = Array.from({ length: n as number }, () => randomUUID())
    await expect(regle(kind as string, ids, confirmed as boolean | null)).rejects.toMatchObject({ code: '22023' })
  }))

  it('une part en double : 22023', () => dans(async () => {
    const id = randomUUID()
    await expect(regle('discard', [id, id])).rejects.toMatchObject({ code: '22023' })
  }))

  it('un moment faux : 22023', () => dans(async () => {
    const id = randomUUID()
    await expect(comme(`select public.regle_une_chose('discard', $1::uuid[], false, $2, 'collation') as r`,
      [[id], AUJOURDHUI])).rejects.toMatchObject({ code: '22023' })
  }))

  it('sans foyer : aucun_foyer, pour régler comme pour annuler', () => dans(async () => {
    expect(await regle('discard', [randomUUID()], false, { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
    expect(await annule(randomUUID(), { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
  }))
})

describe('P2 bis : annuler un règlement', () => {
  it('« Jeté » annulé : la part retrouve son état, l’annulation rejouée ne fait rien', () => dans(async () => {
    const p = await unePart({ due_on: AUJOURDHUI })
    const { resolution_id } = await regle('discard', [p.id])
    const r = await annule(resolution_id, { at: TRENTE_SECONDES_APRES })
    expect(r).toMatchObject({ status: 'ok', restored: 1, outcome: 'done' })
    expect(r.today.chore).toMatchObject({ kind: 'discard', portion_ids: [p.id] })
    expect(await partsLues([p.id])).toMatchObject([{ state: 'au_frais', due_on: AUJOURDHUI }])
    expect(await annule(resolution_id, { qui: lea })).toMatchObject({ status: 'ok', restored: 1, outcome: 'already_done' })
  }))

  it('« Je les sors » annulé : la part retourne au congélateur avec sa date d’avant', () => dans(async () => {
    const p = await unePart({ label: 'Chili con carne', location: 'congelateur', due_on: '2027-02-01' })
    const { resolution_id } = await regle('take_out', [p.id])
    expect(await annule(resolution_id)).toMatchObject({ status: 'ok', restored: 1, outcome: 'done' })
    expect(await partsLues([p.id])).toMatchObject([{ location: 'congelateur', state: 'au_frais', due_on: '2027-02-01' }])
  }))

  it('après 30 s : annulation_trop_tard, avec l’état à jour ; la part reste jetée', () => dans(async () => {
    const p = await unePart({ due_on: AUJOURDHUI })
    const { resolution_id } = await regle('discard', [p.id])
    const r = await annule(resolution_id, { at: TRENTE_ET_UNE_SECONDES_APRES })
    expect(r).toMatchObject({ status: 'annulation_trop_tard', today: { chore: null } })
    expect(await partsLues([p.id])).toMatchObject([{ state: 'jetee' }])
  }))

  it('un règlement d’un autre foyer et un inconnu : reglement_introuvable, la même réponse', () => dans(async () => {
    const p = await unePart({ due_on: AUJOURDHUI })
    const { resolution_id } = await regle('discard', [p.id])
    expect(await annule(resolution_id, { qui: voisin.userId })).toEqual({ status: 'reglement_introuvable' })
    expect(await annule(randomUUID())).toEqual({ status: 'reglement_introuvable' })
    expect(await partsLues([p.id])).toMatchObject([{ state: 'jetee' }])
  }))

  it('un moment faux : 22023', () => dans(async () => {
    await expect(comme(`select public.annule_un_reglement($1, $2, 'collation') as r`, [randomUUID(), AUJOURDHUI]))
      .rejects.toMatchObject({ code: '22023' })
  }))
})

describe('les courses', () => {
  it('Sam et Léa jettent la même part en même temps : une seule la jette, l’autre attend et rend already_done',
    async () => {
      const foyer = await makeActor('amendements-course')
      const autre = await unMembre(foyer, 'Léa')
      const [un, deux] = [await connexion(), await connexion()]
      try {
        const p = await unePart({ due_on: AUJOURDHUI, foyer: foyer.householdId }, un)
        await un.query('begin')
        await deux.query('begin')
        const premier = await regle('discard', [p.id], false, { qui: foyer.userId }, un)
        const second = suivie(regle('discard', [p.id], false, { qui: autre }, deux))
        await attends(300)
        expect(second.fini, 'le second n’a pas attendu la part').toBe(false)
        await un.query('commit')
        expect(premier).toMatchObject({ resolved: 1, outcome: 'done' })
        expect(await second.p).toMatchObject({ resolved: 0, outcome: 'already_done', resolution_id: null })
        await deux.query('commit')
      } finally {
        await un.query('rollback').catch(() => {})
        await deux.query('rollback').catch(() => {})
        await un.end()
        await deux.end()
      }
    })
})
