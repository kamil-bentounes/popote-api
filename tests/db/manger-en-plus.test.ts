/**
 * « + Manger autre chose en plus » (plan Semaine et Frigo, W14b ; D21, D23, A-1 ; critères 38, 66 à 69).
 * L'item `chosen_portion` de `private.ecrit_un_repas` (plusieurs permis) mange une part bonne du foyer, choisie avec sa
 * version : celle d'un autre plat, prévue pour l'autre ou pour un autre jour, ou du congélateur (sortie puis mangée).
 * La part est consommée directement, sa nutrition passe par un `meal_extra` `planifie = false`, son état d'avant est
 * gardé (`meal_entry_portion`) ; le repas prévu n'est jamais modifié, un repas vide ou « pas là » devient « autre
 * chose ». Le repas qui perd sa part le dit (`lost_meals`), avec un remplacement (`replacement_offers`) ; annuler rend
 * chaque part, celle du congélateur SORTIE, avec ses repas d'avant encore libres, les autres dans `lost_meals` (0953).
 *
 * Les cas tournent dans une transaction annulée, en rôle `authenticated`, l'heure de la base posée (`popote.maintenant`) :
 * le vendredi 20 novembre 2026 à 10 h (Paris) sauf mention. Les verrous se prouvent entre deux connexions, sur des
 * lignes validées d'un foyer neuf.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { admin, makeActor, type Actor } from './helpers/db'
import { attends, connexion, suivie } from './helpers/pg'

const MAINTENANT = '2026-11-20T10:00:00+01:00'

let c: pg.Client
let sam: Actor
let voisin: Actor
let lea: string
const ouvertes: pg.Client[] = []

async function unMembre(foyer: Actor, prenom: string) {
  const db = admin()
  const { data: u, error } = await db.auth.admin.createUser({
    email: `en-plus-${randomUUID()}@test.local`, password: 'test-password-12345', email_confirm: true })
  expect(error).toBeNull()
  expect((await db.from('user_profile').insert({ id: u!.user.id, household_id: foyer.householdId, display_name: prenom }))
    .error).toBeNull()
  return u!.user.id
}

beforeAll(async () => {
  c = await connexion()
  sam = await makeActor('en-plus-sam')
  voisin = await makeActor('en-plus-voisin')
  lea = await unMembre(sam, 'Léa')
})
afterAll(async () => {
  for (const o of ouvertes) await o.end().catch(() => {})
  await c.end()
})

type R = Record<string, any>
type Appel = { at?: string, qui?: string }

/** Le cas entier dans une transaction annulée : les lignes s'écrivent en propriétaire, les appels en `authenticated`. */
async function dans(cas: () => Promise<void>) {
  await c.query('begin')
  try { await cas() } finally { await c.query('rollback') }
}

async function comme<T = R>(sql: string, valeurs: unknown[], { at = MAINTENANT, qui = sam.userId }: Appel = {},
  client: pg.Client = c) {
  await client.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
    [JSON.stringify({ sub: qui, role: 'authenticated' }), at])
  await client.query('set local role authenticated')
  const { rows: [{ r }] } = await client.query(sql, valeurs)
  await client.query('reset role')
  return r as T
}

type Part = { id: string, dish_id: string, version: number }
type FaitsDePart = { label?: string, location?: 'frigo' | 'congelateur', state?: string, due_on?: string,
  cooked_on?: string, pour?: string | null, foyer?: string }
/** Une part de gratin du frigo, cuisinée mercredi, bonne jusqu'à dimanche ; du congélateur, congelée le 1er novembre. */
async function unePart({ label = 'Gratin dauphinois', location = 'frigo', state = 'au_frais', due_on = '2026-11-22',
  cooked_on = '2026-11-18', pour = null, foyer = sam.householdId }: FaitsDePart = {}, client: pg.Client = c) {
  const { rows: [p] } = await client.query(`insert into public.portion
      (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state, frozen_at, due_on,
       cooked_on, for_user_id)
    values ($1, $2, 300, 420, 12, 3, 40, 22, $3, $4, case when $3 = 'congelateur' then timestamptz '2026-11-01T12:00Z' end,
            $5, $6, $7)
    returning id, dish_id, version`, [foyer, label, location, state, due_on, cooked_on, pour])
  return p as Part
}

/** Une case de `personne` ; rend son identifiant. La part qu'elle réserve monte de version : sa copie la suit. */
async function uneCase(personne: string, day: string, meal: string, state: string, part: Part | null = null,
  { away = false, foyer = sam.householdId }: { away?: boolean, foyer?: string } = {}, client: pg.Client = c) {
  const { rows: [s] } = await client.query(`insert into public.meal_slot
      (household_id, user_profile_id, day, meal, state, portion_id, away, eaten_at)
    values ($1, $2, $3, $4, $5, $6, $7, case when $5 = 'mange' then $3::date + time '12:00' end)
    returning id`, [foyer, personne, day, meal, state, part?.id ?? null, away])
  if (part) {
    const { rows: [p] } = await client.query('select version from public.portion where id = $1', [part.id])
    part.version = p.version
  }
  return s.id as string
}

const choisie = (p: Part, plus: R = {}) =>
  ({ type: 'chosen_portion', portion_id: p.id, portion_version: p.version, ...plus })
const prevue = (p: Part) => ({ type: 'planned_dish', portion_id: p.id })

/** Sam note le repas de `personne` (lui-même par défaut), à l'écran de vendredi midi. */
const note = (day: string, meal: string, items: unknown, { personne = sam.userId, entry = randomUUID(), ...appel }:
  Appel & { personne?: string, entry?: string } = {}) =>
  comme(`select public.note_un_repas_pour($1, $2, $3, $4, '2026-11-20', 'dejeuner', null, $5, null) as r`,
    [personne, entry, day, meal, JSON.stringify(items)], appel)

const annule = (entry: string, appel: Appel = {}) =>
  comme(`select public.annule_une_saisie($1, 1, '2026-11-20', 'dejeuner') as r`, [entry], appel)

async function laPart(id: string) {
  const { rows } = await c.query(`select location, state, taken_out_on::text, due_on::text, etat_avant_mangee, version
    from public.portion where id = $1`, [id])
  return rows[0] as R | undefined
}

async function laCase(personne: string, day: string, meal: string) {
  const { rows } = await c.query(`select state, portion_id from public.meal_slot
    where user_profile_id = $1 and day = $2 and meal = $3`, [personne, day, meal])
  return rows[0] as R | undefined
}

async function extrasDe(personne: string, day: string, meal: string) {
  const { rows } = await c.query(`select x.label, x.kcal::int, x.protein_g::float, x.grams::float, x.planifie
    from public.meal_extra x join public.meal_slot s on s.id = x.meal_slot_id
    where s.user_profile_id = $1 and s.day = $2 and s.meal = $3 order by x.planifie desc, x.label`, [personne, day, meal])
  return rows
}

async function avant(entry: string) {
  const { rows } = await c.query(`select portion_id, before, version_after from public.meal_entry_portion
    where entry_id = $1 order by portion_id`, [entry])
  return rows
}

async function avis() {
  const { rows } = await c.query(`select owner_id, taken_by, day::text, meal from public.portion_taken_notice
    where household_id = $1 order by day, meal`, [sam.householdId])
  return rows
}

async function saisie(entry: string) {
  const { rows } = await c.query('select kind, person_id, noted_by, cancelled_at from public.meal_entry where id = $1',
    [entry])
  return rows[0] as R | undefined
}

const energie = async (appel: Appel = {}) =>
  (await comme(`select public.aujourdhui_etat('2026-11-20', 'dejeuner') as r`, [], appel)).journey.energy.value as number

describe('manger en plus : le repas prévu reste prévu', () => {
  it('critère 66 : deux parts de gratin en plus sur le gratin prévu de ce soir ; le stock baisse, les jauges montent',
    () => dans(async () => {
      const prevuCeSoir = await unePart()
      const [deux, trois] = [await unePart(), await unePart()]
      await uneCase(sam.userId, '2026-11-20', 'diner', 'prevu', prevuCeSoir)
      const jauge = await energie()
      const entry = randomUUID()

      const r = await note('2026-11-20', 'diner', [choisie(deux), choisie(trois)], { entry })

      expect(r).toMatchObject({
        status: 'ok', replay: false, outcome: 'done', release_offer: null, lost_meals: [], replacement_offers: [],
        entry: { id: entry, version: 1, kind: 'addition', day: '2026-11-20', meal: 'dinner' },
        lines: [{ index: 0, result: 'noted', kcal: 420, protein_g: 12 }, { index: 1, result: 'noted', kcal: 420,
          protein_g: 12 }],
      })
      expect(r.today.journey.energy.value).toBe(jauge + 840)
      expect(await laCase(sam.userId, '2026-11-20', 'diner')).toEqual({ state: 'prevu', portion_id: prevuCeSoir.id })
      expect(await laPart(prevuCeSoir.id)).toMatchObject({ state: 'au_frais', version: prevuCeSoir.version })
      expect(await laPart(deux.id)).toMatchObject({ location: 'frigo', state: 'mangee', etat_avant_mangee: 'au_frais' })
      expect(await laPart(trois.id)).toMatchObject({ state: 'mangee' })
      expect(await extrasDe(sam.userId, '2026-11-20', 'diner')).toEqual([
        { label: 'Gratin dauphinois', kcal: 420, protein_g: 12, grams: 300, planifie: false },
        { label: 'Gratin dauphinois', kcal: 420, protein_g: 12, grams: 300, planifie: false },
      ])
      const gardes = await avant(entry)
      expect(gardes.map(g => g.portion_id).sort()).toEqual([deux.id, trois.id].sort())
      expect(gardes[0].before).toEqual({ location: 'frigo', state: 'au_frais', taken_out_on: null, due_on: '2026-11-22',
        frozen_at: null, expires_at: expect.any(String) })
      for (const g of gardes) expect(g.version_after).toBe((await laPart(g.portion_id))!.version)
    }))

  it('critère 67 : une part d\'un autre plat s\'ajoute avec ses valeurs ; « Resto » prévu reste prévu',
    () => dans(async () => {
      const slot = await uneCase(sam.userId, '2026-11-20', 'diner', 'prevu')
      await c.query(`insert into public.meal_extra (meal_slot_id, label, kcal, planifie) values ($1, 'Resto', 0, true)`,
        [slot])
      const lasagnes = await unePart({ label: 'Lasagnes' })

      const r = await note('2026-11-20', 'diner', [choisie(lasagnes)])

      expect(r).toMatchObject({ status: 'ok', entry: { kind: 'addition' }, lines: [{ kcal: 420, result: 'noted' }] })
      expect(await laCase(sam.userId, '2026-11-20', 'diner')).toEqual({ state: 'prevu', portion_id: null })
      expect((await extrasDe(sam.userId, '2026-11-20', 'diner')).map(x => [x.label, x.planifie]))
        .toEqual([['Resto', true], ['Lasagnes', false]])
    }))

  it('un repas vide ou « pas là » devient « autre chose » ; un repas noté reçoit l\'ajout', () => dans(async () => {
    const [un, deux, trois] = [await unePart(), await unePart(), await unePart()]
    await uneCase(sam.userId, '2026-11-19', 'diner', 'prevu', null, { away: true })
    const mange = await unePart()
    await uneCase(sam.userId, '2026-11-19', 'dejeuner', 'mange', mange)

    expect(await note('2026-11-18', 'diner', [choisie(un)])).toMatchObject({ status: 'ok', entry: { kind: 'meal' } })
    expect(await note('2026-11-19', 'diner', [choisie(deux)])).toMatchObject({ status: 'ok', entry: { kind: 'meal' } })
    expect(await note('2026-11-19', 'dejeuner', [choisie(trois)]))
      .toMatchObject({ status: 'ok', outcome: 'done', entry: { kind: 'addition' } })

    expect(await laCase(sam.userId, '2026-11-18', 'diner')).toEqual({ state: 'mange', portion_id: null })
    expect(await laCase(sam.userId, '2026-11-19', 'diner')).toEqual({ state: 'mange', portion_id: null })
    expect(await laCase(sam.userId, '2026-11-19', 'dejeuner')).toEqual({ state: 'mange', portion_id: mange.id })
    expect(await extrasDe(sam.userId, '2026-11-18', 'diner')).toHaveLength(1)
  }))

  it('critère 38 : le plat prévu de Sam et la part prévue de Léa au même repas, chacune avec ses valeurs',
    () => dans(async () => {
      const aSam = await unePart({ pour: sam.userId })
      const aLea = await unePart({ pour: lea })
      await uneCase(sam.userId, '2026-11-20', 'dejeuner', 'prevu', aSam)
      await uneCase(lea, '2026-11-20', 'diner', 'prevu', aLea)

      const r = await note('2026-11-20', 'dejeuner', [prevue(aSam), choisie(aLea)])

      expect(r).toMatchObject({ status: 'ok', entry: { kind: 'meal' },
        lines: [{ index: 0, result: 'noted', kcal: 420 }, { index: 1, result: 'noted', kcal: 420 }],
        lost_meals: [{ day: '2026-11-20', meal: 'dinner', person_id: lea }] })
      expect(await laCase(sam.userId, '2026-11-20', 'dejeuner')).toEqual({ state: 'mange', portion_id: aSam.id })
      expect(await laCase(lea, '2026-11-20', 'diner')).toEqual({ state: 'prevu', portion_id: null })
      expect(await laPart(aLea.id)).toMatchObject({ state: 'mangee' })
      expect(await avis()).toEqual([{ owner_id: lea, taken_by: sam.userId, day: '2026-11-20', meal: 'diner' }])
    }))

  it('pour Léa : la saisie est la sienne, notée par Sam', () => dans(async () => {
    const part = await unePart()
    const entry = randomUUID()
    expect(await note('2026-11-20', 'dejeuner', [choisie(part)], { personne: lea, entry }))
      .toMatchObject({ status: 'ok' })
    expect(await saisie(entry)).toMatchObject({ kind: 'meal', person_id: lea, noted_by: sam.userId })
    expect(await extrasDe(lea, '2026-11-20', 'dejeuner')).toHaveLength(1)
  }))
})

describe('manger en plus : les repas qui perdent leur part (critère 68)', () => {
  it('la part de Léa lundi soir, prise par Sam : lundi soir est « rien de prévu », Léa est avertie, un remplacement',
    () => dans(async () => {
      const deLea = await unePart({ due_on: '2026-11-24' })
      const lundi = await uneCase(lea, '2026-11-23', 'diner', 'prevu', deLea)
      // Le remplacement : bon lundi, libre, du même plat d'abord, du frigo d'abord.
      await unePart({ label: 'Lasagnes', due_on: '2026-11-25' })
      await unePart({ location: 'congelateur', due_on: '2027-01-30' })
      await unePart({ due_on: '2026-11-23' })
      await unePart({ due_on: '2026-11-25', pour: sam.userId })
      const reservee = await unePart({ due_on: '2026-11-25' })
      await uneCase(sam.userId, '2026-11-24', 'diner', 'prevu', reservee)
      const libre = await unePart({ due_on: '2026-11-26' })

      const r = await note('2026-11-20', 'dejeuner', [choisie(deLea)])

      const { rows: [{ version }] } = await c.query('select version from public.meal_slot where id = $1', [lundi])
      expect(r).toMatchObject({ status: 'ok',
        lost_meals: [{ day: '2026-11-23', meal: 'dinner', person_id: lea }],
        replacement_offers: [{ portion_id: libre.id, day: '2026-11-23', meal: 'dinner', person_id: lea,
          slot_version: version, dish_id: libre.dish_id, short_name: 'Gratin dauphinois' }] })
      expect(await laCase(lea, '2026-11-23', 'diner')).toEqual({ state: 'prevu', portion_id: null })
      expect(await avis()).toEqual([{ owner_id: lea, taken_by: sam.userId, day: '2026-11-23', meal: 'diner' }])
    }))

  it('sa propre part de dimanche soir : le repas la perd, sans avis ; un repas passé, sans remplacement ; une part par '
    + 'repas, tant qu\'il en reste', () => dans(async () => {
    const [un, deux, trois] = [await unePart({ due_on: '2026-11-25' }), await unePart({ due_on: '2026-11-25' }),
      await unePart({ due_on: '2026-11-25' })]
    await uneCase(sam.userId, '2026-11-22', 'diner', 'prevu', un)
    await uneCase(sam.userId, '2026-11-23', 'dejeuner', 'prevu', deux)
    await uneCase(lea, '2026-11-19', 'diner', 'prevu', trois)
    const reste = await unePart({ due_on: '2026-11-25' })

    const r = await note('2026-11-20', 'dejeuner', [choisie(un), choisie(deux), choisie(trois)])

    expect(r.lost_meals).toEqual([
      { day: '2026-11-19', meal: 'dinner', person_id: lea },
      { day: '2026-11-22', meal: 'dinner', person_id: sam.userId },
      { day: '2026-11-23', meal: 'lunch', person_id: sam.userId },
    ])
    expect(r.replacement_offers).toEqual([expect.objectContaining({ portion_id: reste.id, day: '2026-11-22',
      meal: 'dinner', person_id: sam.userId })])
    expect(await avis()).toEqual([{ owner_id: lea, taken_by: sam.userId, day: '2026-11-19', meal: 'diner' }])
  }))
})

describe('manger en plus : du congélateur, sortie puis mangée (critère 69)', () => {
  it('le curry du congélateur est compté sortie puis mangé ; annulé, il revient SORTI, jamais au congélateur',
    () => dans(async () => {
      const curry = await unePart({ label: 'Curry', location: 'congelateur', due_on: '2027-01-30' })
      const entry = randomUUID()

      expect(await note('2026-11-20', 'dejeuner', [choisie(curry)], { entry })).toMatchObject({ status: 'ok' })

      const mange = await laPart(curry.id)
      expect(mange).toMatchObject({ location: 'frigo', state: 'mangee', taken_out_on: '2026-11-20',
        etat_avant_mangee: 'decongelee' })
      expect((await avant(entry))[0].before).toMatchObject({ location: 'congelateur', state: 'au_frais',
        due_on: '2027-01-30', frozen_at: expect.any(String) })

      expect(await annule(entry)).toMatchObject({ status: 'ok', restored_planned: false })
      expect(await laPart(curry.id)).toMatchObject({ location: 'frigo', state: 'decongelee',
        taken_out_on: '2026-11-20', due_on: mange!.due_on, etat_avant_mangee: null })
    }))

  it('annulé après sa date de sortie, il revient sorti et « à jeter »', () => dans(async () => {
    const curry = await unePart({ label: 'Curry', location: 'congelateur', due_on: '2027-01-30' })
    const entry = randomUUID()
    expect(await note('2026-11-20', 'dejeuner', [choisie(curry)], { entry })).toMatchObject({ status: 'ok' })

    expect(await annule(entry, { at: '2026-11-24T10:00:00+01:00' })).toMatchObject({ status: 'ok' })

    const rendue = await laPart(curry.id)
    expect(rendue).toMatchObject({ location: 'frigo', state: 'decongelee', taken_out_on: '2026-11-20' })
    expect(rendue!.due_on <= '2026-11-24').toBe(true)
  }))
})

describe('manger en plus : annuler', () => {
  it('chaque part revient à son état ; le repas prévu n\'a pas bougé ; un repas vide le redevient', () => dans(async () => {
    const prevuCeSoir = await unePart()
    const [un, deux] = [await unePart(), await unePart()]
    await uneCase(sam.userId, '2026-11-20', 'diner', 'prevu', prevuCeSoir)
    const [ajout, vide] = [randomUUID(), randomUUID()]
    expect(await note('2026-11-20', 'diner', [choisie(un)], { entry: ajout })).toMatchObject({ status: 'ok' })
    expect(await note('2026-11-18', 'diner', [choisie(deux)], { entry: vide })).toMatchObject({ status: 'ok' })

    expect(await annule(ajout)).toMatchObject({ status: 'ok', restored_planned: true })
    expect(await annule(vide)).toMatchObject({ status: 'ok' })

    expect(await laPart(un.id)).toMatchObject({ location: 'frigo', state: 'au_frais', due_on: '2026-11-22',
      etat_avant_mangee: null })
    expect(await laPart(deux.id)).toMatchObject({ state: 'au_frais' })
    expect(await laCase(sam.userId, '2026-11-20', 'diner')).toEqual({ state: 'prevu', portion_id: prevuCeSoir.id })
    expect(await extrasDe(sam.userId, '2026-11-20', 'diner')).toEqual([])
    expect(await laCase(sam.userId, '2026-11-18', 'diner')).toBeUndefined()
  }))

  it('chaque part reprend ses repas d\'avant encore libres, l\'avis de Léa s\'efface, une case partie renaît ; '
    + 'rejouée, la même réponse (spec § 10)', () => dans(async () => {
    const [un, deux, trois] = [await unePart({ due_on: '2026-11-25' }), await unePart({ due_on: '2026-11-25' }),
      await unePart({ due_on: '2026-11-25' })]
    await uneCase(sam.userId, '2026-11-22', 'diner', 'prevu', un)
    await uneCase(lea, '2026-11-23', 'dejeuner', 'prevu', deux)
    await uneCase(sam.userId, '2026-11-21', 'diner', 'prevu', trois)
    const entry = randomUUID()
    expect(await note('2026-11-20', 'dejeuner', [choisie(un), choisie(deux), choisie(trois)], { entry }))
      .toMatchObject({ status: 'ok' })
    expect(await avis()).toHaveLength(1)
    await c.query(`delete from public.meal_slot where user_profile_id = $1 and day = '2026-11-21'`, [sam.userId])

    const r = await annule(entry)

    expect(r).toMatchObject({ status: 'ok', lost_meals: [] })
    expect(await laCase(sam.userId, '2026-11-22', 'diner')).toEqual({ state: 'prevu', portion_id: un.id })
    expect(await laCase(lea, '2026-11-23', 'dejeuner')).toEqual({ state: 'prevu', portion_id: deux.id })
    expect(await laCase(sam.userId, '2026-11-21', 'diner')).toEqual({ state: 'prevu', portion_id: trois.id })
    expect(await avis()).toEqual([])
    expect(await annule(entry)).toEqual({ ...r, replay: true })
  }))

  it('un repas pris depuis, ou que la part sortie du congélateur n\'atteint plus, est dans lost_meals ; la part reste '
    + 'libre, et l\'avis de Léa reste', () => dans(async () => {
    const un = await unePart({ due_on: '2026-11-25' })
    const deux = await unePart({ due_on: '2026-11-25' })
    const curry = await unePart({ label: 'Curry', location: 'congelateur', due_on: '2027-01-30' })
    const autre = await unePart({ label: 'Chili', due_on: '2026-11-25' })
    await uneCase(sam.userId, '2026-11-22', 'diner', 'prevu', un)
    await uneCase(lea, '2026-11-23', 'dejeuner', 'prevu', deux)
    await uneCase(sam.userId, '2026-11-24', 'diner', 'prevu', curry)
    const entry = randomUUID()
    expect(await note('2026-11-20', 'dejeuner', [choisie(un), choisie(deux), choisie(curry)], { entry }))
      .toMatchObject({ status: 'ok' })
    await c.query(`update public.meal_slot set portion_id = $2 where user_profile_id = $1 and day = '2026-11-22'`,
      [sam.userId, autre.id])
    await c.query(`update public.meal_slot set away = true where user_profile_id = $1 and day = '2026-11-23'`, [lea])

    const r = await annule(entry)

    expect(r).toMatchObject({ status: 'ok', lost_meals: [
      { day: '2026-11-22', meal: 'dinner', person_id: sam.userId, reason: 'taken' },
      { day: '2026-11-23', meal: 'lunch', person_id: lea, reason: 'taken' },
      { day: '2026-11-24', meal: 'dinner', person_id: sam.userId, reason: 'expires_before' },
    ] })
    expect(await laCase(sam.userId, '2026-11-22', 'diner')).toEqual({ state: 'prevu', portion_id: autre.id })
    expect(await laCase(lea, '2026-11-23', 'dejeuner')).toEqual({ state: 'prevu', portion_id: null })
    expect(await laCase(sam.userId, '2026-11-24', 'diner')).toEqual({ state: 'prevu', portion_id: null })
    expect((await laPart(curry.id))!.due_on <= '2026-11-24').toBe(true)
    expect(await avis()).toHaveLength(1)
    expect(await annule(entry)).toEqual({ ...r, replay: true })
  }))

  it('le repas d\'un membre parti du foyer depuis ne se rend pas, et l\'annulation passe', () => dans(async () => {
    const part = await unePart({ due_on: '2026-11-25' })
    await uneCase(lea, '2026-11-23', 'dejeuner', 'prevu', part)
    const entry = randomUUID()
    expect(await note('2026-11-20', 'dejeuner', [choisie(part)], { entry })).toMatchObject({ status: 'ok' })
    await c.query('delete from public.meal_slot where user_profile_id = $1', [lea])
    await c.query('update public.user_profile set household_id = $2 where id = $1', [lea, voisin.householdId])

    expect(await annule(entry)).toMatchObject({ status: 'ok', lost_meals: [] })
    expect(await laCase(lea, '2026-11-23', 'dejeuner')).toBeUndefined()
    expect((await laPart(part.id))!.state).toBe('au_frais')
  }))

  it('une part changée depuis : part_plus_disponible, rien n\'est défait ; une part retirée depuis : les autres '
    + 'reviennent', () => dans(async () => {
    const [un, deux] = [await unePart(), await unePart()]
    const [changee, retiree] = [randomUUID(), randomUUID()]
    expect(await note('2026-11-20', 'dejeuner', [choisie(un)], { entry: changee })).toMatchObject({ status: 'ok' })
    await c.query(`update public.portion set label = 'Gratin' where id = $1`, [un.id])

    expect(await annule(changee)).toMatchObject({ status: 'part_plus_disponible' })
    expect(await saisie(changee)).toMatchObject({ cancelled_at: null })
    expect(await extrasDe(sam.userId, '2026-11-20', 'dejeuner')).toHaveLength(1)

    const trois = await unePart()
    expect(await note('2026-11-20', 'diner', [choisie(deux), choisie(trois)], { entry: retiree }))
      .toMatchObject({ status: 'ok' })
    await c.query('delete from public.portion where id = $1', [deux.id])
    expect(await annule(retiree)).toMatchObject({ status: 'ok' })
    expect(await laPart(trois.id)).toMatchObject({ state: 'au_frais' })
  }))
})

describe('manger en plus : les refus', () => {
  it('critère 67, A-1 : une part à jeter est refusée (part_non_eligible), rien n\'est écrit', () => dans(async () => {
    const bonne = await unePart()
    const aJeter = await unePart({ due_on: '2026-11-20' })
    const entry = randomUUID()

    const r = await note('2026-11-20', 'dejeuner', [choisie(bonne), choisie(aJeter)], { entry })

    expect(r).toMatchObject({ status: 'part_non_eligible', parts: [{ portion_id: aJeter.id, reason: 'to_discard' }] })
    expect(r.today).toBeDefined()
    expect(await saisie(entry)).toBeUndefined()
    expect(await laPart(bonne.id)).toMatchObject({ state: 'au_frais', version: bonne.version })
    expect(await extrasDe(sam.userId, '2026-11-20', 'dejeuner')).toEqual([])
  }))

  it('« Je l\'ai mangée » (expired_ok) : une part à jeter, sur un repas passé seulement', () => dans(async () => {
    const aJeter = await unePart({ due_on: '2026-11-19' })

    expect(await note('2026-11-20', 'dejeuner', [choisie(aJeter, { expired_ok: true })]))
      .toMatchObject({ status: 'part_non_eligible', parts: [{ portion_id: aJeter.id, reason: 'to_discard' }] })
    expect(await note('2026-11-19', 'diner', [choisie(aJeter)]))
      .toMatchObject({ status: 'part_non_eligible' })
    expect(await note('2026-11-19', 'diner', [choisie(aJeter, { expired_ok: true })]))
      .toMatchObject({ status: 'ok', lines: [{ result: 'noted', kcal: 420 }] })
    expect(await laPart(aJeter.id)).toMatchObject({ state: 'mangee' })
  }))

  it('une part mangée ou jetée, à sa version : part_non_eligible, avec la raison de chacune', () => dans(async () => {
    const mangee = await unePart({ state: 'mangee' })
    const jetee = await unePart({ state: 'jetee' })

    expect(await note('2026-11-20', 'dejeuner', [choisie(jetee), choisie(mangee)])).toMatchObject({
      status: 'part_non_eligible',
      parts: expect.arrayContaining([{ portion_id: mangee.id, reason: 'eaten' },
        { portion_id: jetee.id, reason: 'discarded' }]) })
  }))

  it('une part cuisinée après le jour du repas : part_non_eligible (cooked_after) ; le jour même, elle se mange',
    () => dans(async () => {
      const deJeudi = await unePart({ cooked_on: '2026-11-19' })

      expect(await note('2026-11-18', 'diner', [choisie(deJeudi)]))
        .toMatchObject({ status: 'part_non_eligible', parts: [{ portion_id: deJeudi.id, reason: 'cooked_after' }] })
      expect(await laPart(deJeudi.id)).toMatchObject({ state: 'au_frais', version: deJeudi.version })
      expect(await note('2026-11-19', 'diner', [choisie(deJeudi)])).toMatchObject({ status: 'ok' })
    }))

  it('une version qui a changé : parts_changees ; une part inconnue ou d\'un autre foyer : part_plus_disponible',
    () => dans(async () => {
      const part = await unePart()
      const ailleurs = await unePart({ foyer: voisin.householdId })

      expect(await note('2026-11-20', 'dejeuner', [{ ...choisie(part), portion_version: part.version + 1 }]))
        .toMatchObject({ status: 'parts_changees', today: expect.any(Object) })
      expect(await note('2026-11-20', 'dejeuner', [choisie(ailleurs)])).toMatchObject({ status: 'part_plus_disponible' })
      expect(await note('2026-11-20', 'dejeuner', [{ ...choisie(part), portion_id: randomUUID() }]))
        .toMatchObject({ status: 'part_plus_disponible' })
      expect(await laPart(ailleurs.id)).toMatchObject({ state: 'au_frais', version: ailleurs.version })
      expect(await laPart(part.id)).toMatchObject({ state: 'au_frais', version: part.version })
    }))

  it('une ligne mal formée, une part en double, celle du plat prévu ou celle que porte le repas : donnees_invalides',
    () => dans(async () => {
      const part = await unePart()
      const autre = await unePart()
      await uneCase(sam.userId, '2026-11-20', 'diner', 'prevu', autre)
      const invalide = { status: 'donnees_invalides' }

      for (const ligne of [
        { type: 'chosen_portion', portion_id: part.id },
        { ...choisie(part), portion_version: 0 },
        { ...choisie(part), portion_version: 1.5 },
        { ...choisie(part), portion_version: '1' },
        { ...choisie(part), expired_ok: 'oui' },
        { ...choisie(part), portion_id: 'pas-un-uuid' },
        { ...choisie(part), label: 'Gratin' },
      ]) expect(await note('2026-11-20', 'dejeuner', [ligne])).toEqual(invalide)
      expect(await note('2026-11-20', 'dejeuner', [choisie(part), choisie(part)])).toEqual(invalide)
      expect(await note('2026-11-20', 'diner', [prevue(autre), choisie(autre)])).toEqual(invalide)
      expect(await note('2026-11-20', 'diner', [choisie(autre)])).toMatchObject(invalide)
      expect(await laPart(autre.id)).toMatchObject({ state: 'au_frais', version: autre.version })
    }))

  it('un repas noté « rien » : repas_deja_note', () => dans(async () => {
    const part = await unePart()
    await uneCase(sam.userId, '2026-11-19', 'diner', 'saute')
    await c.query(`insert into public.meal_entry (id, household_id, person_id, noted_by, day, meal, kind, finalisee,
      contenu) values ($1, $2, $3, $3, '2026-11-19', 'diner', 'nothing', true, sha256('rien'))`,
    [randomUUID(), sam.householdId, sam.userId])
    expect(await note('2026-11-19', 'diner', [choisie(part)])).toMatchObject({ status: 'repas_deja_note' })
  }))
})

describe('manger en plus : le rejeu', () => {
  it('le même envoi ne mange rien de plus ; le même identifiant pour d\'autres parts : identifiant_deja_utilise',
    () => dans(async () => {
      const [un, deux] = [await unePart(), await unePart()]
      await uneCase(sam.userId, '2026-11-23', 'diner', 'prevu', un)
      const entry = randomUUID()
      expect(await note('2026-11-20', 'dejeuner', [choisie(un)], { entry }))
        .toMatchObject({ status: 'ok', lost_meals: [expect.any(Object)] })
      const version = (await laPart(un.id))!.version

      expect(await note('2026-11-20', 'dejeuner', [choisie(un)], { entry })).toMatchObject({
        status: 'ok', replay: true, outcome: 'already_done', lost_meals: [], replacement_offers: [],
        lines: [{ result: 'already_noted', kcal: 420 }] })
      expect(await laPart(un.id)).toMatchObject({ version })
      expect(await note('2026-11-20', 'dejeuner', [choisie(deux)], { entry }))
        .toMatchObject({ status: 'identifiant_deja_utilise' })
    }))
})

describe('manger en plus : les jours de 23 et 25 heures', () => {
  it('à 23 h 59 une part qui finit le lendemain se mange ; à 0 h 05 elle est à jeter', () => dans(async () => {
    for (const [veille, lendemain] of [['2027-03-28', '2027-03-29'], ['2026-10-25', '2026-10-26']]) {
      const part = await unePart({ due_on: lendemain, cooked_on: veille })
      const decalage = veille === '2027-03-28' ? '+02:00' : '+01:00'
      expect(await note(veille, 'diner', [choisie(part)], { at: `${veille}T23:59:00${decalage}` }))
        .toMatchObject({ status: 'ok' })
      const suivante = await unePart({ due_on: lendemain, cooked_on: veille })
      expect(await note(lendemain, 'dejeuner', [choisie(suivante)], { at: `${lendemain}T00:05:00${decalage}` }))
        .toMatchObject({ status: 'part_non_eligible', parts: [{ reason: 'to_discard' }] })
    }
  }))
})

describe('manger en plus : les verrous', () => {
  let s: Actor
  let l: string
  let proprio: pg.Client

  beforeAll(async () => {
    s = await makeActor('en-plus-verrous')
    l = await unMembre(s, 'Léa')
    proprio = await connexion()
    ouvertes.push(proprio)
  })

  async function ouvre(qui: string) {
    const o = await connexion()
    ouvertes.push(o)
    await o.query('begin')
    await o.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: qui, role: 'authenticated' }), MAINTENANT])
    await o.query('set local role authenticated')
    return o
  }

  it('Sam et Léa prennent les deux mêmes parts dans deux ordres : Léa attend, sans interblocage, puis parts_changees',
    async () => {
      const a = await unePart({ foyer: s.householdId }, proprio)
      const b = await unePart({ foyer: s.householdId }, proprio)
      const mange = (o: pg.Client, qui: string, parts: Part[]) => o.query(`select public.note_un_repas_pour($1, $2,
        '2026-11-20', 'dejeuner', '2026-11-20', 'dejeuner', null, $3, null) as r`,
      [qui, randomUUID(), JSON.stringify(parts.map(p => choisie(p)))])

      const deSam = await ouvre(s.userId)
      expect((await mange(deSam, s.userId, [a, b])).rows[0].r).toMatchObject({ status: 'ok' })
      const deLea = await ouvre(l)
      const r = suivie(mange(deLea, l, [b, a]))
      await attends(300)
      expect(r.fini).toBe(false)

      await deSam.query('commit')

      expect((await r.p).rows[0].r).toMatchObject({ status: 'parts_changees' })
      await deLea.query('rollback')
      const { rows } = await proprio.query(`select count(*)::int as n from public.meal_entry_portion m
        join public.meal_entry e on e.id = m.entry_id where e.household_id = $1`, [s.householdId])
      expect(rows).toEqual([{ n: 2 }])
    })
})
