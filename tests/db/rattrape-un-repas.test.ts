/**
 * Rattraper un repas (plan Semaine et Frigo, W13 ; spec § 5.3 ; amendement A-2). Les cartes :
 * `public.repas_a_rattraper_de` lit les repas passés et pas notés d'un membre du foyer, du plus ancien au plus récent.
 * La réponse : `public.rattrape_un_repas` note « Oui, mangé » (la part d'origine si elle est encore là, sinon une part
 * libre et bonne du même plat), « Rien » (une saisie `nothing`, qu'`annule_une_saisie` défait) ou « Je ne sais plus ».
 * Noter pour l'autre (0286) : `noter-pour-l-autre.test.ts`.
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le vendredi 20 novembre 2026 à 10 h (Paris) sauf mention. Jeudi soir est donc passé, vendredi midi ne l'est pas. Les
 * verrous, eux, se prouvent entre deux connexions, sur des lignes validées d'un foyer neuf.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, makeOrphan, type Actor } from './helpers/db'
import { attends, connexion, reculeLArrivee, suivie } from './helpers/pg'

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
    email: `rattrape-un-repas-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('rattrape-un-repas-sam')
  voisin = await makeActor('rattrape-un-repas-voisin')
  orphelin = (await makeOrphan()).userId
  lea = await unMembre(sam, 'Léa')
  await reculeLArrivee(c, sam.userId, voisin.userId, lea)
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

type Part = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on: string, for?: string,
  foyer?: string }
async function unePart({ label = 'Lasagnes aux légumes', location = 'frigo', state = 'au_frais', due_on, for: pour,
  foyer = sam.householdId }: Part, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on, cooked_on,
       for_user_id)
    values ($1, $2, 400, 480, 31, 4, 40, 20, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, '2026-11-14', $6)
    returning id, dish_id, version`, [foyer, label, location, state, due_on, pour ?? null])
  return p as { id: string, dish_id: string, version: number }
}

type Case = { state?: 'prevu' | 'mange' | 'saute', portion?: string | null, away?: boolean, skipped?: boolean,
  autre?: string, foyer?: string }
/** Une case écrite comme l'ancienne appli l'écrit ; rend sa version. */
async function uneCase(personne: string, day: string, meal: string,
  { state = 'prevu', portion = null, away = false, skipped = false, autre, foyer = sam.householdId }: Case = {},
  client: pg.Client = c) {
  const { rows: [s] } = await client.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, portion_id, away, catchup_skipped, eaten_at)
    values ($1, $2, $3, $4, $5, $6, $7, $8, case when $5 = 'mange' then timestamptz '2026-11-15T12:00Z' end)
    returning id`, [foyer, personne, day, meal, state, portion, away, skipped])
  if (autre) {
    await client.query(`insert into public.meal_extra (household_id, meal_slot_id, label, planifie)
      values ($1, $2, $3, true)`, [foyer, s.id, autre])
  }
  return version(personne, day, meal, client)
}

async function version(personne: string, day: string, meal: string, client: pg.Client = c) {
  const { rows } = await client.query(
    'select version from public.meal_slot where user_profile_id = $1 and day = $2 and meal = $3', [personne, day, meal])
  return (rows[0]?.version ?? 0) as number
}

async function laCase(personne: string, day: string, meal: string) {
  const { rows } = await c.query(`select state, portion_id, catchup_skipped, away from public.meal_slot
    where user_profile_id = $1 and day = $2 and meal = $3`, [personne, day, meal])
  return rows[0] as R | undefined
}

async function versionDeLaPart(id: string) {
  const { rows: [p] } = await c.query('select version from public.portion where id = $1', [id])
  return p.version as number
}

async function etatDeLaPart(id: string) {
  const { rows: [p] } = await c.query('select state, location from public.portion where id = $1', [id])
  return p as R
}

async function saisies(personne: string) {
  const { rows } = await c.query(`select day, meal, kind, noted_by, portion_id, prev_portion_id, prev_state, slot_created,
      cancelled_at is not null as annulee
    from public.meal_entry where person_id = $1 order by created_at, id`, [personne])
  return rows
}

async function enAttente() {
  const { rows } = await c.query(`select portion_id, person_id, day, meal from public.part_fate_pending
    where household_id = $1 order by portion_id`, [sam.householdId])
  return rows
}

async function reservees(at = MAINTENANT) {
  const { rows } = await c.query('select portion_id from private.parts_reservees($1, $2)', [sam.householdId, at])
  return rows.map(r => r.portion_id)
}

async function liees(at = MAINTENANT) {
  const { rows } = await c.query('select portion_id from private.parts_a_jeter_liees($1, $2)', [sam.householdId, at])
  return rows.map(r => r.portion_id)
}

const cartes = (personne: string | null = null, appel: Appel = {}) =>
  comme('select public.repas_a_rattraper_de($1) as r', [personne], appel)

type Reponse = { person?: string, day: string, meal: string, version: number, answer: string, op?: string }
const rattrape = ({ person = sam.userId, day, meal, version: v, answer, op = randomUUID() }: Reponse,
  appel: Appel = {}) =>
  comme('select public.rattrape_un_repas($1, $2, $3, $4, $5, $6) as r', [op, person, day, meal, v, answer], appel)

const mange = (portion: string) => JSON.stringify([{ type: 'planned_dish', portion_id: portion }])
const soupe = JSON.stringify([{ type: 'free', label: 'Soupe', kcal: 300, protein_g: 10, grams: null, estimated: true }])

const notePour = (personne: string, day: string, meal: string, items: string,
  { id = randomUUID(), habit = null as string | null, ...appel }: Appel & { id?: string, habit?: string | null } = {}) =>
  comme(`select public.note_un_repas_pour($1, $2, $3, $4, '2026-11-20', 'dejeuner', $5, $6) as r`,
    [personne, id, day, meal, habit, items], appel)

const annule = (entry: string, entryVersion = 1, appel: Appel = {}) =>
  comme(`select public.annule_une_saisie($1, $2, '2026-11-20', 'dejeuner') as r`, [entry, entryVersion], appel)

const marque = (personne: string, ...jours: string[]) => Promise.all(jours.map(j => c.query(
  'insert into public.day_not_noted (person_id, day, created_at) values ($1, $2, now())', [personne, j])))

describe('les cartes à rattraper', () => {
  it('rend chaque repas passé et pas noté, du plus ancien au plus récent, avec ce qui était prévu', () =>
    dans(async () => {
      await marque(sam.userId, '2026-11-13', '2026-11-14', '2026-11-15')
      const lasagnes = await unePart({ due_on: '2026-11-19' })
      const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-22' })
      const lundi = await uneCase(sam.userId, '2026-11-16', 'diner', { portion: lasagnes.id })
      const resto = await uneCase(sam.userId, '2026-11-17', 'dejeuner', { autre: 'Resto' })
      const absent = await uneCase(sam.userId, '2026-11-17', 'diner', { away: true })
      await uneCase(sam.userId, '2026-11-18', 'dejeuner', { state: 'mange', portion: null })
      await uneCase(sam.userId, '2026-11-18', 'diner', { skipped: true })
      const jeudi = await uneCase(sam.userId, '2026-11-19', 'dejeuner', { portion: curry.id })
      // Le curry de jeudi midi a été mangé par Léa : la carte garde le plat, la part n'est plus là.
      await uneCase(lea, '2026-11-18', 'diner', { state: 'mange', portion: curry.id })

      const r = await cartes()

      expect(r.status).toBe('ok')
      // Le nom court est celui du plat, que la base tire de l'étiquette.
      expect(r.meals).toEqual([
        { day: '2026-11-16', meal: 'lunch', slot_version: 0, kind: 'empty', dish: null, portion: null, other_label: null },
        { day: '2026-11-16', meal: 'dinner', slot_version: lundi, kind: 'planned_portion',
          dish: { dish_id: lasagnes.dish_id, short_name: 'Lasagnes aux légumes', image_id: null },
          portion: { portion_id: lasagnes.id, version: await versionDeLaPart(lasagnes.id), to_discard: true,
                     still_there: true },
          other_label: null },
        { day: '2026-11-17', meal: 'lunch', slot_version: resto, kind: 'planned_other', dish: null, portion: null,
          other_label: 'Resto' },
        { day: '2026-11-17', meal: 'dinner', slot_version: absent, kind: 'away', dish: null, portion: null,
          other_label: null },
        { day: '2026-11-19', meal: 'lunch', slot_version: jeudi, kind: 'planned_portion',
          dish: { dish_id: curry.dish_id, short_name: 'Curry de pois chiches', image_id: null },
          portion: expect.objectContaining({ portion_id: curry.id, to_discard: false, still_there: false }),
          other_label: null },
        { day: '2026-11-19', meal: 'dinner', slot_version: 0, kind: 'empty', dish: null, portion: null, other_label: null },
      ])
    }))

  it('lit les cartes d’un membre du foyer, jamais celles d’un autre foyer', () => dans(async () => {
    await marque(lea, '2026-11-13', '2026-11-14', '2026-11-15', '2026-11-16', '2026-11-17', '2026-11-18')
    await uneCase(lea, '2026-11-19', 'dejeuner', { away: true })

    expect((await cartes(lea)).meals.map((m: R) => [m.day, m.meal, m.kind]))
      .toEqual([['2026-11-19', 'lunch', 'away'], ['2026-11-19', 'dinner', 'empty']])
    expect(await cartes(voisin.userId)).toEqual({ status: 'introuvable' })
    expect(await cartes(randomUUID())).toEqual({ status: 'introuvable' })
    expect(await cartes(null, { qui: orphelin })).toEqual({ status: 'aucun_foyer' })
  }))
})

describe('rattraper un repas', () => {
  it('critère 23 : la part mangée mercredi soir alors qu’elle est à jeter jeudi est notée mangée, jamais jetée', () =>
    dans(async () => {
      const lasagnes = await unePart({ due_on: '2026-11-19' })
      const v = await uneCase(sam.userId, '2026-11-18', 'diner', { portion: lasagnes.id })
      expect(await liees()).toContain(lasagnes.id)

      const r = await rattrape({ day: '2026-11-18', meal: 'dinner', version: v, answer: 'eaten_planned' })

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', day_complete: false })
      expect(r.week.days).toBeDefined()
      expect(await etatDeLaPart(lasagnes.id)).toEqual({ state: 'mangee', location: 'frigo' })
      expect(await laCase(sam.userId, '2026-11-18', 'diner')).toMatchObject({ state: 'mange', portion_id: lasagnes.id })
      expect(await saisies(sam.userId)).toEqual([expect.objectContaining({
        kind: 'meal', noted_by: sam.userId, portion_id: lasagnes.id, prev_portion_id: lasagnes.id, prev_state: 'prevu' })])
      expect(await liees()).toEqual([])
    }))

  it('la part d’origine partie, prend une part libre et bonne du même plat, jamais congelée, réservée ou à jeter', () =>
    dans(async () => {
      const partie = await unePart({ due_on: '2026-11-22' })
      const dish = { label: 'Lasagnes aux légumes' }
      const { rows: [{ dish_id: plat }] } = await c.query('select dish_id from public.portion where id = $1', [partie.id])
      const memePlat = async (p: Omit<Part, 'label'>) => {
        const part = await unePart({ ...dish, ...p })
        await c.query('update public.portion set dish_id = $2 where id = $1', [part.id, plat])
        return part.id
      }
      const congelee = await memePlat({ location: 'congelateur', due_on: '2027-01-30' })
      const aJeter = await memePlat({ due_on: '2026-11-20' })
      const reservee = await memePlat({ due_on: '2026-11-21' })
      await uneCase(lea, '2026-11-21', 'diner', { portion: reservee })
      const libre = await memePlat({ due_on: '2026-11-23' })
      const v = await uneCase(sam.userId, '2026-11-19', 'diner', { portion: partie.id })
      await uneCase(lea, '2026-11-19', 'dejeuner', { state: 'mange', portion: partie.id })

      expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: v, answer: 'eaten_planned' }))
        .toMatchObject({ status: 'ok', outcome: 'done' })

      expect(await laCase(sam.userId, '2026-11-19', 'diner')).toMatchObject({ state: 'mange', portion_id: libre })
      expect(await etatDeLaPart(libre)).toMatchObject({ state: 'mangee' })
      for (const intacte of [congelee, aJeter, reservee]) {
        expect(await etatDeLaPart(intacte)).toMatchObject({ state: 'au_frais' })
      }
    }))

  it('la part d’origine encore prévue sur un autre repas ne se reprend pas : plus_de_part, rien n’est écrit', () =>
    dans(async () => {
      const lasagnes = await unePart({ due_on: '2026-11-23' })
      const v = await uneCase(sam.userId, '2026-11-19', 'diner', { portion: lasagnes.id })
      // L'ancienne appli a posé la même part sur deux repas.
      await uneCase(lea, '2026-11-21', 'diner', { portion: lasagnes.id })

      const r = await rattrape({ day: '2026-11-19', meal: 'dinner', version: v, answer: 'eaten_planned' })

      expect(r).toMatchObject({ status: 'plus_de_part', dish_id: lasagnes.dish_id })
      expect(r.week.days).toBeDefined()
      expect(await etatDeLaPart(lasagnes.id)).toMatchObject({ state: 'au_frais' })
      expect(await laCase(sam.userId, '2026-11-19', 'diner')).toMatchObject({ state: 'prevu', portion_id: lasagnes.id })
      expect(await saisies(sam.userId)).toEqual([])
      const { rows } = await c.query('select 1 from public.week_operation where person_id = $1', [sam.userId])
      expect(rows).toEqual([])
    }))

  it('« Oui, mangé » sans plat prévu ne se dit pas : cible_impossible', () => dans(async () => {
    const v = await uneCase(sam.userId, '2026-11-19', 'diner', { autre: 'Resto' })
    expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: v, answer: 'eaten_planned' }))
      .toEqual({ status: 'cible_impossible' })
    expect(await rattrape({ day: '2026-11-18', meal: 'dinner', version: 0, answer: 'eaten_planned' }))
      .toEqual({ status: 'cible_impossible' })
  }))

  it('« Rien » sur une part bonne du frigo : une saisie nothing, la case sautée, la part attend sa réponse', () =>
    dans(async () => {
      const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-22' })
      await uneCase(sam.userId, '2026-11-19', 'dejeuner', { state: 'mange' })
      const v = await uneCase(sam.userId, '2026-11-19', 'diner', { portion: gratin.id })

      const r = await rattrape({ day: '2026-11-19', meal: 'dinner', version: v, answer: 'nothing' })

      expect(r).toMatchObject({ status: 'ok', outcome: 'done', day_complete: true })
      expect(await laCase(sam.userId, '2026-11-19', 'diner')).toMatchObject({ state: 'saute', portion_id: null })
      expect(await saisies(sam.userId)).toEqual([expect.objectContaining({
        day: new Date('2026-11-19T00:00:00'), kind: 'nothing', noted_by: sam.userId, portion_id: null,
        prev_portion_id: gratin.id, prev_state: 'prevu', slot_created: false })])
      expect(await enAttente()).toEqual([{ portion_id: gratin.id, person_id: sam.userId,
        day: new Date('2026-11-19T00:00:00'), meal: 'diner' }])
      // Sans réponse, la part reste réservée sans limite de jour (D20) : jamais libérée par la règle 2.
      expect(await reservees('2026-11-21T22:00:00+01:00')).toContain(gratin.id)
      expect(await etatDeLaPart(gratin.id)).toMatchObject({ state: 'au_frais' })
    }))

  it('« Rien » sur une part congelée la laisse libre ; sur une part à jeter, la délie', () => dans(async () => {
    const chili = await unePart({ label: 'Chili', location: 'congelateur', due_on: '2027-01-30' })
    const dal = await unePart({ label: 'Dal', due_on: '2026-11-19' })
    const v1 = await uneCase(sam.userId, '2026-11-18', 'diner', { portion: chili.id })
    const v2 = await uneCase(sam.userId, '2026-11-19', 'diner', { portion: dal.id })
    expect(await liees()).toEqual([dal.id])

    expect(await rattrape({ day: '2026-11-18', meal: 'dinner', version: v1, answer: 'nothing' }))
      .toMatchObject({ status: 'ok' })
    expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: v2, answer: 'nothing' }))
      .toMatchObject({ status: 'ok' })

    expect(await enAttente()).toEqual([])
    expect(await liees()).toEqual([])
    expect(await reservees()).toEqual([])
    expect(await etatDeLaPart(chili.id)).toEqual({ state: 'au_frais', location: 'congelateur' })
    expect(await etatDeLaPart(dal.id)).toEqual({ state: 'au_frais', location: 'frigo' })
  }))

  it('critère 31 : « pas là » midi et soir, le jour reste incomplet jusqu’à la seconde réponse', () => dans(async () => {
    const midi = await uneCase(sam.userId, '2026-11-17', 'dejeuner', { away: true })
    const soir = await uneCase(sam.userId, '2026-11-17', 'diner', { away: true })

    expect(await rattrape({ day: '2026-11-17', meal: 'lunch', version: midi, answer: 'nothing' }))
      .toMatchObject({ status: 'ok', day_complete: false })
    expect(await rattrape({ day: '2026-11-17', meal: 'dinner', version: soir, answer: 'nothing' }))
      .toMatchObject({ status: 'ok', day_complete: true })
    expect(await laCase(sam.userId, '2026-11-17', 'diner')).toMatchObject({ state: 'saute', away: false })
  }))

  it('« Rien » sur un repas sans case la crée, sautée', () => dans(async () => {
    expect(await rattrape({ day: '2026-11-19', meal: 'lunch', version: 0, answer: 'nothing' }))
      .toMatchObject({ status: 'ok', day_complete: false })
    expect(await laCase(sam.userId, '2026-11-19', 'dejeuner')).toMatchObject({ state: 'saute', portion_id: null })
    expect(await saisies(sam.userId)).toEqual([expect.objectContaining({ kind: 'nothing', slot_created: true,
      prev_state: null })])
  }))

  it('critère 57 : « Je ne sais plus » éteint la carte, laisse le jour incomplet et libère la part à la fin du lendemain',
    () => dans(async () => {
      const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-24' })
      await uneCase(sam.userId, '2026-11-19', 'dejeuner', { state: 'mange' })
      const v = await uneCase(sam.userId, '2026-11-19', 'diner', { portion: gratin.id })

      expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: v, answer: 'skip' }))
        .toMatchObject({ status: 'ok', outcome: 'done', day_complete: false })

      expect(await laCase(sam.userId, '2026-11-19', 'diner'))
        .toMatchObject({ state: 'prevu', portion_id: gratin.id, catchup_skipped: true })
      expect((await cartes()).meals.filter((m: R) => m.day === '2026-11-19')).toEqual([])
      expect(await saisies(sam.userId)).toEqual([])
      expect(await reservees()).toEqual([gratin.id])
      expect(await reservees('2026-11-21T00:00:00+01:00')).toEqual([])
    }))

  it('« Je ne sais plus » sur un repas vide crée la case ; une part à jeter y reste liée (B2)', () => dans(async () => {
    const dal = await unePart({ label: 'Dal', due_on: '2026-11-19' })
    const v = await uneCase(sam.userId, '2026-11-19', 'diner', { portion: dal.id })

    expect(await rattrape({ day: '2026-11-19', meal: 'lunch', version: 0, answer: 'skip' })).toMatchObject({ status: 'ok' })
    expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: v, answer: 'skip' })).toMatchObject({ status: 'ok' })

    expect(await laCase(sam.userId, '2026-11-19', 'dejeuner')).toMatchObject({ state: 'prevu', catchup_skipped: true })
    expect(await liees()).toEqual([dal.id])
    expect((await cartes()).meals.filter((m: R) => m.day === '2026-11-19')).toEqual([])
  }))

  it('rattrape pour l’autre : la saisie est à Léa, notée par Sam ; l’opération est celle de Sam', () => dans(async () => {
    const curry = await unePart({ label: 'Curry de pois chiches', due_on: '2026-11-22', for: lea })
    const v = await uneCase(lea, '2026-11-19', 'diner', { portion: curry.id })

    expect(await rattrape({ person: lea, day: '2026-11-19', meal: 'dinner', version: v, answer: 'eaten_planned' }))
      .toMatchObject({ status: 'ok' })

    expect(await saisies(lea)).toEqual([expect.objectContaining({ kind: 'meal', noted_by: sam.userId,
      portion_id: curry.id })])
    expect(await saisies(sam.userId)).toEqual([])
    const { rows } = await c.query('select person_id, kind from public.week_operation where household_id = $1',
      [sam.householdId])
    expect(rows).toEqual([{ person_id: sam.userId, kind: 'catch_up' }])
  }))

  it('refuse un membre d’un autre foyer ou inconnu (introuvable), sans foyer (aucun_foyer)', () => dans(async () => {
    expect(await rattrape({ person: voisin.userId, day: '2026-11-19', meal: 'dinner', version: 0, answer: 'nothing' }))
      .toEqual({ status: 'introuvable' })
    expect(await rattrape({ person: randomUUID(), day: '2026-11-19', meal: 'dinner', version: 0, answer: 'nothing' }))
      .toEqual({ status: 'introuvable' })
    expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: 0, answer: 'nothing' }, { qui: orphelin }))
      .toEqual({ status: 'aucun_foyer' })
    expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: 0, answer: 'nothing' }, { qui: null }))
      .toEqual({ status: 'aucun_foyer' })
  }))

  it('refuse un repas pas encore passé ou de plus de 7 jours (cible_impossible), une réponse inconnue', () =>
    dans(async () => {
      for (const [day, meal] of [['2026-11-20', 'lunch'], ['2026-11-12', 'dinner'], ['2026-11-21', 'dinner']]) {
        expect(await rattrape({ day, meal, version: 0, answer: 'nothing' })).toEqual({ status: 'cible_impossible' })
      }
      expect(await rattrape({ day: '2026-11-19', meal: 'snack', version: 0, answer: 'nothing' }))
        .toEqual({ status: 'cible_impossible' })
      expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: 0, answer: 'other' }))
        .toEqual({ status: 'donnees_invalides' })
      expect(await rattrape({ day: '2026-11-19', meal: 'dinner', version: -1, answer: 'nothing' }))
        .toEqual({ status: 'donnees_invalides' })
      expect(await saisies(sam.userId)).toEqual([])
    }))

  it('la case a changé depuis la lecture : semaine_changee avec la semaine ; un repas noté : repas_note', () =>
    dans(async () => {
      const v = await uneCase(sam.userId, '2026-11-19', 'diner', { autre: 'Resto' })
      const noteV = await uneCase(sam.userId, '2026-11-18', 'diner', { state: 'mange' })

      const r = await rattrape({ day: '2026-11-19', meal: 'dinner', version: v + 1, answer: 'nothing' })
      expect(r).toMatchObject({ status: 'semaine_changee' })
      expect(r.week.days).toBeDefined()
      expect(await rattrape({ day: '2026-11-18', meal: 'dinner', version: noteV, answer: 'nothing' }))
        .toMatchObject({ status: 'repas_note' })
      expect(await rattrape({ day: '2026-11-19', meal: 'lunch', version: 0, answer: 'nothing' }))
        .toMatchObject({ status: 'ok' })
      expect(await rattrape({ day: '2026-11-19', meal: 'lunch', version: await version(sam.userId, '2026-11-19',
        'dejeuner'), answer: 'skip' })).toMatchObject({ status: 'repas_note' })
    }))

  it('le même identifiant renvoyé ne fait rien de plus ; avec un autre contenu ou par un autre, il est refusé', () =>
    dans(async () => {
      const op = randomUUID()
      const envoi = { op, day: '2026-11-19', meal: 'dinner', version: 0, answer: 'nothing' }
      expect(await rattrape(envoi)).toMatchObject({ status: 'ok', outcome: 'done' })

      const rejeu = await rattrape(envoi)
      expect(rejeu).toMatchObject({ status: 'ok', outcome: 'already_done', day_complete: false })
      expect(rejeu.week.days).toBeDefined()
      expect(await saisies(sam.userId)).toHaveLength(1)
      expect(await rattrape({ ...envoi, answer: 'skip' })).toEqual({ status: 'identifiant_deja_utilise' })
      expect(await rattrape(envoi, { qui: lea })).toEqual({ status: 'identifiant_deja_utilise' })
    }))

  it('rattraper et lire les cartes sont ouverts au seul rôle authenticated ; « jour complet », à aucun', async () => {
    const { rows } = await c.query(`select f.nom, r.rolname
      from pg_roles r
      cross join (values ('public.rattrape_un_repas(uuid, uuid, date, text, integer, text)'),
                         ('public.repas_a_rattraper_de(uuid, date, text)'),
                         ('private.jour_complet(uuid, uuid, date, timestamptz)')) as f (nom)
      where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')
        and has_function_privilege(r.rolname, f.nom, 'execute')
      order by f.nom, r.rolname`)
    expect(rows).toEqual([
      { nom: 'public.rattrape_un_repas(uuid, uuid, date, text, integer, text)', rolname: 'authenticated' },
      { nom: 'public.repas_a_rattraper_de(uuid, date, text)', rolname: 'authenticated' },
    ])
  })
})

describe('« Rien », un repas noté', () => {
  it('un repas noté « rien » est déjà noté, même pour un dessert', () => dans(async () => {
    expect(await rattrape({ person: lea, day: '2026-11-19', meal: 'dinner', version: 0, answer: 'nothing' }))
      .toMatchObject({ status: 'ok' })
    expect(await notePour(lea, '2026-11-19', 'diner', soupe)).toMatchObject({ status: 'repas_deja_note' })
  }))

  it('annuler « Rien » rend le repas prévu et la part qui attendait sa réponse', () => dans(async () => {
    const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-22' })
    const v = await uneCase(lea, '2026-11-19', 'diner', { portion: gratin.id })
    await rattrape({ person: lea, day: '2026-11-19', meal: 'dinner', version: v, answer: 'nothing' })
    const { rows: [{ id }] } = await c.query('select id from public.meal_entry where person_id = $1', [lea])

    expect(await annule(id, 1, { qui: lea })).toMatchObject({ status: 'ok', restored_planned: true,
      entry: { kind: 'nothing', cancelled: true } })

    expect(await laCase(lea, '2026-11-19', 'diner')).toMatchObject({ state: 'prevu', portion_id: gratin.id })
    expect(await enAttente()).toEqual([])
    expect((await cartes(lea, { qui: lea })).meals.map((m: R) => [m.day, m.meal]))
      .toContainEqual(['2026-11-19', 'dinner'])
  }))

  it('annuler « Rien » quand la part a été prise entre-temps : le repas revient sans plat', () => dans(async () => {
    const gratin = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-22' })
    const v = await uneCase(sam.userId, '2026-11-19', 'diner', { portion: gratin.id })
    await rattrape({ day: '2026-11-19', meal: 'dinner', version: v, answer: 'nothing' })
    await c.query(`update public.portion set state = 'jetee' where id = $1`, [gratin.id])
    const { rows: [{ id }] } = await c.query('select id from public.meal_entry where person_id = $1', [sam.userId])

    expect(await annule(id)).toMatchObject({ status: 'ok', restored_planned: false })
    expect(await laCase(sam.userId, '2026-11-19', 'diner')).toMatchObject({ state: 'prevu', portion_id: null })
  }))

  it('annuler « Rien » d’un repas sans case avant lui retire la case', () => dans(async () => {
    await rattrape({ day: '2026-11-19', meal: 'lunch', version: 0, answer: 'nothing' })
    const { rows: [{ id }] } = await c.query('select id from public.meal_entry where person_id = $1', [sam.userId])

    expect(await annule(id)).toMatchObject({ status: 'ok', restored_planned: false })
    expect(await laCase(sam.userId, '2026-11-19', 'dejeuner')).toBeUndefined()
  }))
})

describe('rattraper, les verrous : jamais 40P01', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('rattrape-un-repas-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  /** Une transaction ouverte comme ce membre, à l'heure du fichier, sur une connexion à elle. */
  async function ouvre(qui: string) {
    const o = await connexion()
    ouvertes.push(o)
    await o.query('begin')
    await o.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: qui, role: 'authenticated' }), MAINTENANT])
    await o.query('set local role authenticated')
    return o
  }

  it('Sam rattrape le repas de Léa pendant qu’elle le note : il attend, puis voit le repas noté', async () => {
    const lasagnes = await unePart({ due_on: '2026-11-23', foyer: s.householdId }, proprio)
    const v = await uneCase(l, '2026-11-19', 'diner', { portion: lasagnes.id, foyer: s.householdId }, proprio)
    const note = await ouvre(l)
    expect((await note.query(`select public.note_un_repas($1, '2026-11-19', 'diner', '2026-11-20', 'dejeuner', null, $2)
      as r`, [randomUUID(), mange(lasagnes.id)])).rows[0].r).toMatchObject({ status: 'ok' })
    const rattrapage = await ouvre(s.userId)
    const r = suivie(rattrapage.query('select public.rattrape_un_repas($1, $2, \'2026-11-19\', \'dinner\', $3, $4) as r',
      [randomUUID(), l, v, 'eaten_planned']))
    await attends(300)
    expect(r.fini, 'le rattrapage n’a pas attendu le repas').toBe(false)

    await note.query('commit')
    expect((await r.p).rows[0].r).toMatchObject({ status: 'semaine_changee' })
    await rattrapage.query('rollback')
  })

  it('la part de remplacement prise par un autre repas pendant l’écriture : le rattrapage attend, puis plus_de_part',
    async () => {
      const partie = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-23', foyer: s.householdId }, proprio)
      const libre = await unePart({ label: 'Gratin dauphinois', due_on: '2026-11-23', foyer: s.householdId }, proprio)
      await proprio.query('update public.portion set dish_id = $2 where id = $1', [libre.id, partie.dish_id])
      await proprio.query(`update public.portion set state = 'jetee' where id = $1`, [partie.id])
      const v = await uneCase(s.userId, '2026-11-18', 'diner', { portion: partie.id, foyer: s.householdId }, proprio)
      const change = await ouvre(l)
      expect((await change.query(`select public.change_un_repas($1, '2026-11-21', 'dinner', $2) as r`, [randomUUID(),
        JSON.stringify([{ person_id: l, slot_version: 0, plan: { kind: 'portion', dish_id: partie.dish_id } }])]))
        .rows[0].r).toMatchObject({ status: 'ok' })
      const rattrapage = await ouvre(s.userId)
      const r = suivie(rattrapage.query('select public.rattrape_un_repas($1, $2, \'2026-11-18\', \'dinner\', $3, $4) as r',
        [randomUUID(), s.userId, v, 'eaten_planned']))
      await attends(300)
      expect(r.fini, 'le rattrapage n’a pas attendu la part').toBe(false)

      await change.query('commit')
      expect((await r.p).rows[0].r).toMatchObject({ status: 'plus_de_part' })
      await rattrapage.query('rollback')
    })
})
